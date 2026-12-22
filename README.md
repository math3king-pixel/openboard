# 오픈보드 — 커뮤니티 게시판 + MCP 글쓰기

국내 커뮤니티 게시판(클리앙·뽐뿌·DC 등)의 일반적인 구성을 따른 게시판 사이트와,
AI 어시스턴트가 게시판에 바로 글을 쓸 수 있는 **MCP 서버**입니다.

| 폴더 | 내용 |
|---|---|
| `board-web/` | FastAPI + Jinja2 + SQLite 게시판 사이트 (HTML 화면 + JSON API) |
| `board-mcp/` | 게시판 API를 호출하는 MCP 서버 (`mcp` SDK 2.x, stdio) |

## 게시판 기능

- 상단 게시판 탭 메뉴 · 홈(공지 / 실시간 베스트 / 게시판별 최신글)
- 목록: **번호 · 분류(말머리) · 제목 [댓글수] · 글쓴이 · 날짜 · 조회 · 추천**
  - 공지 상단 고정, `N`(24시간 이내 새 글), `HOT`(추천 10 이상), 🤖(MCP로 작성) 표시
  - 오늘 글은 `HH:MM`, 그 외 `MM-DD` 날짜 표기
  - 말머리 탭 필터, 검색(제목+내용 / 제목 / 내용 / 글쓴이), 10개 단위 페이지네이션
- 글 보기: 추천/비추천(중복 방지), 조회수(하루 1회), 댓글, 이전글/다음글, 하단 목록
- 비회원 방식: 닉네임 + 비밀번호로 글 작성, 비밀번호로 수정/삭제 (PBKDF2 해시 저장)
- 베스트 게시판(추천 10개 이상 모음), 공지사항 게시판(읽기 전용)

## 실행

```bash
cd board-web
uv run board-web          # http://127.0.0.1:8000  (API 문서: /api/docs)
```

환경 변수: `BOARD_PORT`(기본 8000), `BOARD_HOST`, `BOARD_DB`(기본 ./board.db),
`BOARD_API_KEY`(설정하면 쓰기 API에 `X-API-Key` 헤더 필요).
처음 실행하면 예시 글이 들어갑니다 (예시 글 비밀번호: `admin`).

## MCP 서버

이 폴더의 `.mcp.json`에 등록되어 있어 Claude Code를 이 폴더에서 열면 `openboard` 서버가 잡힙니다.
(게시판 서버가 먼저 실행 중이어야 합니다.) 다른 클라이언트에서는:

```json
{
  "mcpServers": {
    "openboard": {
      "command": "uv",
      "args": ["run", "--directory", "C:/절대경로/board-mcp", "board-mcp"],
      "env": { "BOARD_URL": "http://127.0.0.1:8000" }
    }
  }
}
```

또는 `claude mcp add openboard -- uv run --directory C:/절대경로/board-mcp board-mcp`

| 도구 | 설명 |
|---|---|
| `list_boards` | 게시판 slug·말머리 목록 |
| `list_posts` | 글 목록 (게시판/말머리/베스트 필터) |
| `search_posts` | 검색 |
| `read_post` | 본문 + 댓글 읽기 |
| `write_post` | **새 글 작성** |
| `update_post` / `delete_post` | 수정 / 삭제 (비밀번호 확인) |
| `write_comment` | 댓글 작성 |

MCP 환경 변수: `BOARD_URL`, `BOARD_API_KEY`, `BOARD_AUTHOR`(기본 닉네임 "AI 어시스턴트"),
`BOARD_PASSWORD`(기본 글 비밀번호 `mcp1234`).

예: "자유게시판에 오늘 날씨 이야기로 잡담 글 하나 써줘" → `write_post(board="free", category="잡담", ...)`
