"""Make the pictures of the README from the real page with made-up files.

    pip install -e ".[dev]"
    python scripts/readme_pictures.py
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from playwright.sync_api import sync_playwright  # noqa: E402

from tests.page_stub import PageServer, job, launch  # noqa: E402

MB, GB = 1 << 20, 1 << 30
NOON = 1797159600  # any fixed time, so that the pictures do not change
JOBS = [
    job("5", "podcast-episode-118.mp3", "completed", size=74 * MB, ended_at=NOON),
    job("4", "typeface-specimen.pdf", "completed", size=int(18.4 * MB), ended_at=NOON + 1500),
    job("3", "lecture-07-optics.mkv", "paused", size=int(1.1 * GB), done=640 * MB),
    job("2", "open-street-tiles-europe.zip", "running", "https://data.example.net/", int(11.2 * GB), 690 * MB, int(4.5 * MB), 2340),
    job("1", "Coastal flight, 4K [a1b2c3].mp4", "running", "https://video.example.com/", int(1.9 * GB), 812 * MB, int(13.2 * MB), 84,
        can_pause=False),
    job("0", "fieldnotes-linux-24.10-amd64.iso", "running", "https://mirror.example.org/", int(5.7 * GB), int(3.4 * GB), int(24.1 * MB), 96),
]

(ROOT / "docs").mkdir(exist_ok=True)
with sync_playwright() as playwright, PageServer() as server:
    browser = launch(playwright)
    for theme in ("dark", "light"):
        page = browser.new_page(viewport={"width": 1280, "height": 800}, color_scheme=theme, reduced_motion="reduce")
        page.goto(f"{server.base}/index.html")
        page.evaluate("jobs => load_jobs(jobs)", JOBS)
        page.evaluate("document.activeElement.blur()")
        page.wait_for_timeout(500)
        page.screenshot(path=ROOT / "docs" / f"downloads-{theme}.png")
    browser.close()
