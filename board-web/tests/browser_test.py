"""Playwright 브라우저 테스트: 글쓰기 → 수정 → 잘못된 비밀번호 차단 → 댓글 → 삭제.

실행: uv run python tests/browser_test.py [게시판 주소]   (기본 http://127.0.0.1:8000)
"""

from __future__ import annotations

import sys
import time

from playwright.sync_api import expect, sync_playwright

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
TAG = time.strftime("%H%M%S")
TITLE = f"브라우저 테스트 {TAG}"
XSS = "<script>window.__xss = 1</script><b>굵게?</b>"


def step(msg: str) -> None:
    print(f"✔ {msg}", flush=True)


def main() -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 375, "height": 800})  # 모바일 폭
        page.set_default_timeout(60_000)  # 무료 서버가 잠들어 있으면 첫 응답이 느림

        # 1. 글쓰기
        page.goto(f"{BASE}/b/free")
        page.get_by_role("link", name="글쓰기", exact=True).click()
        page.fill("input[name=author]", "플레이라이트")
        page.fill("input[name=password]", "pw1234")
        page.select_option("select[name=category]", "잡담")
        page.fill("input[name=title]", TITLE)
        page.fill("textarea[name=content]", f"본문입니다.\n{XSS}")
        page.get_by_role("button", name="등록").click()
        expect(page.locator(".post-head h2")).to_contain_text(TITLE)
        post_url = page.url
        step(f"글쓰기 성공: {post_url}")

        # 2. 사용자 입력이 HTML로 실행되지 않음
        expect(page.locator(".post-body")).to_contain_text("<script>window.__xss = 1</script>")
        assert page.evaluate("window.__xss") is None, "스크립트가 실행됨!"
        assert page.locator(".post-body b").count() == 0, "HTML 태그가 렌더링됨!"
        step("본문의 <script>·<b> 태그가 글자로만 표시됨")

        # 3. 목록에 보이는지
        page.goto(f"{BASE}/b/free")
        expect(page.locator(".post-list")).to_contain_text(TITLE)
        step("목록에 새 글이 보임")

        # 4. 틀린 비밀번호로 수정 시도 → 차단
        page.goto(post_url)
        page.get_by_role("link", name="수정", exact=True).click()
        page.fill("input[name=password]", "wrong")
        page.get_by_role("button", name="확인").click()
        expect(page.locator(".alert")).to_contain_text("비밀번호가 일치하지 않습니다")
        step("틀린 비밀번호로 수정 차단됨")

        # 5. 올바른 비밀번호로 수정
        page.fill("input[name=password]", "pw1234")
        page.get_by_role("button", name="확인").click()
        page.fill("input[name=title]", TITLE + " (수정됨)")
        page.get_by_role("button", name="수정 완료").click()
        expect(page.locator(".post-head h2")).to_contain_text("(수정됨)")
        step("수정 성공")

        # 6. 댓글
        page.fill(".comment-form input[name=author]", "댓글러")
        page.fill(".comment-form input[name=password]", "c1")
        page.fill(".comment-form textarea[name=content]", "댓글 테스트")
        page.locator(".comment-form").get_by_role("button", name="등록").click()
        expect(page.locator(".comments")).to_contain_text("댓글 테스트")
        step("댓글 등록 성공")

        # 7. 틀린 비밀번호로 삭제 시도 → 차단, 올바른 비밀번호로 삭제
        page.get_by_role("link", name="삭제", exact=True).click()
        page.fill("input[name=password]", "nope")
        page.get_by_role("button", name="삭제").click()
        expect(page.locator(".alert")).to_contain_text("비밀번호가 일치하지 않습니다")
        step("틀린 비밀번호로 삭제 차단됨")
        page.fill("input[name=password]", "pw1234")
        page.get_by_role("button", name="삭제").click()
        page.wait_for_url(f"{BASE}/b/free")
        expect(page.locator(".post-list")).not_to_contain_text(TITLE)
        page.screenshot(path="tests/last-mobile.png", full_page=True)
        resp = page.goto(post_url)
        assert resp is not None and resp.status == 404, f"삭제된 글이 아직 열림 ({resp and resp.status})"
        step("삭제 성공 (목록에서 사라지고 404)")

        browser.close()
    print("모든 브라우저 테스트 통과")


if __name__ == "__main__":
    main()
