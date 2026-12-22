-- 글에 영상 1개 첨부 (Supabase Storage)
-- 기존 테이블은 바꾸지 않고, 새 테이블 post_videos 와 버킷 videos 를 추가한다.
--
-- 권한 설계 (서버는 공개 키만 가짐)
--  - 업로드: 존재하는 글의 폴더(<글번호>/...)이고 그 글에 아직 영상이 없을 때만 (storage RLS)
--  - 글에 연결: board_attach_video 함수가 글 비밀번호를 검사한 뒤에만
--  - 파일 삭제: 어떤 글에도 연결되지 않은 파일만 (글이 지워지면 연결이 함께 지워짐)
--  - 크기 50MB, video/mp4·video/webm 만 (버킷 설정)

create table if not exists public.post_videos (
  post_id    bigint primary key references public.posts(id) on delete cascade,
  path       text not null unique,
  mime       text not null check (mime in ('video/mp4', 'video/webm')),
  size       bigint not null check (size > 0 and size <= 52428800),
  created_at timestamptz not null default now()
);
alter table public.post_videos enable row level security;
revoke all on public.post_videos from anon, authenticated;

insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('videos', 'videos', true, 52428800, array['video/mp4', 'video/webm'])
on conflict (id) do update set public = excluded.public, file_size_limit = excluded.file_size_limit,
  allowed_mime_types = excluded.allowed_mime_types;

-- storage 정책에서 쓰는 검사 함수 (anon은 posts·post_videos를 직접 못 읽으므로 definer)
create or replace function public._video_upload_allowed(p_name text)
returns boolean
language sql stable security definer set search_path = '' as $$
  select (storage.foldername(p_name))[1] ~ '^[0-9]{1,18}$'
     and exists (select 1 from public.posts p where p.id = ((storage.foldername(p_name))[1])::bigint)
     and not exists (select 1 from public.post_videos v where v.post_id = ((storage.foldername(p_name))[1])::bigint)
$$;

create or replace function public._video_unlinked(p_name text)
returns boolean
language sql stable security definer set search_path = '' as $$
  select not exists (select 1 from public.post_videos v where v.path = p_name)
$$;
grant execute on function public._video_upload_allowed(text), public._video_unlinked(text) to anon, authenticated;

drop policy if exists videos_read on storage.objects;
create policy videos_read on storage.objects for select to anon, authenticated
  using (bucket_id = 'videos');
drop policy if exists videos_upload on storage.objects;
create policy videos_upload on storage.objects for insert to anon, authenticated
  with check (bucket_id = 'videos' and public._video_upload_allowed(name));
drop policy if exists videos_delete_unlinked on storage.objects;
create policy videos_delete_unlinked on storage.objects for delete to anon, authenticated
  using (bucket_id = 'videos' and public._video_unlinked(name));

-- 업로드한 파일을 글에 연결 (비밀번호 검사). 이미 영상이 있으면 거절.
create or replace function public.board_attach_video(p_id bigint, p_password text, p_path text)
returns json
language plpgsql security definer set search_path = '' as $$
declare o storage.objects; mime text; size bigint;
begin
  perform public._board_check_post(p_id, p_password);
  if exists (select 1 from public.post_videos where post_id = p_id) then
    perform public._board_fail(409, '이미 영상이 첨부된 글입니다.');
  end if;
  if (storage.foldername(p_path))[1] is distinct from p_id::text then
    perform public._board_fail(400, '영상 경로가 글 번호와 맞지 않습니다.');
  end if;
  select * into o from storage.objects where bucket_id = 'videos' and name = p_path;
  if not found then perform public._board_fail(404, '업로드된 영상을 찾을 수 없습니다.'); end if;
  mime := o.metadata->>'mimetype';
  size := coalesce((o.metadata->>'size')::bigint, 0);
  if mime not in ('video/mp4', 'video/webm') then
    perform public._board_fail(400, 'mp4 또는 webm 영상만 올릴 수 있습니다.');
  end if;
  insert into public.post_videos (post_id, path, mime, size) values (p_id, p_path, mime, size);
  return json_build_object('path', p_path, 'mime', mime, 'size', size);
end $$;
revoke all on function public.board_attach_video(bigint, text, text) from public;
grant execute on function public.board_attach_video(bigint, text, text) to anon, authenticated;

-- 글 조회에 영상 정보 추가 (함수 이름·인자는 그대로)
create or replace function public.board_get_post(p_id bigint, p_count_view boolean default false)
returns json
language plpgsql security definer set search_path = '' as $$
declare r public.posts;
begin
  if p_count_view then
    update public.posts set views = views + 1 where id = p_id;
  end if;
  select * into r from public.posts where id = p_id;
  if not found then perform public._board_fail(404, '존재하지 않는 글입니다.'); end if;
  return json_build_object(
    'id', r.id, 'board', r.board, 'category', r.category, 'title', r.title, 'content', r.content,
    'author', r.author, 'is_notice', r.is_notice, 'via', r.via, 'views', r.views, 'likes', r.likes,
    'dislikes', r.dislikes, 'created_at', public._kst(r.created_at), 'updated_at', public._kst(r.updated_at),
    'video', (select json_build_object('path', v.path, 'mime', v.mime, 'size', v.size)
              from public.post_videos v where v.post_id = r.id),
    'comments', coalesce((select json_agg(json_build_object(
        'id', c.id, 'author', c.author, 'content', c.content, 'via', c.via,
        'created_at', public._kst(c.created_at)) order by c.id)
      from public.comments c where c.post_id = r.id), '[]'::json),
    'prev', (select json_build_object('id', id, 'title', title) from public.posts
             where board = r.board and id < r.id order by id desc limit 1),
    'next', (select json_build_object('id', id, 'title', title) from public.posts
             where board = r.board and id > r.id order by id limit 1)
  );
end $$;

-- 글 목록에 has_video 추가 (함수 이름·인자는 그대로)
create or replace function public.board_list_posts(
  p_board text default null, p_category text default '', p_search_type text default 'title_content',
  p_q text default '', p_best boolean default false, p_notice boolean default false,
  p_page int default 1, p_page_size int default 20
) returns json
language sql stable security definer set search_path = '' as $$
  with f as (
    select p.* from public.posts p
    where p.is_notice = p_notice
      and (p_board is null or p.board = p_board or (p_notice and p.board = 'notice'))
      and (coalesce(p_category, '') = '' or p.category = p_category)
      and (not p_best or p.likes >= 10)
      and (coalesce(p_q, '') = '' or case p_search_type
            when 'title'   then p.title   ilike public._like_pattern(p_q)
            when 'content' then p.content ilike public._like_pattern(p_q)
            when 'author'  then p.author  ilike public._like_pattern(p_q)
            else p.title ilike public._like_pattern(p_q) or p.content ilike public._like_pattern(p_q)
          end)
  ), page as (
    select f.id, f.board, b.name as board_name, f.category, f.title, f.author, f.is_notice, f.via,
           f.views, f.likes, f.dislikes, public._kst(f.created_at) as created_at,
           (select count(*) from public.comments c where c.post_id = f.id) as comment_count,
           exists (select 1 from public.post_videos v where v.post_id = f.id) as has_video
    from f join public.boards b on b.slug = f.board
    order by f.id desc
    limit least(greatest(p_page_size, 1), 50)
    offset (greatest(p_page, 1) - 1) * least(greatest(p_page_size, 1), 50)
  )
  select json_build_object(
    'total', (select count(*) from f),
    'posts', coalesce((select json_agg(page order by page.id desc) from page), '[]'::json)
  )
$$;
