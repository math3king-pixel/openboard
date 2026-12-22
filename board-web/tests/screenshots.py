"""주요 화면을 PC(1280)·모바일(375) 폭으로 캡처한다.

실행: uv run python tests/screenshots.py <게시판 주소> <저장 폴더> [접두어]
"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = sys.argv[1].rstrip("/")
OUT = Path(sys.argv[2])
PREFIX = sys.argv[3] if len(sys.argv) > 3 else ""
OUT.mkdir(parents=True, exist_ok=True)

PAGES = {
    "home": "/",
    "list": "/b/free",
    "view": None,  # 첫 글로 이동
    "write": "/b/free/write",
    "best": "/best",
}
VIEWPORTS = {"pc": (1280, 900), "mobile": (375, 812)}

with sync_playwright() as p:
    browser = p.chromium.launch()
    for vp_name, (w, h) in VIEWPORTS.items():
        page = browser.new_page(viewport={"width": w, "height": h}, device_scale_factor=1)
        page.set_default_timeout(90_000)
        for name, path in PAGES.items():
            if path is None:
                page.goto(f"{BASE}/b/free")
                page.locator(".post-list .c-title a").first.click()
                page.wait_for_load_state()
            else:
                page.goto(BASE + path)
            # 가로 스크롤(넘침) 여부도 기록
            overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            file = OUT / f"{PREFIX}{name}-{vp_name}.png"
            page.screenshot(path=str(file), full_page=True)
            print(f"{file.name}  overflow={overflow}px")
        page.close()
    browser.close()
