"""오픈보드 게시판 API 클라이언트 — MCP 서버와 CLI가 함께 쓴다.

환경 변수 (실행 폴더나 그 상위 폴더의 .env 에서도 읽음)
  BOARD_URL      게시판 주소 (기본: 배포된 https://openboard-4rcr.onrender.com)
  BOARD_API_KEY  게시판 서버의 쓰기 API 키
  BOARD_AUTHOR   기본 글쓴이 닉네임 (기본 "AI 어시스턴트")
  BOARD_PASSWORD 기본 글 비밀번호 (기본 "mcp1234") — 수정/삭제 시 사용
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import httpx

DEFAULT_URL = "https://openboard-4rcr.onrender.com"


def load_env_file() -> None:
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


load_env_file()
logging.getLogger("httpx").setLevel(logging.WARNING)


def board_url() -> str:
    return (os.environ.get("BOARD_URL") or DEFAULT_URL).rstrip("/")


def default_author() -> str:
    return os.environ.get("BOARD_AUTHOR") or "AI 어시스턴트"


def default_password() -> str:
    return os.environ.get("BOARD_PASSWORD") or "mcp1234"


class BoardError(Exception):
    """게시판 API 오류. status 는 HTTP 상태 코드 (연결 실패는 0)."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


async def request(method: str, path: str, **kwargs: Any) -> Any:
    key = os.environ.get("BOARD_API_KEY", "")
    headers = {"X-API-Key": key} if key else {}
    url = board_url()
    async with httpx.AsyncClient(base_url=url, headers=headers, timeout=90) as client:
        try:
            resp = await client.request(method, path, **kwargs)
        except httpx.TransportError as e:
            raise BoardError(f"게시판 서버({url})에 연결할 수 없습니다: {e.__class__.__name__}") from e
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail")
        except ValueError:
            detail = resp.text[:200]
        raise BoardError(f"게시판 오류 {resp.status_code}: {detail}", resp.status_code)
    return resp.json()


# ------------------------------------------------------------------ 저장소 자동 감지 (작업 폴더의 git)
def _git(*args: str, cwd: str | None = None) -> str:
    try:
        return subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, cwd=cwd).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def normalize_remote(remote: str) -> str:
    """git remote 주소를 웹 주소로 바꾼다. 주소에 든 토큰·비밀번호는 지운다."""
    remote = remote.strip()
    m = re.match(r"^(?:ssh://)?git@([^:/]+)[:/](.+?)(?:\.git)?/?$", remote)
    if m:
        return f"https://{m.group(1)}/{m.group(2)}"
    m = re.match(r"^https?://(?:[^@/]+@)?([^/]+)/(.+?)(?:\.git)?/?$", remote)
    return f"https://{m.group(1)}/{m.group(2)}" if m else ""


async def is_public_repo(url: str) -> bool:
    """로그인 없이 열리는 저장소인지 (비공개 저장소 주소를 공개 게시판에 올리지 않기 위해)."""
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=True) as c:
            m = re.match(r"^https://github\.com/([^/]+)/([^/]+)$", url)
            if m:
                r = await c.get(f"https://api.github.com/repos/{m.group(1)}/{m.group(2)}")
                return r.status_code == 200 and not r.json().get("private", True)
            return (await c.get(url)).status_code == 200
    except httpx.HTTPError:
        return False


async def detect_repo(cwd: str | None = None) -> tuple[str, str]:
    """작업 폴더의 git remote(origin)에서 공개 저장소 주소를 찾는다. (주소, 설명) — 못 찾으면 주소는 ""."""
    remote = _git("remote", "get-url", "origin", cwd=cwd) or next(
        (_git("remote", "get-url", r, cwd=cwd) for r in _git("remote", cwd=cwd).split()), "")
    url = normalize_remote(remote) if remote else ""
    if not url:
        return "", "작업 폴더에서 git 원격 저장소를 찾지 못해 저장소 링크를 붙이지 않았습니다."
    if not await is_public_repo(url):
        return "", f"{url} 은 공개 저장소가 아니라서 링크를 붙이지 않았습니다."
    return url, f"저장소 링크 자동 연결: {url}"


async def resolve_links(repo_url: str = "", demo_url: str = "", cwd: str | None = None) -> tuple[list[dict], str]:
    """repo_url 이 'auto' 면 git에서 찾는다. (links, 안내 문구)"""
    note = ""
    if repo_url == "auto":
        repo_url, note = await detect_repo(cwd)
    links = [{"kind": "demo", "url": demo_url}] if demo_url else []
    if repo_url:
        links.append({"kind": "repo", "url": repo_url})
    return links, note


# ------------------------------------------------------------------ 동작 (원본 데이터 반환)
async def attach_video(post_id: int, path: str, password: str = "") -> dict:
    """로컬 영상 파일(mp4·webm, 50MB 이하)을 글에 첨부한다. 글 비밀번호가 필요하다."""
    file = Path(path).expanduser()
    if not file.is_file():
        raise BoardError(f"영상 파일이 없습니다: {file}")
    if file.stat().st_size > 50 * 1024 * 1024:
        raise BoardError("영상은 50MB까지 올릴 수 있습니다.")
    mime = "video/webm" if file.suffix.lower() == ".webm" else "video/mp4"
    return await request("POST", f"/api/posts/{post_id}/video",
                         data={"password": password or default_password()},
                         files={"file": (file.name, file.read_bytes(), mime)})


async def boards() -> list[dict]:
    return await request("GET", "/api/boards")


async def posts(board: str = "", page: int = 1, category: str = "", best: bool = False,
                query: str = "", search_type: str = "title_content", tag: str = "") -> dict:
    params: dict[str, Any] = {"page": page, "category": category, "best": best,
                              "q": query, "search_type": search_type, "tag": tag}
    if board:
        params["board"] = board
    return await request("GET", "/api/posts", params=params)


async def post(post_id: int) -> dict:
    return await request("GET", f"/api/posts/{post_id}")


async def create_post(board: str, title: str, content: str, category: str = "", author: str = "",
                      password: str = "", links: list[dict] | None = None, tags: list[str] | None = None) -> dict:
    return await request("POST", "/api/posts", json={
        "board": board, "title": title, "content": content, "category": category,
        "author": author or default_author(), "password": password or default_password(),
        "links": links or [], "tags": tags or [],
    })


async def update_post(post_id: int, title: str = "", content: str = "", category: str | None = None,
                      password: str = "", links: list[dict] | None = None, tags: list[str] | None = None) -> dict:
    return await request("PATCH", f"/api/posts/{post_id}", json={
        "password": password or default_password(), "title": title or None,
        "content": content or None, "category": category, "links": links, "tags": tags,
    })


async def delete_post(post_id: int, password: str = "") -> dict:
    return await request("DELETE", f"/api/posts/{post_id}", json={"password": password or default_password()})


async def create_comment(post_id: int, content: str, author: str = "", password: str = "") -> dict:
    return await request("POST", f"/api/posts/{post_id}/comments", json={
        "content": content, "author": author or default_author(), "password": password or default_password(),
    })


# ------------------------------------------------------------------ 사람이 읽는 출력
def fmt_boards(items: list[dict]) -> str:
    return "\n".join(
        f"- {b['slug']}: {b['name']} — {b['description']} | 말머리: {', '.join(b['categories'])}"
        + ("" if b["writable"] else " (읽기 전용)")
        for b in items
    )


def fmt_rows(items: list[dict]) -> str:
    if not items:
        return "(글이 없습니다)"
    lines = []
    for p in items:
        cat = f"[{p['category']}] " if p.get("category") else ""
        board = f"<{p['board_name']}> " if p.get("board_name") else ""
        cmt = f" [{p['comment_count']}]" if p.get("comment_count") else ""
        ai = " (AI)" if p.get("via") == "mcp" else ""
        ai += "".join(f" #{t}" for t in p.get("tags") or [])
        lines.append(f"#{p['id']} {board}{cat}{p['title']}{cmt}{ai} — {p['author']} · "
                     f"{p['created_at'].replace('T', ' ')} · 조회 {p['views']} · 추천 {p['likes']}")
    return "\n".join(lines)


def fmt_posts(data: dict, query: str = "") -> str:
    head = (f"'{query}' 검색 결과 {data['total']}건" if query
            else f"전체 {data['total']}건 · {data['page']}/{data['pages']} 페이지")
    return head + "\n" + fmt_rows(data["posts"])


def fmt_post(p: dict) -> str:
    cat = f"[{p['category']}] " if p["category"] else ""
    out = [
        f"#{p['id']} {cat}{p['title']}",
        f"게시판: {p['board']} · 글쓴이: {p['author']} · {p['created_at'].replace('T', ' ')} · 조회 {p['views']} · "
        f"추천 {p['likes']} / 비추천 {p['dislikes']}",
        f"주소: {p['url']}",
        *([f"영상: {p['video']['url']} ({p['video']['size'] // 1024}KB)"] if p.get("video") else []),
        *[f"링크({ {'demo': '데모', 'repo': '저장소'}.get(lk['kind'], '기타') }): {lk['url']}" for lk in p.get("links") or []],
        *([("태그: " + " ".join(f"#{t}" for t in p["tags"]))] if p.get("tags") else []),
        "",
        p["content"],
        "",
        f"── 댓글 {len(p['comments'])}개 ──",
    ]
    out += [f"[{c['id']}] {c['author']} ({c['created_at'].replace('T', ' ')}): {c['content']}" for c in p["comments"]]
    return "\n".join(out)
