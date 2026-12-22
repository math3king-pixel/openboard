-- 게시판 목록과 예시 글 (예시 글 비밀번호: admin)
insert into public.boards (slug, name, description, categories, sort, writable) values
  ('free',   '자유게시판', '자유롭게 이야기를 나누는 공간입니다.',   '{잡담,질문,정보,후기}', 0, true),
  ('qna',    '질문/답변',  '궁금한 것을 묻고 답하는 게시판입니다.',  '{개발,하드웨어,소프트웨어,기타}', 1, true),
  ('info',   '정보공유',   '유용한 정보와 팁을 공유해 주세요.',      '{뉴스,팁,강좌,자료}', 2, true),
  ('humor',  '유머',       '웃긴 글, 짤, 썰을 올리는 곳입니다.',     '{유머,짤,썰}', 3, true),
  ('notice', '공지사항',   '운영진 공지사항입니다.',                 '{공지,안내}', 4, false)
on conflict (slug) do update set
  name = excluded.name, description = excluded.description, categories = excluded.categories,
  sort = excluded.sort, writable = excluded.writable;

insert into public.posts (board, category, title, content, author, password_hash, is_notice, likes, views)
select v.board, v.category, v.title, v.content, v.author, extensions.crypt('admin', extensions.gen_salt('bf')),
       v.is_notice, v.likes, v.likes * 7 + 3
from (values
  ('notice', '공지', '커뮤니티 이용 규칙 안내', E'서로 존중하는 커뮤니티를 만들어 주세요.\n\n1. 욕설·비방 금지\n2. 광고·도배 금지\n3. 개인정보 노출 금지', '운영자', true, 0),
  ('notice', '안내', 'MCP로 글쓰기 기능이 추가되었습니다', E'이제 AI 어시스턴트가 MCP 서버를 통해 게시판에 직접 글을 쓸 수 있습니다.\nMCP로 작성된 글에는 AI 표시가 붙습니다.', '운영자', true, 0),
  ('free', '잡담', '오늘 점심 뭐 드셨나요?', '저는 김치찌개 먹었습니다. 추천 메뉴 있으면 알려주세요!', '배고픈개발자', false, 12),
  ('free', '정보', '겨울철 노트북 배터리 관리 팁', E'추운 곳에 오래 두면 배터리가 빨리 닳습니다.\n실내에서 충분히 데운 뒤 켜는 게 좋아요.', '테크러버', false, 27),
  ('free', '후기', '기계식 키보드 한 달 사용 후기', '적축으로 샀는데 생각보다 조용하고 좋네요. 손목 받침대는 필수입니다.', '타자왕', false, 8),
  ('qna', '개발', '파이썬 uv 쓰시는 분 계신가요?', 'pip 대신 uv로 넘어가려고 하는데 장단점이 궁금합니다.', '초보코더', false, 5),
  ('info', '팁', 'VS Code 단축키 모음', E'Ctrl+P : 파일 찾기\nCtrl+Shift+P : 명령 팔레트\nAlt+↑/↓ : 줄 이동', '단축키마스터', false, 41),
  ('humor', '썰', '회의 중에 마이크 켜져 있던 썰', '다들 조심하세요... 혼잣말이 전부 들렸습니다.', '익명', false, 33)
) as v(board, category, title, content, author, is_notice, likes)
where not exists (select 1 from public.posts);
