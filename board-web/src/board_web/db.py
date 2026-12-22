"""SQLite 저장소: 게시판 / 게시글 / 댓글."""

from __future__ import annotations

import hashlib
import hmac
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(os.environ.get("BOARD_DB", Path.cwd() / "board.db"))

BOARDS = [
    # slug, 이름, 설명, 말머리(분류)
    ("free", "자유게시판", "자유롭게 이야기를 나누는 공간입니다.", "잡담,질문,정보,후기"),
    ("qna", "질문/답변", "궁금한 것을 묻고 답하는 게시판입니다.", "개발,하드웨어,소프트웨어,기타"),
    ("info", "정보공유", "유용한 정보와 팁을 공유해 주세요.", "뉴스,팁,강좌,자료"),
    ("humor", "유머", "웃긴 글, 짤, 썰을 올리는 곳입니다.", "유머,짤,썰"),
    ("notice", "공지사항", "운영진 공지사항입니다.", "공지,안내"),
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS boards (
    slug TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    categories TEXT NOT NULL,
    sort INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    board TEXT NOT NULL REFERENCES boards(slug),
    category TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    author TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    is_notice INTEGER NOT NULL DEFAULT 0,
    via TEXT NOT NULL DEFAULT 'web',
    views INTEGER NOT NULL DEFAULT 0,
    likes INTEGER NOT NULL DEFAULT 0,
    dislikes INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_posts_board ON posts(board, id DESC);
CREATE TABLE IF NOT EXISTS comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    author TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    content TEXT NOT NULL,
    via TEXT NOT NULL DEFAULT 'web',
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_comments_post ON comments(post_id, id);
"""


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 100_000)
    return salt.hex() + "$" + digest.hex()


def check_password(password: str, stored: str) -> bool:
    try:
        salt_hex, digest_hex = stored.split("$", 1)
    except ValueError:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), 100_000)
    return hmac.compare_digest(digest.hex(), digest_hex)


@contextmanager
def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        for i, (slug, name, desc, cats) in enumerate(BOARDS):
            conn.execute(
                "INSERT INTO boards(slug, name, description, categories, sort) VALUES (?,?,?,?,?) "
                "ON CONFLICT(slug) DO UPDATE SET name=excluded.name, description=excluded.description, "
                "categories=excluded.categories, sort=excluded.sort",
                (slug, name, desc, cats, i),
            )
        if conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0:
            _seed(conn)


def _seed(conn: sqlite3.Connection) -> None:
    pw = hash_password("admin")
    samples = [
        ("notice", "공지", "커뮤니티 이용 규칙 안내", "서로 존중하는 커뮤니티를 만들어 주세요.\n\n1. 욕설·비방 금지\n2. 광고·도배 금지\n3. 개인정보 노출 금지", "운영자", 1, 0),
        ("notice", "안내", "MCP로 글쓰기 기능이 추가되었습니다", "이제 AI 어시스턴트가 MCP 서버를 통해 게시판에 직접 글을 쓸 수 있습니다.\nMCP로 작성된 글에는 🤖 표시가 붙습니다.", "운영자", 1, 0),
        ("free", "잡담", "오늘 점심 뭐 드셨나요?", "저는 김치찌개 먹었습니다. 추천 메뉴 있으면 알려주세요!", "배고픈개발자", 0, 12),
        ("free", "정보", "겨울철 노트북 배터리 관리 팁", "추운 곳에 오래 두면 배터리가 빨리 닳습니다.\n실내에서 충분히 데운 뒤 켜는 게 좋아요.", "테크러버", 0, 27),
        ("free", "후기", "기계식 키보드 한 달 사용 후기", "적축으로 샀는데 생각보다 조용하고 좋네요. 손목 받침대는 필수입니다.", "타자왕", 0, 8),
        ("qna", "개발", "파이썬 uv 쓰시는 분 계신가요?", "pip 대신 uv로 넘어가려고 하는데 장단점이 궁금합니다.", "초보코더", 0, 5),
        ("info", "팁", "VS Code 단축키 모음", "Ctrl+P : 파일 찾기\nCtrl+Shift+P : 명령 팔레트\nAlt+↑/↓ : 줄 이동", "단축키마스터", 0, 41),
        ("humor", "썰", "회의 중에 마이크 켜져 있던 썰", "다들 조심하세요... 혼잣말이 전부 들렸습니다.", "익명", 0, 33),
    ]
    for board, cat, title, content, author, notice, likes in samples:
        cur = conn.execute(
            "INSERT INTO posts(board, category, title, content, author, password_hash, is_notice, likes, views) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (board, cat, title, content, author, pw, notice, likes, likes * 7 + 3),
        )
        if likes > 10:
            conn.execute(
                "INSERT INTO comments(post_id, author, password_hash, content) VALUES (?,?,?,?)",
                (cur.lastrowid, "지나가던사람", pw, "좋은 글 감사합니다!"),
            )
