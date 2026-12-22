-- 글에 링크(데모·저장소·기타)와 태그 붙이기
-- 기존 테이블은 바꾸지 않고 새 테이블 post_links, post_tags 를 추가한다.
-- board_list_posts 는 태그 필터 인자를 더하기 위해 다시 만든다 (함수만, 데이터 영향 없음).
--
-- 안전
--  - 링크는 http(s) 주소만 (javascript: 등 차단), 500자 이하, 글 하나에 5개까지
--  - 태그는 소문자·숫자·한글·+#._- 와 공백, 20자 이하, 글 하나에 8개까지
--  - 저장은 board_set_post_meta 함수로만 (글 비밀번호 검사)

create table if not exists public.post_links (
  post_id bigint not null references public.posts(id) on delete cascade,
  sort    smallint not null,
  kind    text not null check (kind in ('demo', 'repo', 'link')),
  url     text not null check (url ~ '^https?://[^[:space:]<>"]+$' and length(url) <= 500),
  primary key (post_id, sort)
);
create table if not exists public.post_tags (
  post_id bigint not null references public.posts(id) on delete cascade,
  tag     text not null check (tag ~ '^[0-9a-z가-힣+#._ -]{1,20}$'),
  primary key (post_id, tag)
);
create index if not exists post_tags_tag on public.post_tags (tag);
alter table public.post_links enable row level security;
alter table public.post_tags enable row level security;
revoke all on public.post_links, public.post_tags from anon, authenticated;

-- 태그 정리: 앞의 #·공백 제거, 소문자
create or replace function public._norm_tag(p text)
returns text
language sql immutable set search_path = '' as $$
  select lower(btrim(regexp_replace(btrim(coalesce(p, '')), '^#+', '')))
$$;
revoke all on function public._norm_tag(text) from public, anon, authenticated;

-- 링크·태그를 통째로 바꾼다. p_links: [{"kind":"repo","url":"https://..."}], p_tags: ['python','fastapi']
create or replace function public.board_set_post_meta(p_id bigint, p_password text, p_links json, p_tags text[])
returns json
language plpgsql security definer set search_path = '' as $$
declare l json; i int := 0; t text; tags text[] := '{}';
begin
  perform public._board_check_post(p_id, p_password);
  if p_links is not null and json_typeof(p_links) <> 'array' then
    perform public._board_fail(400, '링크 형식이 올바르지 않습니다.');
  end if;
  if coalesce(json_array_length(p_links), 0) > 5 then
    perform public._board_fail(400, '링크는 5개까지 붙일 수 있습니다.');
  end if;
  for l in select * from json_array_elements(coalesce(p_links, '[]'::json)) loop
    if coalesce(l->>'url', '') !~ '^https?://[^[:space:]<>"]+$' or length(l->>'url') > 500 then
      perform public._board_fail(400, 'http:// 또는 https:// 로 시작하는 주소만 링크할 수 있습니다.');
    end if;
    if coalesce(l->>'kind', 'link') not in ('demo', 'repo', 'link') then
      perform public._board_fail(400, '링크 종류는 demo, repo, link 중 하나여야 합니다.');
    end if;
  end loop;
  foreach t in array coalesce(p_tags, '{}') loop
    t := public._norm_tag(t);
    continue when t = '' or t = any(tags);
    if t !~ '^[0-9a-z가-힣+#._ -]{1,20}$' then
      perform public._board_fail(400, '태그는 20자 이하의 글자·숫자·+#._- 만 쓸 수 있습니다: ' || left(t, 30));
    end if;
    tags := tags || t;
  end loop;
  if cardinality(tags) > 8 then
    perform public._board_fail(400, '태그는 8개까지 붙일 수 있습니다.');
  end if;

  delete from public.post_links where post_id = p_id;
  delete from public.post_tags where post_id = p_id;
  for l in select * from json_array_elements(coalesce(p_links, '[]'::json)) loop
    i := i + 1;
    insert into public.post_links (post_id, sort, kind, url)
    values (p_id, i, coalesce(l->>'kind', 'link'), l->>'url');
  end loop;
  insert into public.post_tags (post_id, tag) select p_id, unnest(tags);
  return json_build_object('links', coalesce(p_links, '[]'::json), 'tags', to_json(tags));
end $$;
revoke all on function public.board_set_post_meta(bigint, text, json, text[]) from public;
grant execute on function public.board_set_post_meta(bigint, text, json, text[]) to anon, authenticated;

-- 글 조회에 links, tags 추가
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
    'links', coalesce((select json_agg(json_build_object('kind', l.kind, 'url', l.url) order by l.sort)
                       from public.post_links l where l.post_id = r.id), '[]'::json),
    'tags', coalesce((select json_agg(t.tag order by t.tag) from public.post_tags t where t.post_id = r.id),
                     '[]'::json),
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

-- 글 목록: 태그 필터(p_tag) 인자 추가, 각 글의 tags·has_link 포함
drop function if exists public.board_list_posts(text, text, text, text, boolean, boolean, int, int);
create function public.board_list_posts(
  p_board text default null, p_category text default '', p_search_type text default 'title_content',
  p_q text default '', p_best boolean default false, p_notice boolean default false,
  p_page int default 1, p_page_size int default 20, p_tag text default ''
) returns json
language sql stable security definer set search_path = '' as $$
  with f as (
    select p.* from public.posts p
    where p.is_notice = p_notice
      and (p_board is null or p.board = p_board or (p_notice and p.board = 'notice'))
      and (coalesce(p_category, '') = '' or p.category = p_category)
      and (not p_best or p.likes >= 10)
      and (coalesce(p_tag, '') = '' or exists (
            select 1 from public.post_tags t where t.post_id = p.id and t.tag = public._norm_tag(p_tag)))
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
           exists (select 1 from public.post_videos v where v.post_id = f.id) as has_video,
           exists (select 1 from public.post_links l where l.post_id = f.id) as has_link,
           coalesce((select json_agg(t.tag order by t.tag) from public.post_tags t where t.post_id = f.id),
                    '[]'::json) as tags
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
revoke all on function public.board_list_posts(text, text, text, text, boolean, boolean, int, int, text) from public;
grant execute on function public.board_list_posts(text, text, text, text, boolean, boolean, int, int, text)
  to anon, authenticated;
