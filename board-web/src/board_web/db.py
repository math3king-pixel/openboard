"""Supabase 저장소 접근 (PostgREST RPC).

글·댓글 테이블은 공개 키로 직접 접근할 수 없고, DB 함수(board_*)만 호출할 수 있다.
비밀번호 검사도 DB 함수 안에서 한다 (supabase/migrations/001_board.sql).

환경 변수 (.env 또는 배포 환경): SUPABASE_URL, SUPABASE_KEY (publishable/anon 키)
"""

from __future__ import annotations

import os
from pathlib import Path

import httpx
from fastapi import HTTPException


def load_env_file() -> None:
    """프로젝트 폴더의 .env 를 읽어 환경 변수로 넣는다 (이미 있는 값은 덮어쓰지 않음)."""
    for folder in (Path.cwd(), *Path.cwd().parents):
        env = folder / ".env"
        if env.is_file():
            for line in env.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
            return


load_env_file()

_client: httpx.Client | None = None


def client() -> httpx.Client:
    global _client
    if _client is None:
        url = os.environ.get("SUPABASE_URL", "").rstrip("/")
        key = os.environ.get("SUPABASE_KEY", "")
        if not url or not key:
            raise RuntimeError("SUPABASE_URL, SUPABASE_KEY 환경 변수(.env)를 설정해 주세요.")
        headers = {"apikey": key}
        if key.startswith("eyJ"):  # 예전 형식(JWT) anon 키
            headers["Authorization"] = f"Bearer {key}"
        _client = httpx.Client(base_url=f"{url}/rest/v1", headers=headers, timeout=15)
    return _client


def _raise_for(resp: httpx.Response) -> None:
    if resp.status_code < 400:
        return
    try:
        err = resp.json()
    except ValueError:
        raise HTTPException(502, "데이터베이스 응답 오류입니다.")
    hint = str(err.get("hint") or "")
    status = int(hint) if hint.isdigit() else 500
    raise HTTPException(status, err.get("message") if status < 500 else "데이터베이스 오류가 발생했습니다.")


def rpc(name: str, **params):
    resp = client().post(f"/rpc/{name}", json=params)
    _raise_for(resp)
    return resp.json() if resp.content else None


def boards() -> list[dict]:
    resp = client().get("/boards", params={"select": "*", "order": "sort"})
    _raise_for(resp)
    return resp.json()


# ------------------------------------------------------------------ 영상 (Supabase Storage, 버킷 videos)
VIDEO_BUCKET = "videos"
VIDEO_MAX_BYTES = 50 * 1024 * 1024  # 버킷 제한과 같음


def video_kind(data: bytes) -> tuple[str, str] | None:
    """파일 앞부분(시그니처)으로 형식을 판별한다. 확장자·브라우저가 준 타입은 믿지 않는다."""
    if data[:4] == b"\x1a\x45\xdf\xa3":
        return "video/webm", "webm"
    if data[4:8] == b"ftyp":
        return "video/mp4", "mp4"
    return None


def _storage_url(path: str = "") -> str:
    return os.environ["SUPABASE_URL"].rstrip("/") + "/storage/v1" + path


def upload_video(path: str, data: bytes, mime: str) -> None:
    resp = client().post(_storage_url(f"/object/{VIDEO_BUCKET}/{path}"), content=data,
                         headers={"Content-Type": mime, "x-upsert": "false"}, timeout=120)
    if resp.status_code >= 400:
        raise HTTPException(400 if resp.status_code < 500 else 502,
                            f"영상 업로드에 실패했습니다 ({resp.status_code}).")


def delete_video_file(path: str) -> None:
    """글에서 떼어진(연결 없는) 파일만 지워진다 (storage RLS). 실패해도 글 동작은 막지 않는다."""
    try:
        client().request("DELETE", _storage_url(f"/object/{VIDEO_BUCKET}"), json={"prefixes": [path]})
    except httpx.HTTPError:
        pass


def video_public_url(path: str) -> str:
    return _storage_url(f"/object/public/{VIDEO_BUCKET}/{path}")
