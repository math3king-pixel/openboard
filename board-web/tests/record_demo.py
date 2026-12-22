"""페이지를 실제로 둘러보며 영상(webm)으로 녹화한다.

  uv run python tests/record_demo.py <주소> <출력.webm> [--pc|--mobile] [초]

첫 화면을 천천히 스크롤한 뒤, 같은 사이트의 메뉴 링크를 몇 개 눌러 이동하며 정해진 시간만큼 녹화한다.
"""

import shutil
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

url, out = sys.argv[1], Path(sys.argv[2])
mobile = "--mobile" in sys.argv
seconds = int(next((a for a in sys.argv[3:] if a.isdigit()), "30"))
size = {"width": 375, "height": 812} if mobile else {"width": 1280, "height": 720}


def tour(page, until: float) -> None:
    """스크롤 내렸다가 올라온다 (사람이 보는 속도)."""
    height = page.evaluate("document.documentElement.scrollHeight") - size["height"]
    y = 0
    while y < height and time.time() < until:
        y += 120
        page.mouse.wheel(0, 120)
        page.wait_for_timeout(180)
    page.wait_for_timeout(600)
    page.evaluate("window.scrollTo({top: 0, behavior: 'smooth'})")
    page.wait_for_timeout(800)


with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p:
    browser = p.chromium.launch()
    ctx = browser.new_context(viewport=size, record_video_dir=tmp, record_video_size=size,
                              is_mobile=mobile, has_touch=mobile, device_scale_factor=1)
    page = ctx.new_page()
    end = time.time() + seconds
    page.goto(url, wait_until="networkidle", timeout=90_000)
    page.wait_for_timeout(1200)
    host = urlparse(page.url).netloc
    links = page.eval_on_selector_all(
        "nav a[href], header a[href], main a[href]", "els => els.map(e => e.href)")
    seen, queue = {page.url}, []
    for href in links:
        if urlparse(href).netloc == host and href not in seen and not href.endswith((".txt", ".json")):
            seen.add(href)
            queue.append(href)
    tour(page, end)
    for href in queue:
        if time.time() > end - 3:
            break
        page.goto(href, wait_until="networkidle")
        page.wait_for_timeout(900)
        tour(page, min(end, time.time() + 8))
    # 한 화면짜리 페이지(게임·애니메이션)도 정한 시간만큼 녹화
    page.wait_for_timeout(max(0, end - time.time()) * 1000)
    video = page.video
    ctx.close()
    browser.close()
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(video.path(), out)

print(f"녹화 완료: {out} ({out.stat().st_size // 1024}KB, {size['width']}x{size['height']})")
