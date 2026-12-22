"""보안·API 점검: 공개 키 직접 접근, DB 비밀번호 검사, 쓰기 API 키, 비밀번호 해시 노출, 깃 비밀 값.

실행: uv run python tests/security_check.py [게시판 주소]   (.env 의 SUPABASE_URL/SUPABASE_KEY 사용)
"""

from __future__ import annotations

import subprocess
import sys

import httpx

from board_web.db import load_env_file  # .env 읽기
import os

load_env_file()
BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
SB = os.environ["SUPABASE_URL"].rstrip("/") + "/rest/v1"
SB_H = {"apikey": os.environ["SUPABASE_KEY"], "Content-Type": "application/json"}
results: list[tuple[bool, str]] = []


def check(ok: bool, name: str) -> None:
    results.append((ok, name))
    print(f"{'✔' if ok else '✘'} {len(results):2d}. {name}", flush=True)


with httpx.Client(timeout=60) as c:
    # DB (Supabase) — 공개 키로 할 수 있는 것과 없는 것
    check(c.get(f"{SB}/posts?select=*", headers=SB_H).status_code in (401, 403), "공개 키로 posts 테이블 직접 읽기 차단")
    check(c.get(f"{SB}/comments?select=*", headers=SB_H).status_code in (401, 403), "공개 키로 comments 테이블 직접 읽기 차단")
    check(c.post(f"{SB}/posts", headers=SB_H, json={"board": "free", "title": "x", "content": "x", "author": "x",
                                                    "password_hash": "x"}).status_code in (401, 403),
          "공개 키로 posts 테이블 직접 쓰기 차단")
    check(c.post(f"{SB}/rpc/_board_check_post", headers=SB_H, json={"p_id": 3, "p_password": "x"}).status_code
          in (401, 403, 404), "내부 함수(_board_check_post) 호출 차단")
    r = c.post(f"{SB}/rpc/board_delete_post", headers=SB_H, json={"p_id": 3, "p_password": "wrong"})
    check(r.status_code >= 400 and r.json().get("hint") == "403", "DB 함수가 틀린 비밀번호 삭제 거절")
    r = c.post(f"{SB}/rpc/board_update_post", headers=SB_H, json={"p_id": 1, "p_password": "admin", "p_title": "x"})
    check(r.status_code >= 400 and r.json().get("hint") == "403", "공지 글은 비밀번호가 맞아도 수정 거절")
    r = c.post(f"{SB}/rpc/board_get_post", headers=SB_H, json={"p_id": 3})
    check(r.status_code == 200 and "password_hash" not in r.text, "글 조회 결과에 비밀번호 해시 없음")

    # 게시판 서버 API
    body = {"board": "free", "title": "t", "content": "c", "password": "p"}
    check(c.post(f"{BASE}/api/posts", json=body).status_code == 401, "API 키 없이 글쓰기 거절 (401)")
    check(c.post(f"{BASE}/api/posts", json=body, headers={"X-API-Key": "wrong"}).status_code == 401,
          "틀린 API 키로 글쓰기 거절 (401)")
    key = {"X-API-Key": os.environ.get("BOARD_API_KEY", "")}
    check(c.post(f"{BASE}/api/posts", json=body | {"board": "notice"}, headers=key).status_code == 403,
          "공지사항 게시판 글쓰기 거절 (403)")
    check(c.post(f"{BASE}/api/posts", json=body | {"category": "없는말머리"}, headers=key).status_code == 400,
          "없는 말머리 거절 (400)")
    check(c.request("DELETE", f"{BASE}/api/posts/3", json={"password": "wrong"}, headers=key).status_code == 403,
          "서버 API가 틀린 비밀번호 삭제 거절 (403)")
    check(c.post(f"{BASE}/p/3/edit", data={"password": "wrong", "action": "delete"}).status_code == 403,
          "웹 화면에서 틀린 비밀번호 삭제 거절 (403)")
    check("password_hash" not in c.get(f"{BASE}/api/posts/3").text, "API 글 조회에 비밀번호 해시 없음")
    check(c.get(f"{BASE}/healthz").json() == {"ok": True}, "헬스 체크 응답")

# 깃 저장소 — 비밀 값
tracked = subprocess.run(["git", "ls-files"], capture_output=True, text=True).stdout.split()
check(".env" not in tracked, ".env 파일이 깃에 올라가지 않음")
history = subprocess.run(["git", "log", "-p", "--all"], capture_output=True, text=True, encoding="utf-8").stdout
secrets = [os.environ["SUPABASE_KEY"], os.environ.get("BOARD_API_KEY") or "\0"]
check(not any(s in history for s in secrets), "깃 전체 이력에 Supabase 키·API 키 없음")

passed = sum(ok for ok, _ in results)
print(f"\n{passed}/{len(results)} 통과")
sys.exit(0 if passed == len(results) else 1)
