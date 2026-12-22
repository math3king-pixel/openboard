"""게시판 웹 서버 (HTML 화면 + JSON API). 데이터는 Supabase에 저장된다."""

from __future__ import annotations

import math
import os
import re
import uuid
from urllib.parse import urlparse
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from . import db

BASE = Path(__file__).parent
PAGE_SIZE = 20
BEST_LIKES = 10  # 추천 수가 이 이상이면 베스트 (DB 함수와 같은 값)
KST = timezone(timedelta(hours=9))

app = FastAPI(title="오픈보드", docs_url="/api/docs", openapi_url="/api/openapi.json")
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=BASE / "templates")


# ---------------------------------------------------------------- helpers
def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=KST)


def short_date(value: str) -> str:
    """오늘 글은 HH:MM, 올해 글은 MM-DD, 그 외 YY-MM-DD (국내 게시판 관례)."""
    dt, now = _parse(value), datetime.now(KST)
    if dt.date() == now.date():
        return dt.strftime("%H:%M")
    if dt.year == now.year:
        return dt.strftime("%m-%d")
    return dt.strftime("%y-%m-%d")


def full_date(value: str | None) -> str:
    return value.replace("T", " ") if value else ""


def is_new(value: str) -> bool:
    return (datetime.now(KST) - _parse(value)).total_seconds() < 24 * 3600


templates.env.filters["short_date"] = short_date
templates.env.filters["full_date"] = full_date
templates.env.tests["new"] = is_new


def get_boards() -> list[dict]:
    return [b | {"category_list": b["categories"]} for b in db.boards()]


def get_board(slug: str) -> dict:
    for b in get_boards():
        if b["slug"] == slug:
            return b
    raise HTTPException(404, "존재하지 않는 게시판입니다.")


def list_posts(board: str | None, page: int = 1, category: str = "", search_type: str = "title_content",
               q: str = "", best: bool = False, tag: str = "") -> dict:
    page = max(page, 1)
    data = db.rpc("board_list_posts", p_board=board, p_category=category, p_search_type=search_type,
                  p_q=q, p_best=best, p_page=page, p_page_size=PAGE_SIZE, p_tag=tag)
    pages = max(1, math.ceil(data["total"] / PAGE_SIZE))
    block_start = (page - 1) // 10 * 10 + 1
    return {
        "posts": data["posts"],
        "total": data["total"],
        "page": page,
        "pages": pages,
        "page_range": list(range(block_start, min(block_start + 9, pages) + 1)),
        "prev_block": block_start - 1 if block_start > 1 else None,
        "next_block": block_start + 10 if block_start + 10 <= pages else None,
    }


def list_notices(board: str | None) -> list[dict]:
    return db.rpc("board_list_posts", p_board=board, p_notice=True, p_page_size=5)["posts"]


def fetch_post(post_id: int, count_view: bool = False) -> dict:
    post = db.rpc("board_get_post", p_id=post_id, p_count_view=count_view)
    if post.get("video"):
        post["video"]["url"] = db.video_public_url(post["video"]["path"])
    return post


# 아래 쓰기 함수들은 서버에서 먼저 검사하고, DB 함수가 한 번 더 검사한다.
def create_post(board: str, category: str, title: str, content: str, author: str,
                password: str, via: str = "web") -> int:
    b = get_board(board)
    if not title.strip() or not content.strip() or not author.strip() or not password:
        raise HTTPException(400, "제목, 내용, 글쓴이, 비밀번호를 모두 입력해 주세요.")
    if not b["writable"]:
        raise HTTPException(403, f"{b['name']} 게시판에는 운영자만 글을 쓸 수 있습니다.")
    if category and category not in b["category_list"]:
        raise HTTPException(400, f"말머리는 {', '.join(b['category_list'])} 중 하나여야 합니다.")
    return db.rpc("board_create_post", p_board=board, p_title=title, p_content=content, p_author=author,
                  p_password=password, p_category=category, p_via=via)


def verify_post_password(post_id: int, password: str) -> None:
    if not password:
        raise HTTPException(403, "비밀번호를 입력해 주세요.")
    db.rpc("board_verify_post_password", p_id=post_id, p_password=password)


def update_post(post_id: int, password: str, title: str | None, content: str | None,
                category: str | None) -> None:
    verify_post_password(post_id, password)
    db.rpc("board_update_post", p_id=post_id, p_password=password, p_title=title, p_content=content,
           p_category=category)


def delete_post(post_id: int, password: str) -> str:
    verify_post_password(post_id, password)
    video = db.rpc("board_get_post", p_id=post_id).get("video")
    board = db.rpc("board_delete_post", p_id=post_id, p_password=password)
    if video:  # 글이 지워지면 연결이 사라져 파일을 지울 수 있게 됨
        db.delete_video_file(video["path"])
    return board


URL_RE = re.compile(r'^https?://[^\s<>"]+$')
TAG_RE = re.compile(r"^[0-9a-z가-힣+#._ -]{1,20}$")
REPO_HOSTS = {"github.com": "GitHub", "gitlab.com": "GitLab", "bitbucket.org": "Bitbucket", "codeberg.org": "Codeberg"}


def clean_links(links: list[dict]) -> list[dict]:
    """링크 검사 (서버). http(s) 주소만, 5개까지. DB 함수가 한 번 더 검사한다."""
    out = []
    for link in links:
        url = (link.get("url") or "").strip()
        if not url:
            continue
        kind = link.get("kind") or "link"
        if kind not in ("demo", "repo", "link"):
            raise HTTPException(400, "링크 종류는 demo, repo, link 중 하나여야 합니다.")
        if len(url) > 500 or not URL_RE.match(url) or not urlparse(url).netloc:
            raise HTTPException(400, "http:// 또는 https:// 로 시작하는 주소만 링크할 수 있습니다.")
        out.append({"kind": kind, "url": url})
    if len(out) > 5:
        raise HTTPException(400, "링크는 5개까지 붙일 수 있습니다.")
    return out


def clean_tags(tags: list[str] | str) -> list[str]:
    if isinstance(tags, str):
        tags = re.split(r"[,\n]", tags)
    out = []
    for t in tags:
        t = t.strip().lstrip("#").strip().lower()
        if not t or t in out:
            continue
        if not TAG_RE.match(t):
            raise HTTPException(400, f"태그는 20자 이하의 글자·숫자·+#._- 만 쓸 수 있습니다: {t[:30]}")
        out.append(t)
    if len(out) > 8:
        raise HTTPException(400, "태그는 8개까지 붙일 수 있습니다.")
    return out


def form_links(demo_url: str | None, repo_url: str | None) -> list[dict]:
    return [{"kind": "demo", "url": demo_url or ""}, {"kind": "repo", "url": repo_url or ""}]


def set_meta(post_id: int, password: str, links: list[dict], tags: list[str]) -> dict:
    verify_post_password(post_id, password)
    return db.rpc("board_set_post_meta", p_id=post_id, p_password=password, p_links=links, p_tags=tags)


def link_label(link: dict) -> str:
    host = urlparse(link["url"]).netloc.lower().removeprefix("www.")
    if link["kind"] == "repo" or host in REPO_HOSTS:
        return REPO_HOSTS.get(host, "저장소")
    return "데모 열기" if link["kind"] == "demo" else host


templates.env.filters["link_label"] = link_label


def check_video(data: bytes) -> tuple[str, str]:
    """영상 파일 검사 (서버). 크기와 파일 시그니처로 mp4·webm 만 허용."""
    if len(data) > db.VIDEO_MAX_BYTES:
        raise HTTPException(413, "영상은 50MB까지 올릴 수 있습니다.")
    kind = db.video_kind(data)
    if not kind:
        raise HTTPException(400, "mp4 또는 webm 영상만 올릴 수 있습니다.")
    return kind


def attach_video(post_id: int, password: str, data: bytes) -> dict:
    """영상을 올리고 글에 연결한다. 연결 단계에서 DB가 비밀번호를 한 번 더 검사한다."""
    mime, ext = check_video(data)
    verify_post_password(post_id, password)
    if db.rpc("board_get_post", p_id=post_id).get("video"):
        raise HTTPException(409, "이미 영상이 첨부된 글입니다.")
    path = f"{post_id}/{uuid.uuid4().hex}.{ext}"
    db.upload_video(path, data, mime)
    try:
        video = db.rpc("board_attach_video", p_id=post_id, p_password=password, p_path=path)
    except HTTPException:
        db.delete_video_file(path)
        raise
    return video | {"url": db.video_public_url(path)}


async def read_upload(file: UploadFile | None) -> bytes | None:
    if file is None or not file.filename:
        return None
    data = await file.read(db.VIDEO_MAX_BYTES + 1)
    return data or None


def create_comment(post_id: int, author: str, password: str, content: str, via: str = "web") -> int:
    if not author.strip() or not password or not content.strip():
        raise HTTPException(400, "닉네임, 비밀번호, 내용을 입력해 주세요.")
    return db.rpc("board_create_comment", p_post_id=post_id, p_author=author, p_password=password,
                  p_content=content, p_via=via)


def page_context(request: Request, **extra) -> dict:
    return {"request": request, "boards": get_boards(), **extra}


# ---------------------------------------------------------------- HTML 화면
@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    boards = [b for b in get_boards() if b["writable"]]
    previews = {b["slug"]: list_posts(b["slug"])["posts"][:6] for b in boards}
    best = list_posts(None, best=True)["posts"][:10]
    return templates.TemplateResponse(
        request, "home.html",
        page_context(request, previews=previews, best=best, notices=list_notices(None), preview_boards=boards),
    )


@app.get("/best", response_class=HTMLResponse)
def best_board(request: Request, page: int = 1, search_type: str = "title_content", q: str = ""):
    board = {"slug": "best", "name": "베스트", "description": f"추천 {BEST_LIKES}개 이상을 받은 인기글 모음입니다.",
             "category_list": [], "writable": False}
    data = list_posts(None, page, "", search_type, q, best=True)
    return templates.TemplateResponse(
        request, "list.html",
        page_context(request, board=board, notices=[], category="", search_type=search_type, q=q,
                     show_board=True, **data),
    )


@app.get("/b/{slug}", response_class=HTMLResponse)
def board_list(request: Request, slug: str, page: int = 1, category: str = "",
               search_type: str = "title_content", q: str = ""):
    board = get_board(slug)
    data = list_posts(slug, page, category, search_type, q)
    notices = list_notices(slug) if page == 1 and not q and not category else []
    return templates.TemplateResponse(
        request, "list.html",
        page_context(request, board=board, notices=notices, category=category,
                     search_type=search_type, q=q, show_board=False, **data),
    )


@app.get("/b/{slug}/write", response_class=HTMLResponse)
def write_form(request: Request, slug: str):
    return templates.TemplateResponse(
        request, "write.html", page_context(request, board=get_board(slug), post=None, error=None)
    )


@app.post("/b/{slug}/write")
async def write_submit(request: Request, slug: str, title: str = Form(""), content: str = Form(""),
                       author: str = Form(""), password: str = Form(""), category: str = Form(""),
                       demo_url: str = Form(""), repo_url: str = Form(""), tags: str = Form(""),
                       video: UploadFile | None = File(None)):
    try:
        data = await read_upload(video)
        if data:
            check_video(data)  # 글을 만들기 전에 먼저 검사
        links, tag_list = clean_links(form_links(demo_url, repo_url)), clean_tags(tags)
        post_id = create_post(slug, category, title, content, author, password)
        try:
            if links or tag_list:
                set_meta(post_id, password, links, tag_list)
            if data:
                attach_video(post_id, password, data)
        except HTTPException:
            delete_post(post_id, password)  # 링크·영상이 실패하면 글도 남기지 않음
            raise
    except HTTPException as e:
        form = {"title": title, "content": content, "author": author, "category": category,
                "links": form_links(demo_url, repo_url), "tags": [tags] if tags else []}
        return templates.TemplateResponse(
            request, "write.html",
            page_context(request, board=get_board(slug), post=form, error=e.detail),
            status_code=e.status_code,
        )
    return RedirectResponse(f"/p/{post_id}", status_code=303)


@app.get("/tag/{tag}", response_class=HTMLResponse)
def tag_list(request: Request, tag: str, page: int = 1):
    tag = tag.strip().lstrip("#").lower()
    board = {"slug": "tag", "name": f"#{tag}", "description": f"'{tag}' 태그가 붙은 글입니다.",
             "category_list": [], "writable": False}
    data = list_posts(None, page, tag=tag)
    return templates.TemplateResponse(
        request, "list.html",
        page_context(request, board=board, notices=[], category="", search_type="title_content", q="",
                     show_board=True, tag=tag, **data),
    )


@app.get("/p/{post_id}", response_class=HTMLResponse)
def view_post(request: Request, post_id: int):
    viewed = [v for v in request.cookies.get("viewed", "").split(",") if v]
    first_view = str(post_id) not in viewed
    post = fetch_post(post_id, count_view=first_view)
    board = get_board(post["board"])
    resp = templates.TemplateResponse(
        request, "view.html",
        page_context(request, board=board, post=post, liked=request.cookies.get(f"vote_{post_id}"),
                     below=list_posts(post["board"])["posts"][:15]),
    )
    if first_view:
        resp.set_cookie("viewed", ",".join([*viewed[-200:], str(post_id)]), max_age=86400, httponly=True)
    return resp


@app.post("/p/{post_id}/vote")
def vote(request: Request, post_id: int, kind: str = Form("like")):
    redirect = RedirectResponse(f"/p/{post_id}#vote", status_code=303)
    if request.cookies.get(f"vote_{post_id}"):
        return redirect
    kind = "like" if kind == "like" else "dislike"
    db.rpc("board_vote", p_id=post_id, p_kind=kind)
    redirect.set_cookie(f"vote_{post_id}", "likes" if kind == "like" else "dislikes",
                        max_age=86400 * 365, httponly=True)
    return redirect


@app.get("/p/{post_id}/edit", response_class=HTMLResponse)
def edit_check(request: Request, post_id: int, action: str = "edit"):
    post = fetch_post(post_id)
    return templates.TemplateResponse(
        request, "password.html",
        page_context(request, board=get_board(post["board"]), post=post, action=action, error=None),
    )


@app.post("/p/{post_id}/edit", response_class=HTMLResponse)
def edit_post(request: Request, post_id: int, password: str = Form(""), action: str = Form("edit"),
              title: str | None = Form(None), content: str | None = Form(None),
              category: str | None = Form(None), demo_url: str | None = Form(None),
              repo_url: str | None = Form(None), tags: str | None = Form(None)):
    post = fetch_post(post_id)
    board = get_board(post["board"])
    try:
        if action == "delete":
            slug = delete_post(post_id, password)
            return RedirectResponse(f"/b/{slug}", status_code=303)
        if title is None:  # 비밀번호 확인 단계 → 수정 폼 표시
            verify_post_password(post_id, password)
            return templates.TemplateResponse(
                request, "write.html",
                page_context(request, board=board, post=post, error=None, password=password),
            )
        links = clean_links(form_links(demo_url, repo_url))
        tag_list = clean_tags(tags or "")
        update_post(post_id, password, title, content, category)
        # 폼의 데모·저장소 칸이 바뀐 링크만 교체하고, 그 밖의 링크(API로 단 것)는 유지
        firsts = {k: next((l for l in post["links"] if l["kind"] == k), None) for k in ("demo", "repo")}
        others = [l for l in post["links"] if l is not firsts.get(l["kind"])]
        set_meta(post_id, password, links + others, tag_list)
    except HTTPException as e:
        return templates.TemplateResponse(
            request, "password.html",
            page_context(request, board=board, post=post, action=action, error=e.detail),
            status_code=e.status_code,
        )
    return RedirectResponse(f"/p/{post_id}", status_code=303)


@app.post("/p/{post_id}/comments")
def add_comment(post_id: int, author: str = Form(""), password: str = Form(""), content: str = Form("")):
    try:
        cid = create_comment(post_id, author, password, content)
    except HTTPException:
        return RedirectResponse(f"/p/{post_id}#comments", status_code=303)
    return RedirectResponse(f"/p/{post_id}#c{cid}", status_code=303)


@app.post("/c/{comment_id}/delete")
def delete_comment(comment_id: int, post_id: int = Form(...), password: str = Form("")):
    try:
        db.rpc("board_delete_comment", p_id=comment_id, p_password=password)
    except HTTPException as e:
        if e.status_code != 403:
            raise
    return RedirectResponse(f"/p/{post_id}#comments", status_code=303)


@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"ok": True}


LLMS_TXT = (BASE / "llms.txt").read_text(encoding="utf-8")
AGENT_PROMPT = (BASE / "agent_prompt.txt").read_text(encoding="utf-8")
AGENT_VIDEO_PY = (BASE / "agent_video.py").read_text(encoding="utf-8")


def agent_prompt(request: Request) -> str:
    return AGENT_PROMPT.format(base=str(request.base_url).rstrip("/"))


@app.get("/agent", response_class=HTMLResponse)
def agent_page(request: Request):
    """에이전트에 붙여 넣을 프롬프트 (녹화·업로드 안내) + 복사 버튼."""
    return templates.TemplateResponse(request, "agent.html", page_context(request, prompt=agent_prompt(request)))


@app.get("/agent/video.py", include_in_schema=False)
def agent_video_script(request: Request):
    """설치 없이 `uv run <주소>` 로 실행하는 녹화·업로드 스크립트 (공개 글쓰기 폼 사용, 키 불필요)."""
    base = str(request.base_url).rstrip("/")
    return PlainTextResponse(AGENT_VIDEO_PY.replace("{base}", base), media_type="text/plain; charset=utf-8")


@app.get("/agent.txt", include_in_schema=False)
def agent_prompt_txt(request: Request):
    return PlainTextResponse(agent_prompt(request), media_type="text/plain; charset=utf-8")


@app.get("/llms.txt", include_in_schema=False)
@app.get("/llm.txt", include_in_schema=False)
def llms_txt():
    """AI가 이 사이트·API·MCP·CLI를 한 번에 파악하도록 정리한 안내 (llmstxt.org 형식)."""
    return PlainTextResponse(LLMS_TXT, media_type="text/plain; charset=utf-8")


# ---------------------------------------------------------------- JSON API (MCP 서버가 사용)
API_KEY = os.environ.get("BOARD_API_KEY", "")


def require_key(x_api_key: str | None) -> None:
    if API_KEY and x_api_key != API_KEY:
        raise HTTPException(401, "API 키가 올바르지 않습니다.")


class LinkIn(BaseModel):
    kind: str = Field("link", description="demo(데모·배포 주소), repo(GitHub 등 저장소), link(기타)")
    url: str


class PostIn(BaseModel):
    board: str = Field(description="게시판 slug (free, qna, info, humor)")
    title: str
    content: str
    author: str = "AI 어시스턴트"
    password: str
    category: str = ""
    links: list[LinkIn] = Field(default_factory=list, description="데모·저장소 등 링크 (5개까지)")
    tags: list[str] = Field(default_factory=list, description="태그 (8개까지, 예: python, fastapi)")


class PostPatch(BaseModel):
    password: str
    title: str | None = None
    content: str | None = None
    category: str | None = None
    links: list[LinkIn] | None = Field(None, description="주면 링크 전체를 교체")
    tags: list[str] | None = Field(None, description="주면 태그 전체를 교체")


class PasswordIn(BaseModel):
    password: str


class CommentIn(BaseModel):
    content: str
    author: str = "AI 어시스턴트"
    password: str


@app.get("/api/boards")
def api_boards():
    return [
        {"slug": b["slug"], "name": b["name"], "description": b["description"],
         "categories": b["category_list"], "writable": b["writable"]}
        for b in get_boards()
    ]


@app.get("/api/posts")
def api_posts(board: str | None = None, page: int = 1, category: str = "",
              search_type: str = "title_content", q: str = "", best: bool = False, tag: str = ""):
    if board:
        get_board(board)
    data = list_posts(board, page, category, search_type, q, best, tag)
    return {k: data[k] for k in ("posts", "total", "page", "pages")}


@app.get("/api/posts/{post_id}")
def api_post(request: Request, post_id: int):
    post = fetch_post(post_id)
    post["url"] = str(request.url_for("view_post", post_id=post_id))
    return post


@app.post("/api/posts", status_code=201)
def api_create_post(request: Request, body: PostIn, x_api_key: str | None = Header(None)):
    require_key(x_api_key)
    links = clean_links([link.model_dump() for link in body.links])
    tags = clean_tags(body.tags)
    post_id = create_post(body.board, body.category, body.title, body.content, body.author,
                          body.password, via="mcp")
    if links or tags:
        try:
            set_meta(post_id, body.password, links, tags)
        except HTTPException:
            delete_post(post_id, body.password)
            raise
    return {"id": post_id, "url": str(request.url_for("view_post", post_id=post_id))}


@app.patch("/api/posts/{post_id}")
def api_update_post(request: Request, post_id: int, body: PostPatch, x_api_key: str | None = Header(None)):
    require_key(x_api_key)
    links = None if body.links is None else clean_links([link.model_dump() for link in body.links])
    tags = None if body.tags is None else clean_tags(body.tags)
    update_post(post_id, body.password, body.title, body.content, body.category)
    if links is not None or tags is not None:
        cur = fetch_post(post_id)
        set_meta(post_id, body.password, cur["links"] if links is None else links,
                 cur["tags"] if tags is None else tags)
    return {"id": post_id, "url": str(request.url_for("view_post", post_id=post_id))}


@app.delete("/api/posts/{post_id}")
def api_delete_post(post_id: int, body: PasswordIn, x_api_key: str | None = Header(None)):
    require_key(x_api_key)
    delete_post(post_id, body.password)
    return {"deleted": post_id}


@app.post("/api/posts/{post_id}/video", status_code=201)
async def api_attach_video(post_id: int, password: str = Form(...), file: UploadFile = File(...),
                           x_api_key: str | None = Header(None)):
    """글에 영상 1개 첨부 (multipart: password, file). mp4·webm, 50MB 이하."""
    require_key(x_api_key)
    data = await read_upload(file)
    if not data:
        raise HTTPException(400, "영상 파일이 비어 있습니다.")
    return attach_video(post_id, password, data)


@app.post("/api/posts/{post_id}/comments", status_code=201)
def api_create_comment(request: Request, post_id: int, body: CommentIn, x_api_key: str | None = Header(None)):
    require_key(x_api_key)
    cid = create_comment(post_id, body.author, body.password, body.content, via="mcp")
    return {"id": cid, "url": str(request.url_for("view_post", post_id=post_id)) + f"#c{cid}"}
