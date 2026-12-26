"""サーバーが返す Web ページを撮る。

使い方: python3 web_shots.py <サーバーのURL> <出力先>
"""
import sys

from playwright.sync_api import sync_playwright

base, out = sys.argv[1:3]
PAGES = (
    ('w01_top', '/', 900, 700),
    ('w02_score_ui', '/score-ui', 1280, 1000),
    ('w03_admin_login', '/training-data', 1000, 640),
)
with sync_playwright() as playwright:
    browser = playwright.chromium.launch()
    for name, path, width, height in PAGES:
        page = browser.new_page(
            viewport={'width': width, 'height': height},
            device_scale_factor=2,
            locale='ja-JP',
        )
        response = page.goto(base + path)
        if not response.ok:
            sys.exit(f'{path}: {response.status}')
        page.wait_for_timeout(2500)
        page.screenshot(path=f'{out}/{name}.png')
    browser.close()
