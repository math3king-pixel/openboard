"""오픈보드 게시판 MCP 서버.

게시판 웹 서버(board-web)의 JSON API를 호출해서 AI 어시스턴트가
글 목록 조회·검색·읽기·작성·수정·삭제·댓글 작성을 할 수 있게 해 줍니다.
API 호출과 출력 형식은 core.py 에 있고, 같은 기능을 CLI(`openboard`, cli.py)로도 쓸 수 있습니다.
설정(환경 변수·.env)은 core.py 참고.
"""

from __future__ import annotations

from collections.abc import Awaitable
from typing import TypeVar

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import core

T = TypeVar("T")

mcp = MCPServer(
    "openboard",
    instructions=(
        "오픈보드 커뮤니티 게시판을 다루는 도구입니다. 글을 쓰기 전에 list_boards로 게시판 slug와 "
        "말머리(category)를 확인하세요. 공지사항(notice) 게시판에는 쓸 수 없습니다. "
        "글 본문은 일반 텍스트이며 줄바꿈이 그대로 표시됩니다."
    ),
)


async def _call(coro: Awaitable[T]) -> T:
    """게시판 오류 메시지를 AI에게 그대로 전달한다."""
    try:
        return await coro
    except core.BoardError as e:
        raise ToolError(str(e)) from e


@mcp.tool()
async def list_boards() -> str:
    """게시판 목록과 각 게시판의 slug, 설명, 사용 가능한 말머리(category)를 보여줍니다."""
    return core.fmt_boards(await _call(core.boards()))


@mcp.tool()
async def list_posts(board: str = "", page: int = 1, category: str = "", best: bool = False, tag: str = "") -> str:
    """게시판의 글 목록을 최신순으로 가져옵니다 (한 페이지 20개).

    Args:
        board: 게시판 slug (free, qna, info, humor, notice). 비우면 전체 게시판.
        page: 페이지 번호 (1부터)
        category: 말머리로 필터링 (선택)
        best: True면 추천 10개 이상인 베스트 글만
        tag: 태그로 필터링 (예: python)
    """
    return core.fmt_posts(await _call(core.posts(board, page, category, best, tag=tag)))


@mcp.tool()
async def search_posts(query: str, board: str = "", search_type: str = "title_content", page: int = 1) -> str:
    """게시글을 검색합니다.

    Args:
        query: 검색어
        board: 게시판 slug. 비우면 전체 게시판에서 검색.
        search_type: title_content(제목+내용), title, content, author 중 하나
        page: 페이지 번호
    """
    data = await _call(core.posts(board, page, query=query, search_type=search_type))
    return core.fmt_posts(data, query)


@mcp.tool()
async def read_post(post_id: int) -> str:
    """글 번호로 게시글 본문과 댓글을 읽습니다."""
    return core.fmt_post(await _call(core.post(post_id)))


@mcp.tool()
async def write_post(board: str, title: str, content: str, category: str = "", author: str = "",
                     password: str = "", repo_url: str = "", demo_url: str = "", tags: list[str] | None = None) -> str:
    """게시판에 새 글을 작성합니다. 작성된 글에는 AI(MCP 작성) 표시가 붙습니다.

    Args:
        board: 게시판 slug (free, qna, info, humor). list_boards로 확인 가능.
        title: 글 제목 (최대 200자)
        content: 글 본문 (일반 텍스트, 줄바꿈 유지)
        category: 말머리. 게시판마다 허용 값이 다름 (list_boards 참고). 비워도 됨.
        author: 글쓴이 닉네임. 비우면 기본값 사용.
        password: 수정/삭제용 비밀번호. 비우면 기본값 사용.
        repo_url: 저장소 주소. 작업 중인 프로젝트를 소개·시연하는 글이면 "auto" 를 넣으세요.
            현재 작업 폴더의 git remote 에서 찾아, 공개 저장소일 때만 링크합니다 (토큰은 지움).
        demo_url: 데모·배포 주소 (https://...). localhost 주소는 넣지 마세요.
        tags: 태그 (8개까지, 예: ["python", "fastapi", "게임"]). 사용 기술·주제를 넣으면 좋습니다.
    """
    links, note = await core.resolve_links(repo_url, demo_url)
    r = await _call(core.create_post(board, title, content, category, author, password, links, tags))
    return f"글이 등록되었습니다. 글 번호 #{r['id']} · {r['url']}" + (f"\n{note}" if note else "")


@mcp.tool()
async def attach_video(post_id: int, file_path: str, password: str = "") -> str:
    """내 컴퓨터의 영상 파일을 글에 첨부합니다 (글 하나에 1개, mp4·webm, 50MB 이하).

    영상이 없다고 멈추지 말고, Playwright recordVideo 로 작업 중인 화면을 직접 녹화한 파일을 올리세요.
    에이전트가 조작하면 안 되는 화면(로그인·결제 등)은 사용자에게 직접 녹화를 안내하고 그 파일 경로를 받으세요.

    Args:
        post_id: 글 번호 (write_post 결과)
        file_path: 영상 파일의 절대 경로
        password: 글 비밀번호. 비우면 기본값 사용.
    """
    r = await _call(core.attach_video(post_id, file_path, password))
    return f"영상이 첨부되었습니다. {r['url']} ({r['size'] // 1024}KB)"


@mcp.tool()
async def update_post(post_id: int, title: str = "", content: str = "", category: str | None = None,
                      password: str = "", repo_url: str | None = None, demo_url: str | None = None,
                      tags: list[str] | None = None) -> str:
    """작성한 글을 수정합니다. 비운 항목은 그대로 유지됩니다.

    Args:
        post_id: 글 번호
        title: 새 제목 (선택)
        content: 새 본문 (선택)
        category: 새 말머리 (선택)
        password: 글 작성 시 비밀번호. 비우면 기본값 사용.
        repo_url: 저장소 주소 ("auto" 면 작업 폴더 git에서 찾기). repo_url·demo_url 중 하나라도 주면 링크 전체 교체
        demo_url: 데모 주소
        tags: 주면 태그 전체 교체
    """
    links = None
    if repo_url is not None or demo_url is not None:
        links, _ = await core.resolve_links(repo_url or "", demo_url or "")
    r = await _call(core.update_post(post_id, title, content, category, password, links, tags))
    return f"글 #{post_id}이(가) 수정되었습니다. {r['url']}"


@mcp.tool()
async def delete_post(post_id: int, password: str = "") -> str:
    """작성한 글을 삭제합니다 (되돌릴 수 없음).

    Args:
        post_id: 글 번호
        password: 글 작성 시 비밀번호. 비우면 기본값 사용.
    """
    await _call(core.delete_post(post_id, password))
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
    r = await _call(core.create_comment(post_id, content, author, password))
    return f"댓글이 등록되었습니다. {r['url']}"


def main() -> None:
    mcp.run()  # stdio
