"""게시판 웹 서버 (HTML 화면 + JSON API)."""

from __future__ import annotations

import math
import os
import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Form, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from . import db

BASE = Path(__file__).parent
PAGE_SIZE = 20
BEST_LIKES = 10  # 추천 수가 이 이상이면 베스트


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    yield


app = FastAPI(title="오픈보드", docs_url="/api/docs", openapi_url="/api/openapi.json", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=BASE / "templates")


# ---------------------------------------------------------------- helpers
def short_date(value: str) -> str:
    """오늘 글은 HH:MM, 올해 글은 MM-DD, 그 외 YY-MM-DD (국내 게시판 관례)."""
    dt = datetime.fromisoformat(value)
    now = datetime.now()
    if dt.date() == now.date():
        return dt.strftime("%H:%M")
    if dt.year == now.year:
        return dt.strftime("%m-%d")
    return dt.strftime("%y-%m-%d")


def is_new(value: str) -> bool:
    return (datetime.now() - datetime.fromisoformat(value)).total_seconds() < 24 * 3600


templates.env.filters["short_date"] = short_date
templates.env.tests["new"] = is_new


def get_boards() -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM boards ORDER BY sort").fetchall()
    return [dict(r) | {"category_list": r["categories"].split(",")} for r in rows]


def get_board(slug: str) -> dict:
    for b in get_boards():
        if b["slug"] == slug:
            return b
    raise HTTPException(404, "존재하지 않는 게시판입니다.")


POST_COLUMNS = """
    p.id, p.board, p.category, p.title, p.author, p.is_notice, p.via, p.views, p.likes,
    p.dislikes, p.created_at,
    (SELECT COUNT(*) FROM comments c WHERE c.post_id = p.id) AS comment_count
"""

SEARCH_FIELDS = {
    "title": "p.title LIKE :q",
    "content": "p.content LIKE :q",
    "title_content": "(p.title LIKE :q OR p.content LIKE :q)",
    "author": "p.author LIKE :q",
}


def list_posts(
    board: str | None,
    page: int = 1,
    category: str = "",
    search_type: str = "title_content",
    q: str = "",
    best: bool = False,
) -> dict:
    where, params = ["p.is_notice = 0"], {}
    if board:
        where.append("p.board = :board")
        params["board"] = board
    if category:
        where.append("p.category = :category")
        params["category"] = category
    if q:
        where.append(SEARCH_FIELDS.get(search_type, SEARCH_FIELDS["title_content"]))
        params["q"] = f"%{q}%"
    if best:
        where.append(f"p.likes >= {BEST_LIKES}")
    clause = " AND ".join(where)
    page = max(page, 1)
    with db.connect() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM posts p WHERE {clause}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT {POST_COLUMNS}, b.name AS board_name FROM posts p JOIN boards b ON b.slug = p.board "
            f"WHERE {clause} ORDER BY p.id DESC LIMIT :limit OFFSET :offset",
            params | {"limit": PAGE_SIZE, "offset": (page - 1) * PAGE_SIZE},
        ).fetchall()
    pages = max(1, math.ceil(total / PAGE_SIZE))
    block_start = (page - 1) // 10 * 10 + 1
    return {
        "posts": [dict(r) for r in rows],
        "total": total,
        "page": page,
        "pages": pages,
        "page_range": list(range(block_start, min(block_start + 9, pages) + 1)),
        "prev_block": block_start - 1 if block_start > 1 else None,
        "next_block": block_start + 10 if block_start + 10 <= pages else None,
    }


def list_notices(board: str | None) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute(
            f"SELECT {POST_COLUMNS} FROM posts p WHERE p.is_notice = 1 "
            "AND (:board IS NULL OR p.board = :board OR p.board = 'notice') ORDER BY p.id DESC LIMIT 5",
            {"board": board},
        ).fetchall()
    return [dict(r) for r in rows]


def fetch_post(post_id: int) -> dict:
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
        if not row:
            raise HTTPException(404, "존재하지 않는 글입니다.")
        comments = conn.execute(
            "SELECT id, author, content, via, created_at FROM comments WHERE post_id = ? ORDER BY id",
            (post_id,),
        ).fetchall()
    post = dict(row)
    post.pop("password_hash")
    post["comments"] = [dict(c) for c in comments]
    return post


def create_post(board: str, category: str, title: str, content: str, author: str,
                password: str, via: str = "web") -> int:
    b = get_board(board)
    title, content, author = title.strip(), content.strip(), author.strip()
    if not title or not content or not author or not password:
        raise HTTPException(400, "제목, 내용, 글쓴이, 비밀번호를 모두 입력해 주세요.")
    if board == "notice":
        raise HTTPException(403, "공지사항 게시판에는 운영자만 글을 쓸 수 있습니다.")
    if category and category not in b["category_list"]:
        raise HTTPException(400, f"말머리는 {', '.join(b['category_list'])} 중 하나여야 합니다.")
    with db.connect() as conn:
        cur = conn.execute(
            "INSERT INTO posts(board, category, title, content, author, password_hash, via) "
            "VALUES (?,?,?,?,?,?,?)",
            (board, category, title[:200], content, author[:30], db.hash_password(password), via),
        )
        return cur.lastrowid


def verify_post_password(post_id: int, password: str) -> sqlite3.Row:
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
    if not row:
        raise HTTPException(404, "존재하지 않는 글입니다.")
    if not db.check_password(password, row["password_hash"]):
        raise HTTPException(403, "비밀번호가 일치하지 않습니다.")
    return row


def update_post(post_id: int, password: str, title: str | None, content: str | None,
                category: str | None) -> None:
    row = verify_post_password(post_id, password)
    with db.connect() as conn:
        conn.execute(
            "UPDATE posts SET title = ?, content = ?, category = ?, "
            "updated_at = datetime('now','localtime') WHERE id = ?",
            (
                (title or row["title"]).strip()[:200],
                (content or row["content"]).strip(),
                row["category"] if category is None else category,
                post_id,
            ),
        )


def delete_post(post_id: int, password: str) -> str:
    row = verify_post_password(post_id, password)
    with db.connect() as conn:
        conn.execute("DELETE FROM posts WHERE id = ?", (post_id,))
    return row["board"]


def create_comment(post_id: int, author: str, password: str, content: str, via: str = "web") -> int:
    if not author.strip() or not password or not content.strip():
        raise HTTPException(400, "닉네임, 비밀번호, 내용을 입력해 주세요.")
    fetch_post(post_id)
    with db.connect() as conn:
        cur = conn.execute(
            "INSERT INTO comments(post_id, author, password_hash, content, via) VALUES (?,?,?,?,?)",
            (post_id, author.strip()[:30], db.hash_password(password), content.strip(), via),
        )
        return cur.lastrowid


def page_context(request: Request, **extra) -> dict:
    return {"request": request, "boards": get_boards(), **extra}


# ---------------------------------------------------------------- HTML 화면
@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    boards = [b for b in get_boards() if b["slug"] != "notice"]
    previews = {b["slug"]: list_posts(b["slug"])["posts"][:6] for b in boards}
    best = list_posts(None, best=True)["posts"][:10]
    return templates.TemplateResponse(
        request, "home.html",
        page_context(request, previews=previews, best=best, notices=list_notices(None),
                     preview_boards=boards),
    )


@app.get("/best", response_class=HTMLResponse)
def best_board(request: Request, page: int = 1, search_type: str = "title_content", q: str = ""):
    board = {"slug": "best", "name": "베스트", "description": f"추천 {BEST_LIKES}개 이상을 받은 인기글 모음입니다.",
             "category_list": []}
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
def write_submit(request: Request, slug: str, title: str = Form(""), content: str = Form(""),
                 author: str = Form(""), password: str = Form(""), category: str = Form("")):
    try:
        post_id = create_post(slug, category, title, content, author, password)
    except HTTPException as e:
        form = {"title": title, "content": content, "author": author, "category": category}
        return templates.TemplateResponse(
            request, "write.html",
            page_context(request, board=get_board(slug), post=form, error=e.detail),
            status_code=e.status_code,
        )
    return RedirectResponse(f"/p/{post_id}", status_code=303)


@app.get("/p/{post_id}", response_class=HTMLResponse)
def view_post(request: Request, post_id: int):
    viewed = request.cookies.get("viewed", "").split(",")
    if str(post_id) not in viewed:
        with db.connect() as conn:
            conn.execute("UPDATE posts SET views = views + 1 WHERE id = ?", (post_id,))
    post = fetch_post(post_id)
    board = get_board(post["board"])
    with db.connect() as conn:
        nav = {
            "prev": conn.execute("SELECT id, title FROM posts WHERE board=? AND id<? ORDER BY id DESC LIMIT 1",
                                 (post["board"], post_id)).fetchone(),
            "next": conn.execute("SELECT id, title FROM posts WHERE board=? AND id>? ORDER BY id LIMIT 1",
                                 (post["board"], post_id)).fetchone(),
        }
    below = list_posts(post["board"])
    resp = templates.TemplateResponse(
        request, "view.html",
        page_context(request, board=board, post=post, nav=nav, liked=request.cookies.get(f"vote_{post_id}"),
                     below=below["posts"][:15]),
    )
    if str(post_id) not in viewed:
        resp.set_cookie("viewed", ",".join([*viewed[-200:], str(post_id)]).strip(","), max_age=86400)
    return resp


@app.post("/p/{post_id}/vote")
def vote(request: Request, post_id: int, kind: str = Form("like")):
    redirect = RedirectResponse(f"/p/{post_id}#vote", status_code=303)
    if request.cookies.get(f"vote_{post_id}"):
        return redirect
    column = "likes" if kind == "like" else "dislikes"
    with db.connect() as conn:
        conn.execute(f"UPDATE posts SET {column} = {column} + 1 WHERE id = ?", (post_id,))
    redirect.set_cookie(f"vote_{post_id}", column, max_age=86400 * 365)
    return redirect


@app.get("/p/{post_id}/edit", response_class=HTMLResponse)
def edit_check(request: Request, post_id: int, action: str = "edit"):
    post = fetch_post(post_id)
    return templates.TemplateResponse(
        request, "password.html", page_context(request, board=get_board(post["board"]), post=post,
                                               action=action, error=None),
    )


@app.post("/p/{post_id}/edit", response_class=HTMLResponse)
def edit_post(request: Request, post_id: int, password: str = Form(""), action: str = Form("edit"),
              title: str | None = Form(None), content: str | None = Form(None),
              category: str | None = Form(None)):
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
        update_post(post_id, password, title, content, category)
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
def delete_comment(comment_id: int, password: str = Form("")):
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM comments WHERE id = ?", (comment_id,)).fetchone()
        if not row:
            raise HTTPException(404, "존재하지 않는 댓글입니다.")
        if db.check_password(password, row["password_hash"]):
            conn.execute("DELETE FROM comments WHERE id = ?", (comment_id,))
    return RedirectResponse(f"/p/{row['post_id']}#comments", status_code=303)


@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"ok": True}


# ---------------------------------------------------------------- JSON API (MCP 서버가 사용)
API_KEY = os.environ.get("BOARD_API_KEY", "")


def require_key(x_api_key: str | None) -> None:
    if API_KEY and x_api_key != API_KEY:
        raise HTTPException(401, "API 키가 올바르지 않습니다.")


class PostIn(BaseModel):
    board: str = Field(description="게시판 slug (free, qna, info, humor)")
    title: str
    content: str
    author: str = "AI 어시스턴트"
    password: str
    category: str = ""


class PostPatch(BaseModel):
    password: str
    title: str | None = None
    content: str | None = None
    category: str | None = None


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
         "categories": b["category_list"], "writable": b["slug"] != "notice"}
        for b in get_boards()
    ]


@app.get("/api/posts")
def api_posts(board: str | None = None, page: int = 1, category: str = "",
              search_type: str = "title_content", q: str = "", best: bool = False):
    if board:
        get_board(board)
    data = list_posts(board, page, category, search_type, q, best)
    return {k: data[k] for k in ("posts", "total", "page", "pages")}


@app.get("/api/posts/{post_id}")
def api_post(request: Request, post_id: int):
    post = fetch_post(post_id)
    post["url"] = str(request.url_for("view_post", post_id=post_id))
    return post


@app.post("/api/posts", status_code=201)
def api_create_post(request: Request, body: PostIn, x_api_key: str | None = Header(None)):
    require_key(x_api_key)
    post_id = create_post(body.board, body.category, body.title, body.content, body.author,
                          body.password, via="mcp")
    return {"id": post_id, "url": str(request.url_for("view_post", post_id=post_id))}


@app.patch("/api/posts/{post_id}")
def api_update_post(request: Request, post_id: int, body: PostPatch, x_api_key: str | None = Header(None)):
    require_key(x_api_key)
    update_post(post_id, body.password, body.title, body.content, body.category)
    return {"id": post_id, "url": str(request.url_for("view_post", post_id=post_id))}


@app.delete("/api/posts/{post_id}")
def api_delete_post(post_id: int, body: PasswordIn, x_api_key: str | None = Header(None)):
    require_key(x_api_key)
    delete_post(post_id, body.password)
    return {"deleted": post_id}


@app.post("/api/posts/{post_id}/comments", status_code=201)
def api_create_comment(request: Request, post_id: int, body: CommentIn, x_api_key: str | None = Header(None)):
    require_key(x_api_key)
    cid = create_comment(post_id, body.author, body.password, body.content, via="mcp")
    return {"id": cid, "url": str(request.url_for("view_post", post_id=post_id)) + f"#c{cid}"}
