-- 오픈보드: 게시판 / 글 / 댓글 테이블과 접근 함수
-- 원칙: posts·comments 테이블은 공개 키(anon)로 직접 읽기/쓰기 불가 (RLS on, 정책 없음).
--       모든 쓰기·수정·삭제는 아래 SECURITY DEFINER 함수를 거치며, 함수 안에서 비밀번호를 검사한다.
--       비밀번호는 pgcrypto bcrypt 해시로만 저장하고 어떤 함수도 해시를 돌려주지 않는다.

create extension if not exists pgcrypto with schema extensions;

create table if not exists public.boards (
  slug        text primary key,
  name        text not null,
  description text not null,
  categories  text[] not null default '{}',
  sort        int  not null default 0,
  writable    boolean not null default true
);

create table if not exists public.posts (
  id            bigint generated always as identity primary key,
  board         text not null references public.boards(slug),
  category      text not null default '',
  title         text not null check (char_length(title) between 1 and 200),
  content       text not null check (char_length(content) between 1 and 20000),
  author        text not null check (char_length(author) between 1 and 30),
  password_hash text not null,
  is_notice     boolean not null default false,
  via           text not null default 'web' check (via in ('web', 'mcp')),
  views         int not null default 0,
  likes         int not null default 0,
  dislikes      int not null default 0,
  created_at    timestamptz not null default now(),
  updated_at    timestamptz
);
create index if not exists posts_board_id_idx on public.posts (board, id desc);

create table if not exists public.comments (
  id            bigint generated always as identity primary key,
  post_id       bigint not null references public.posts(id) on delete cascade,
  author        text not null check (char_length(author) between 1 and 30),
  password_hash text not null,
  content       text not null check (char_length(content) between 1 and 2000),
  via           text not null default 'web' check (via in ('web', 'mcp')),
  created_at    timestamptz not null default now()
);
create index if not exists comments_post_idx on public.comments (post_id, id);

alter table public.boards   enable row level security;
alter table public.posts    enable row level security;
alter table public.comments enable row level security;

drop policy if exists boards_public_read on public.boards;
create policy boards_public_read on public.boards for select to anon, authenticated using (true);
-- posts / comments: 정책 없음 → anon·authenticated는 직접 접근 불가
revoke all on public.posts, public.comments from anon, authenticated;

-- 오류는 hint에 HTTP 상태 코드를 담아 보낸다 (서버가 그대로 사용)
create or replace function public._board_fail(p_status int, p_message text)
returns void language plpgsql as $$
begin
  raise exception '%', p_message using hint = p_status::text;
end $$;
revoke all on function public._board_fail(int, text) from public, anon, authenticated;

create or replace function public._kst(t timestamptz) returns text
language sql immutable as $$ select to_char(t at time zone 'Asia/Seoul', 'YYYY-MM-DD"T"HH24:MI:SS') $$;

create or replace function public._like_pattern(q text) returns text
language sql immutable as $$
  select '%' || replace(replace(replace(q, '\', '\\'), '%', '\%'), '_', '\_') || '%'
$$;

-- 글 목록 (검색·말머리·베스트·공지)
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
           (select count(*) from public.comments c where c.post_id = f.id) as comment_count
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

-- 글 하나 + 댓글 + 이전/다음 글 (p_count_view = true면 조회수 +1)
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

create or replace function public.board_create_post(
  p_board text, p_title text, p_content text, p_author text, p_password text,
  p_category text default '', p_via text default 'web'
) returns bigint
language plpgsql security definer set search_path = '' as $$
declare b public.boards; new_id bigint;
begin
  select * into b from public.boards where slug = p_board;
  if not found then perform public._board_fail(404, '존재하지 않는 게시판입니다.'); end if;
  if not b.writable then perform public._board_fail(403, b.name || ' 게시판에는 운영자만 글을 쓸 수 있습니다.'); end if;
  if coalesce(btrim(p_title), '') = '' or coalesce(btrim(p_content), '') = ''
     or coalesce(btrim(p_author), '') = '' or coalesce(p_password, '') = '' then
    perform public._board_fail(400, '제목, 내용, 글쓴이, 비밀번호를 모두 입력해 주세요.');
  end if;
  if coalesce(p_category, '') <> '' and not (p_category = any (b.categories)) then
    perform public._board_fail(400, '말머리는 ' || array_to_string(b.categories, ', ') || ' 중 하나여야 합니다.');
  end if;
  insert into public.posts (board, category, title, content, author, password_hash, via)
  values (p_board, coalesce(p_category, ''), left(btrim(p_title), 200), btrim(p_content), left(btrim(p_author), 30),
          extensions.crypt(p_password, extensions.gen_salt('bf')),
          case when p_via = 'mcp' then 'mcp' else 'web' end)
  returning id into new_id;
  return new_id;
end $$;

-- 비밀번호 검사 (수정·삭제 공통). 공지 글은 공개 함수로 수정·삭제 불가.
create or replace function public._board_check_post(p_id bigint, p_password text)
returns public.posts
language plpgsql security definer set search_path = '' as $$
declare r public.posts;
begin
  select * into r from public.posts where id = p_id;
  if not found then perform public._board_fail(404, '존재하지 않는 글입니다.'); end if;
  if r.is_notice then perform public._board_fail(403, '공지 글은 수정·삭제할 수 없습니다.'); end if;
  if r.password_hash <> extensions.crypt(coalesce(p_password, ''), r.password_hash) then
    perform public._board_fail(403, '비밀번호가 일치하지 않습니다.');
  end if;
  return r;
end $$;
revoke all on function public._board_check_post(bigint, text) from public, anon, authenticated;

create or replace function public.board_verify_post_password(p_id bigint, p_password text)
returns boolean
language plpgsql security definer set search_path = '' as $$
begin
  perform public._board_check_post(p_id, p_password);
  return true;
end $$;

create or replace function public.board_update_post(
  p_id bigint, p_password text, p_title text default null, p_content text default null, p_category text default null
) returns bigint
language plpgsql security definer set search_path = '' as $$
declare r public.posts; b public.boards;
begin
  r := public._board_check_post(p_id, p_password);
  select * into b from public.boards where slug = r.board;
  if coalesce(p_category, '') <> '' and not (p_category = any (b.categories)) then
    perform public._board_fail(400, '말머리는 ' || array_to_string(b.categories, ', ') || ' 중 하나여야 합니다.');
  end if;
  update public.posts set
    title      = coalesce(left(nullif(btrim(p_title), ''), 200), title),
    content    = coalesce(nullif(btrim(p_content), ''), content),
    category   = coalesce(p_category, category),
    updated_at = now()
  where id = p_id;
  return p_id;
end $$;

create or replace function public.board_delete_post(p_id bigint, p_password text)
returns text
language plpgsql security definer set search_path = '' as $$
declare r public.posts;
begin
  r := public._board_check_post(p_id, p_password);
  delete from public.posts where id = p_id;
  return r.board;
end $$;

create or replace function public.board_create_comment(
  p_post_id bigint, p_author text, p_password text, p_content text, p_via text default 'web'
) returns bigint
language plpgsql security definer set search_path = '' as $$
declare new_id bigint;
begin
  if not exists (select 1 from public.posts where id = p_post_id) then
    perform public._board_fail(404, '존재하지 않는 글입니다.');
  end if;
  if coalesce(btrim(p_author), '') = '' or coalesce(p_password, '') = '' or coalesce(btrim(p_content), '') = '' then
    perform public._board_fail(400, '닉네임, 비밀번호, 내용을 입력해 주세요.');
  end if;
  insert into public.comments (post_id, author, password_hash, content, via)
  values (p_post_id, left(btrim(p_author), 30), extensions.crypt(p_password, extensions.gen_salt('bf')),
          left(btrim(p_content), 2000), case when p_via = 'mcp' then 'mcp' else 'web' end)
  returning id into new_id;
  return new_id;
end $$;

create or replace function public.board_delete_comment(p_id bigint, p_password text)
returns bigint
language plpgsql security definer set search_path = '' as $$
declare c public.comments;
begin
  select * into c from public.comments where id = p_id;
  if not found then perform public._board_fail(404, '존재하지 않는 댓글입니다.'); end if;
  if c.password_hash <> extensions.crypt(coalesce(p_password, ''), c.password_hash) then
    perform public._board_fail(403, '비밀번호가 일치하지 않습니다.');
  end if;
  delete from public.comments where id = p_id;
  return c.post_id;
end $$;

create or replace function public.board_vote(p_id bigint, p_kind text)
returns void
language sql security definer set search_path = '' as $$
  update public.posts set
    likes    = likes    + case when p_kind = 'like' then 1 else 0 end,
    dislikes = dislikes + case when p_kind = 'like' then 0 else 1 end
  where id = p_id
$$;

-- 공개 함수 실행 권한
revoke all on function
  public.board_list_posts(text, text, text, text, boolean, boolean, int, int),
  public.board_get_post(bigint, boolean),
  public.board_create_post(text, text, text, text, text, text, text),
  public.board_verify_post_password(bigint, text),
  public.board_update_post(bigint, text, text, text, text),
  public.board_delete_post(bigint, text),
  public.board_create_comment(bigint, text, text, text, text),
  public.board_delete_comment(bigint, text),
  public.board_vote(bigint, text)
from public;
grant execute on function
  public.board_list_posts(text, text, text, text, boolean, boolean, int, int),
  public.board_get_post(bigint, boolean),
  public.board_create_post(text, text, text, text, text, text, text),
  public.board_verify_post_password(bigint, text),
  public.board_update_post(bigint, text, text, text, text),
  public.board_delete_post(bigint, text),
  public.board_create_comment(bigint, text, text, text, text),
  public.board_delete_comment(bigint, text),
  public.board_vote(bigint, text)
to anon, authenticated;
