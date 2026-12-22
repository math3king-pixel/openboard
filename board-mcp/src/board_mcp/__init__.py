"""오픈보드 게시판 MCP 서버.

게시판 웹 서버(board-web)의 JSON API를 호출해서 AI 어시스턴트가
글 목록 조회·검색·읽기·작성·수정·삭제·댓글 작성을 할 수 있게 해 줍니다.

환경 변수 (실행 폴더나 그 상위 폴더의 .env 에서도 읽음)
  BOARD_URL      게시판 주소 (기본: 배포된 https://openboard-4rcr.onrender.com)
  BOARD_API_KEY  게시판 서버에 BOARD_API_KEY를 설정했다면 같은 값
  BOARD_AUTHOR   기본 글쓴이 닉네임 (기본 "AI 어시스턴트")
  BOARD_PASSWORD 기본 글 비밀번호 (기본 "mcp1234") — 수정/삭제 시 사용
"""

from __future__ import annotations

import logging
import os
from typing import Any

import httpx
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from pathlib import Path


def _load_env_file() -> None:
    """가장 가까운 .env 를 읽는다. 이미 값이 있는 환경 변수는 덮어쓰지 않는다."""
    for folder in (Path.cwd(), *Path.cwd().parents):
        env = folder / ".env"
        if env.is_file():
            for line in env.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = (part.strip() for part in line.split("=", 1))
                    if not os.environ.get(key):
                        os.environ[key] = value.strip('"').strip("'")
            return


_load_env_file()

BOARD_URL = os.environ.get("BOARD_URL", "https://openboard-4rcr.onrender.com").rstrip("/")
API_KEY = os.environ.get("BOARD_API_KEY", "")
DEFAULT_AUTHOR = os.environ.get("BOARD_AUTHOR", "AI 어시스턴트")
DEFAULT_PASSWORD = os.environ.get("BOARD_PASSWORD", "mcp1234")

logging.getLogger("httpx").setLevel(logging.WARNING)

mcp = MCPServer(
    "openboard",
    instructions=(
        "오픈보드 커뮤니티 게시판을 다루는 도구입니다. 글을 쓰기 전에 list_boards로 게시판 slug와 "
        "말머리(category)를 확인하세요. 공지사항(notice) 게시판에는 쓸 수 없습니다. "
        "글 본문은 일반 텍스트이며 줄바꿈이 그대로 표시됩니다."
    ),
)


class BoardError(ToolError):
    """게시판 API 오류 — 메시지가 그대로 AI에게 전달됩니다."""


async def _request(method: str, path: str, **kwargs: Any) -> Any:
    headers = {"X-API-Key": API_KEY} if API_KEY else {}
    async with httpx.AsyncClient(base_url=BOARD_URL, headers=headers, timeout=15) as client:
        try:
            resp = await client.request(method, path, **kwargs)
        except httpx.ConnectError as e:
            raise BoardError(
                f"게시판 서버({BOARD_URL})에 연결할 수 없습니다. board-web 서버가 실행 중인지 확인하세요."
            ) from e
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail")
        except ValueError:
            detail = resp.text
        raise BoardError(f"게시판 오류 {resp.status_code}: {detail}")
    return resp.json()


def _format_rows(posts: list[dict]) -> str:
    if not posts:
        return "(글이 없습니다)"
    lines = []
    for p in posts:
        cat = f"[{p['category']}] " if p.get("category") else ""
        board = f"<{p['board_name']}> " if p.get("board_name") else ""
        cmt = f" [{p['comment_count']}]" if p.get("comment_count") else ""
        lines.append(
            f"#{p['id']} {board}{cat}{p['title']}{cmt} — {p['author']} · {p['created_at']} · "
            f"조회 {p['views']} · 추천 {p['likes']}"
        )
    return "\n".join(lines)


@mcp.tool()
async def list_boards() -> str:
    """게시판 목록과 각 게시판의 slug, 설명, 사용 가능한 말머리(category)를 보여줍니다."""
    boards = await _request("GET", "/api/boards")
    return "\n".join(
        f"- {b['slug']}: {b['name']} — {b['description']} | 말머리: {', '.join(b['categories'])}"
        + ("" if b["writable"] else " (읽기 전용)")
        for b in boards
    )


@mcp.tool()
async def list_posts(board: str = "", page: int = 1, category: str = "", best: bool = False) -> str:
    """게시판의 글 목록을 최신순으로 가져옵니다 (한 페이지 20개).

    Args:
        board: 게시판 slug (free, qna, info, humor, notice). 비우면 전체 게시판.
        page: 페이지 번호 (1부터)
        category: 말머리로 필터링 (선택)
        best: True면 추천 10개 이상인 베스트 글만
    """
    params: dict[str, Any] = {"page": page, "category": category, "best": best}
    if board:
        params["board"] = board
    data = await _request("GET", "/api/posts", params=params)
    return f"전체 {data['total']}건 · {data['page']}/{data['pages']} 페이지\n" + _format_rows(data["posts"])


@mcp.tool()
async def search_posts(query: str, board: str = "", search_type: str = "title_content", page: int = 1) -> str:
    """게시글을 검색합니다.

    Args:
        query: 검색어
        board: 게시판 slug. 비우면 전체 게시판에서 검색.
        search_type: title_content(제목+내용), title, content, author 중 하나
        page: 페이지 번호
    """
    params: dict[str, Any] = {"q": query, "search_type": search_type, "page": page}
    if board:
        params["board"] = board
    data = await _request("GET", "/api/posts", params=params)
    return f"'{query}' 검색 결과 {data['total']}건\n" + _format_rows(data["posts"])


@mcp.tool()
async def read_post(post_id: int) -> str:
    """글 번호로 게시글 본문과 댓글을 읽습니다."""
    p = await _request("GET", f"/api/posts/{post_id}")
    cat = f"[{p['category']}] " if p["category"] else ""
    out = [
        f"#{p['id']} {cat}{p['title']}",
        f"게시판: {p['board']} · 글쓴이: {p['author']} · {p['created_at']} · 조회 {p['views']} · "
        f"추천 {p['likes']} / 비추천 {p['dislikes']}",
        f"주소: {p['url']}",
        "",
        p["content"],
        "",
        f"── 댓글 {len(p['comments'])}개 ──",
    ]
    out += [f"[{c['id']}] {c['author']} ({c['created_at']}): {c['content']}" for c in p["comments"]]
    return "\n".join(out)


@mcp.tool()
async def write_post(
    board: str,
    title: str,
    content: str,
    category: str = "",
    author: str = "",
    password: str = "",
) -> str:
    """게시판에 새 글을 작성합니다. 작성된 글에는 AI(MCP 작성) 표시가 붙습니다.

    Args:
        board: 게시판 slug (free, qna, info, humor). list_boards로 확인 가능.
        title: 글 제목 (최대 200자)
        content: 글 본문 (일반 텍스트, 줄바꿈 유지)
        category: 말머리. 게시판마다 허용 값이 다름 (list_boards 참고). 비워도 됨.
        author: 글쓴이 닉네임. 비우면 기본값 사용.
        password: 수정/삭제용 비밀번호. 비우면 기본값 사용.
    """
    result = await _request(
        "POST",
        "/api/posts",
        json={
            "board": board,
            "title": title,
            "content": content,
            "category": category,
            "author": author or DEFAULT_AUTHOR,
            "password": password or DEFAULT_PASSWORD,
        },
    )
    return f"글이 등록되었습니다. 글 번호 #{result['id']} · {result['url']}"


@mcp.tool()
async def update_post(
    post_id: int,
    title: str = "",
    content: str = "",
    category: str | None = None,
    password: str = "",
) -> str:
    """작성한 글을 수정합니다. 비운 항목은 그대로 유지됩니다.

    Args:
        post_id: 글 번호
        title: 새 제목 (선택)
        content: 새 본문 (선택)
        category: 새 말머리 (선택)
        password: 글 작성 시 비밀번호. 비우면 기본값 사용.
    """
    result = await _request(
        "PATCH",
        f"/api/posts/{post_id}",
        json={
            "password": password or DEFAULT_PASSWORD,
            "title": title or None,
            "content": content or None,
            "category": category,
        },
    )
    return f"글 #{post_id}이(가) 수정되었습니다. {result['url']}"


@mcp.tool()
async def delete_post(post_id: int, password: str = "") -> str:
    """작성한 글을 삭제합니다 (되돌릴 수 없음).

    Args:
        post_id: 글 번호
        password: 글 작성 시 비밀번호. 비우면 기본값 사용.
    """
    await _request("DELETE", f"/api/posts/{post_id}", json={"password": password or DEFAULT_PASSWORD})
    return f"글 #{post_id}이(가) 삭제되었습니다."


@mcp.tool()
async def write_comment(post_id: int, content: str, author: str = "", password: str = "") -> str:
    """게시글에 댓글을 답니다.

    Args:
        post_id: 글 번호
        content: 댓글 내용
        author: 닉네임. 비우면 기본값 사용.
        password: 댓글 삭제용 비밀번호. 비우면 기본값 사용.
    """
    result = await _request(
        "POST",
        f"/api/posts/{post_id}/comments",
        json={"content": content, "author": author or DEFAULT_AUTHOR, "password": password or DEFAULT_PASSWORD},
    )
    return f"댓글이 등록되었습니다. {result['url']}"


def main() -> None:
    mcp.run()  # stdio
