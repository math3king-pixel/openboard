"""openboard — 오픈보드 게시판 CLI.

MCP 서버와 같은 기능(게시판·글·댓글)을 터미널에서 쓰고, 저장소 안에서는 테스트·배포도 실행한다.

  openboard status                         서버 상태·설정 확인
  openboard boards                         게시판 목록
  openboard list [-b free] [--best]        글 목록
  openboard search 검색어 [-b free]        검색
  openboard read 12                        글 읽기
  openboard write -b free -t 제목 -c 본문  글쓰기 (-f 파일, -c - 이면 표준 입력)
  openboard edit 12 -t 새제목              수정
  openboard delete 12                      삭제
  openboard comment 12 -c 내용             댓글
  openboard video 12 demo.webm             영상 첨부 (write --video 로 한 번에도 가능)
  openboard agent                          AI 에이전트용 프롬프트 (녹화·업로드 안내)
  openboard dev test|security|shots|record|deploy  저장소 안에서 테스트·녹화·배포

모든 조회 명령은 --json 으로 원본 데이터를 출력한다. 설정은 .env (core.py 참고).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import core

SEARCH_TYPES = ["title_content", "title", "content", "author"]


def _out(args: argparse.Namespace, data, text: str) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2) if args.json else text)


def _read_body(value: str | None, file: str | None) -> str:
    if file:
        return Path(file).read_text(encoding="utf-8")
    if value == "-":
        # Windows 파이프는 시스템 인코딩(cp949)으로 풀려 한글이 깨지므로 바이트로 읽어 UTF-8 우선 해석
        raw = sys.stdin.buffer.read()
        try:
            return raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            import locale
            return raw.decode(locale.getpreferredencoding(False), errors="replace")
    return value or ""


# ------------------------------------------------------------------ 게시판 명령
def cmd_status(args):
    t = time.perf_counter()
    boards = asyncio.run(core.boards())
    ms = int((time.perf_counter() - t) * 1000)
    info = {"url": core.board_url(), "ok": True, "response_ms": ms, "boards": len(boards),
            "api_key": bool(os.environ.get("BOARD_API_KEY")), "author": core.default_author()}
    _out(args, info,
         f"게시판   {info['url']}\n상태     정상 ({ms}ms, 게시판 {len(boards)}개)\n"
         f"쓰기 키  {'설정됨' if info['api_key'] else '없음 — 글쓰기·수정·삭제 불가 (.env 의 BOARD_API_KEY)'}\n"
         f"닉네임   {info['author']}")


def cmd_boards(args):
    data = asyncio.run(core.boards())
    _out(args, data, core.fmt_boards(data))


def cmd_list(args):
    data = asyncio.run(core.posts(args.board, args.page, args.category, args.best, tag=args.tag))
    _out(args, data, core.fmt_posts(data))


def cmd_search(args):
    data = asyncio.run(core.posts(args.board, args.page, query=args.query, search_type=args.type))
    _out(args, data, core.fmt_posts(data, args.query))


def cmd_read(args):
    data = asyncio.run(core.post(args.id))
    _out(args, data, core.fmt_post(data))


def _tags(values: list[str] | None) -> list[str] | None:
    return None if values is None else [t.strip() for t in ",".join(values).split(",") if t.strip()]


def cmd_write(args):
    body = _read_body(args.content, args.file)
    links, note = asyncio.run(core.resolve_links(args.repo or "", args.demo or ""))
    if note:
        print(note, file=sys.stderr)
    data = asyncio.run(core.create_post(args.board, args.title, body, args.category, args.author, args.password,
                                        links, _tags(args.tag)))
    msg = f"글이 등록되었습니다. #{data['id']} {data['url']}"
    if args.video:
        try:
            data["video"] = asyncio.run(core.attach_video(data["id"], args.video, args.password))
        except core.BoardError as e:
            sys.exit(f"{msg}\n영상 첨부 실패: {e}  (다시: openboard video {data['id']} 파일)")
        msg += f"\n영상 첨부: {data['video']['url']}"
    _out(args, data, msg)


def cmd_video(args):
    data = asyncio.run(core.attach_video(args.id, args.path, args.password))
    _out(args, data, f"영상이 첨부되었습니다. {data['url']} ({data['size'] // 1024}KB)")


def cmd_agent(args):
    import httpx
    text = httpx.get(core.board_url() + "/agent.txt", timeout=90).text
    print(text)


def cmd_edit(args):
    body = _read_body(args.content, args.file)
    links = None
    if args.repo is not None or args.demo is not None:
        links, note = asyncio.run(core.resolve_links(args.repo or "", args.demo or ""))
        if note:
            print(note, file=sys.stderr)
    tags = _tags(args.tag)
    if not (args.title or body or args.category is not None or links is not None or tags is not None):
        sys.exit("바꿀 내용이 없습니다. -t, -c/-f, --category, --repo/--demo, --tag 중 하나 이상을 주세요.")
    data = asyncio.run(core.update_post(args.id, args.title or "", body, args.category, args.password, links, tags))
    _out(args, data, f"글 #{args.id}이(가) 수정되었습니다. {data['url']}")


def cmd_delete(args):
    if not args.yes and sys.stdin.isatty():
        p = asyncio.run(core.post(args.id))
        if input(f"#{p['id']} 「{p['title']}」 글을 삭제할까요? 되돌릴 수 없습니다. [y/N] ").strip().lower() != "y":
            sys.exit("취소했습니다.")
    data = asyncio.run(core.delete_post(args.id, args.password))
    _out(args, data, f"글 #{args.id}이(가) 삭제되었습니다.")


def cmd_comment(args):
    body = _read_body(args.content, args.file)
    data = asyncio.run(core.create_comment(args.id, body, args.author, args.password))
    _out(args, data, f"댓글이 등록되었습니다. {data['url']}")


# ------------------------------------------------------------------ 개발 명령 (저장소 안에서)
def _repo_web() -> Path:
    for folder in (Path.cwd(), *Path.cwd().parents):
        if (folder / "board-web" / "tests").is_dir():
            return folder / "board-web"
    sys.exit("openboard 저장소 폴더 안에서 실행해 주세요 (board-web/tests 를 찾지 못했습니다).")


def _run_test(script: str, *extra: str) -> None:
    web = _repo_web()
    cmd = ["uv", "run", "python", f"tests/{script}", *extra]
    sys.exit(subprocess.call(cmd, cwd=web, env=dict(os.environ, PYTHONIOENCODING="utf-8")))


def cmd_dev_test(args):
    _run_test("browser_test.py", args.url or core.board_url())


def cmd_dev_security(args):
    _run_test("security_check.py", args.url or core.board_url())


def cmd_dev_shots(args):
    _run_test("screenshots.py", args.url or core.board_url(), str(Path(args.out).resolve()), args.prefix)


def cmd_dev_record(args):
    _run_test("record_demo.py", args.target or core.board_url(), str(Path(args.output).resolve()),
              "--mobile" if args.mobile else "--pc", str(args.seconds))


def cmd_dev_deploy(args):
    service = os.environ.get("RENDER_SERVICE_ID")
    if not service:
        sys.exit(".env 에 RENDER_SERVICE_ID 를 넣어 주세요 (Render 서비스 ID, srv-...).")
    if not shutil.which("render"):
        sys.exit("Render CLI(render)가 없습니다. 설치 후 render login 을 해 주세요.")

    def deploys() -> list[dict]:
        out = subprocess.run(["render", "deploys", "list", service, "-o", "json"], capture_output=True, text=True,
                             encoding="utf-8", check=True).stdout
        return [d.get("deploy", d) for d in json.loads(out)]

    out = subprocess.run(["render", "deploys", "create", service, "-o", "json", "--confirm"],
                         capture_output=True, text=True, encoding="utf-8")
    if out.returncode:
        sys.exit(out.stderr or out.stdout)
    d = json.loads(out.stdout)
    d = d.get("deploy", d)
    print(f"배포 시작 {d['id']} (커밋 {d.get('commit', {}).get('id', '')[:7]})", flush=True)
    for _ in range(60):
        time.sleep(10)
        st = deploys()[0]["status"]
        print(f"  {time.strftime('%H:%M:%S')} {st}", flush=True)
        if st == "live":
            print(f"배포 완료: {core.board_url()}")
            return
        if "failed" in st or st in ("canceled", "deactivated"):
            sys.exit(f"배포 실패: {st} — render logs --resources {service} 로 확인하세요.")
    sys.exit("10분 안에 끝나지 않았습니다. render deploys list 로 확인하세요.")


# ------------------------------------------------------------------ 인자 정의
def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--url", help="게시판 주소 (기본: BOARD_URL 또는 배포 주소)")
    common.add_argument("--json", action="store_true", help="원본 JSON으로 출력")

    auth = argparse.ArgumentParser(add_help=False)
    auth.add_argument("-p", "--password", default="", help="글 비밀번호 (기본: BOARD_PASSWORD)")

    p = argparse.ArgumentParser(prog="openboard", description="오픈보드 게시판 CLI (--url, --json 은 명령 뒤에)")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="명령")

    s = sub.add_parser("status", parents=[common], help="서버 상태·설정 확인")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("boards", parents=[common], help="게시판 목록과 말머리")
    s.set_defaults(func=cmd_boards)

    s = sub.add_parser("list", parents=[common], help="글 목록 (최신순, 20개씩)")
    s.add_argument("-b", "--board", default="", help="게시판 slug (free, qna, info, humor, notice)")
    s.add_argument("--category", default="", help="말머리")
    s.add_argument("--page", type=int, default=1)
    s.add_argument("--best", action="store_true", help="추천 10개 이상만")
    s.add_argument("--tag", default="", help="태그로 필터링")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("search", parents=[common], help="글 검색")
    s.add_argument("query")
    s.add_argument("-b", "--board", default="")
    s.add_argument("--type", choices=SEARCH_TYPES, default="title_content")
    s.add_argument("--page", type=int, default=1)
    s.set_defaults(func=cmd_search)

    s = sub.add_parser("read", parents=[common], help="글 읽기 (본문·댓글)")
    s.add_argument("id", type=int)
    s.set_defaults(func=cmd_read)

    s = sub.add_parser("write", parents=[common, auth], help="글쓰기")
    s.add_argument("-b", "--board", required=True)
    s.add_argument("-t", "--title", required=True)
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("-c", "--content", help="본문 ('-' 이면 표준 입력)")
    g.add_argument("-f", "--file", help="본문 파일 (UTF-8)")
    s.add_argument("--category", default="")
    s.add_argument("-a", "--author", default="")
    s.add_argument("--video", help="함께 첨부할 영상 파일 (mp4·webm, 50MB 이하)")
    s.add_argument("--repo", help="저장소 주소. auto = 현재 폴더의 git remote에서 찾기 (공개 저장소만)")
    s.add_argument("--demo", help="데모·배포 주소")
    s.add_argument("--tag", action="append", help="태그 (여러 번 또는 쉼표로 구분)")
    s.set_defaults(func=cmd_write)

    s = sub.add_parser("video", parents=[common, auth], help="글에 영상 첨부 (글 하나에 1개)")
    s.add_argument("id", type=int)
    s.add_argument("path", help="영상 파일 (mp4·webm, 50MB 이하)")
    s.set_defaults(func=cmd_video)

    s = sub.add_parser("agent", parents=[common], help="AI 에이전트에 붙여 넣을 프롬프트 출력 (녹화·업로드 안내)")
    s.set_defaults(func=cmd_agent)

    s = sub.add_parser("edit", parents=[common, auth], help="글 수정 (준 항목만 바뀜)")
    s.add_argument("id", type=int)
    s.add_argument("-t", "--title")
    g = s.add_mutually_exclusive_group()
    g.add_argument("-c", "--content")
    g.add_argument("-f", "--file")
    s.add_argument("--category")
    s.add_argument("--repo", help="저장소 주소 (auto 가능). --repo/--demo 를 주면 링크 전체 교체")
    s.add_argument("--demo")
    s.add_argument("--tag", action="append", help="주면 태그 전체 교체")
    s.set_defaults(func=cmd_edit)

    s = sub.add_parser("delete", parents=[common, auth], help="글 삭제")
    s.add_argument("id", type=int)
    s.add_argument("-y", "--yes", action="store_true", help="확인 없이 삭제")
    s.set_defaults(func=cmd_delete)

    s = sub.add_parser("comment", parents=[common, auth], help="댓글 쓰기")
    s.add_argument("id", type=int)
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("-c", "--content")
    g.add_argument("-f", "--file")
    s.add_argument("-a", "--author", default="")
    s.set_defaults(func=cmd_comment)

    dev = sub.add_parser("dev", help="저장소 안에서 테스트·배포").add_subparsers(dest="dev", required=True,
                                                                         metavar="명령")
    s = dev.add_parser("test", parents=[common], help="Playwright 브라우저 테스트 (글쓰기~삭제)")
    s.set_defaults(func=cmd_dev_test)
    s = dev.add_parser("security", parents=[common], help="보안·API 점검 17개")
    s.set_defaults(func=cmd_dev_security)
    s = dev.add_parser("shots", parents=[common], help="PC·모바일 스크린샷과 가로 넘침 측정")
    s.add_argument("out", nargs="?", default="shots", help="저장 폴더 (기본 ./shots)")
    s.add_argument("--prefix", default="")
    s.set_defaults(func=cmd_dev_shots)
    s = dev.add_parser("record", help="Playwright로 페이지를 둘러보며 영상(webm) 녹화")
    s.add_argument("target", nargs="?", help="녹화할 주소 (기본: 게시판)")
    s.add_argument("-o", "--output", default="demo.webm")
    s.add_argument("--mobile", action="store_true", help="모바일 화면(375x812)으로 녹화")
    s.add_argument("--seconds", type=int, default=30, help="대략 길이 (기본 30초)")
    s.set_defaults(func=cmd_dev_record, url=None, json=False)
    s = dev.add_parser("deploy", help="Render 배포 후 완료까지 대기 (RENDER_SERVICE_ID 필요)")
    s.set_defaults(func=cmd_dev_deploy, url=None, json=False)
    return p


def main(argv: list[str] | None = None) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # Windows 콘솔에서 한글·기호 깨짐 방지
    args = build_parser().parse_args(argv)
    if getattr(args, "url", None):
        os.environ["BOARD_URL"] = args.url
    try:
        args.func(args)
    except core.BoardError as e:
        print(e, file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
