"""Make the pictures of the README: the real page, with made-up files and drawn thumbnails.

    pip install -e ".[dev]"
    python scripts/readme_pictures.py                 # all of them, into docs/images
    python scripts/readme_pictures.py video schedule  # only these

Every site is an example domain and is answered here, so nothing is loaded from the internet.
"""

import io
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from PIL import Image, ImageChops, ImageDraw  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from tests.page_stub import PageServer, job, launch  # noqa: E402

OUT = ROOT / "docs" / "images"
SCALE = 2
KB, MB, GB = 1 << 10, 1 << 20, 1 << 30
DAY = 86400
NOW = 1797172860  # a fixed time, so that the pictures do not change: 13 December 2026, 15:41 in Berlin


# ── Made-up data, in the shape in which main.py sends it ──

RUNNING = [
    job("r3", "map-tiles-northern-coast.zip", "running", "https://data.example.net/", int(11.2 * GB), 690 * MB, int(4.5 * MB), 2340),
    job("r2", "Coastal flight, 4K [a1b2c3].mp4", "running", "https://video.example.com/", int(1.9 * GB), 812 * MB, int(13.2 * MB), 84,
        can_pause=False),
    job("r1", "fieldnotes-linux-24.10.iso", "running", "https://mirror.example.org/", int(5.7 * GB), int(3.4 * GB), int(24.1 * MB), 96),
]
ENDED = [
    job("e3", "podcast-118.mp3", "completed", size=74 * MB, ended_at=NOW - 5400),
    job("e2", "typeface-specimen.pdf", "completed", size=int(18.4 * MB), ended_at=NOW - 1500),
    job("e1", "lecture-07-optics.mkv", "paused", size=int(1.1 * GB), done=640 * MB),
]
TRUST = [
    job("t3", "harbour-timelapse.mp4", "completed", size=412 * MB, ended_at=NOW - 720),
    job("t2", "survey-2026-raw.tar.gz", "paused", "https://data.example.net/", int(8.6 * GB), int(5.2 * GB)),
    job("t1", "press-kit.zip", "failed", error_kind="web_page",
        error="The site sent a web page, not a file. The link may have expired or need a login."),
]
NARROW = [ENDED[1], ENDED[2], RUNNING[1], RUNNING[2]]

QUALITIES = [("best", 99999), ("4K", 2160), ("1440p", 1440), ("1080p", 1080), ("720p", 720), ("480p", 480), ("360p", 360)]
FORMATS = ([{"format_id": name, "height": height, "resolution": name, "has_video": True, "has_audio": True} for name, height in QUALITIES]
           + [{"format_id": f"{name}_muted", "height": 50000 if name == "best" else height - 1, "resolution": name,
               "has_video": True, "has_audio": False} for name, height in QUALITIES[:-1]])

PLAYLIST = [{"url": f"https://video.example.com/watch/{n}", "title": title, "duration": seconds, "index": n,
             "thumbnail": f"https://img.example.com/{scene}.svg"} for n, (title, seconds, scene) in enumerate([
                 ("Reading the tide", 754, "tide-1"), ("Knots that hold", 512, "dusk-2"), ("Charts and depth", 1086, "noon-3"),
                 ("Sailing at night", 943, "night-4"), ("Weather from the west", 688, "storm-5"), ("Coming into harbour", 821, "dawn-6")], 1)]

PAGE = "https://lighthouses.example.org/north-coast"
FOUND = [{"url": f"{PAGE}/{name}", "filename": name, "extension": name.rsplit(".", 1)[1].upper(), "size": int(size), "category": kind,
          "thumbnail": f"https://img.example.com/{scene}.svg" if scene else "", "source_page": PAGE} for name, size, kind, scene in [
              ("all-photos.zip", 186 * MB, "archive", ""), ("cape-at-dawn.jpg", 4.2 * MB, "image", "dawn-11-light"),
              ("evening-beam.jpg", 3.8 * MB, "image", "night-12-light"), ("flight-over-the-bay.mp4", 342 * MB, "video", ""),
              ("foghorn.mp3", 2.6 * MB, "audio", ""), ("harbour-in-winter.jpg", 5.1 * MB, "image", "noon-13-light"),
              ("keepers-log-1911.pdf", 12.4 * MB, "document", ""), ("low-tide.jpg", 3.3 * MB, "image", "tide-14-light"),
              ("storm-front.jpg", 4.7 * MB, "image", "storm-15-light"), ("tide-tables-2027.pdf", 820 * KB, "document", ""),
              ("west-rocks.jpg", 4.4 * MB, "image", "dusk-16-light")]]
PICKED = ["cape-at-dawn.jpg", "evening-beam.jpg", "harbour-in-winter.jpg", "low-tide.jpg"]

SCHEDULE = [{"id": n, "url": url, "status": "waiting", "scheduled_time": when} for n, (url, when) in enumerate([
    ("https://mirror.example.org/fieldnotes-linux-arm64.iso", "2026-12-13T22:30:00Z"),
    ("https://data.example.net/map-tiles-south.zip", "2026-12-14T01:00:00Z"),
    ("https://video.example.com/watch/winter-regatta", "2026-12-14T05:15:00Z")])]

HISTORY = [{"filename": name, "url": f"https://{site}/{name}", "file_size": int(size), "avg_speed": int(speed * MB), "completed_at": NOW - ago}
           for name, site, size, speed, ago in [
               ("harbour-timelapse.mp4", "files.example.org", 412 * MB, 21.7, 720),
               ("typeface-specimen.pdf", "files.example.org", 18.4 * MB, 9.8, 1500),
               ("podcast-118.mp3", "files.example.org", 74 * MB, 12.4, 5400),
               ("fieldnotes-24.04.iso", "mirror.example.org", 5.6 * GB, 38.2, DAY),
               ("map-tiles-islands.zip", "data.example.net", 2.3 * GB, 17.5, 3 * DAY),
               ("orchestra-rehearsal.flac", "files.example.org", 236 * MB, 14.1, 6 * DAY)]]
STATS = {"total_downloads": 148, "total_bytes": int(212 * GB), "avg_speed": int(19.4 * MB), "peak_speed": int(61.3 * MB),
         "top_domains": [{"domain": "mirror.example.org"}, {"domain": "files.example.org"}]}


# ── Thumbnails: a drawn coast, so that nobody's photo is needed ──

SKIES = {"dawn": ("#33426b", "#f0b69a", "#fbe3c0"), "noon": ("#4f8fc4", "#b9dcee", "#f7fbff"), "dusk": ("#2b2350", "#c4627a", "#f6b487"),
         "night": ("#070d22", "#20386b", "#e6ecff"), "storm": ("#2c3844", "#8597a4", "#d5dde2"), "tide": ("#1d5a6e", "#8fcfc9", "#fdf3d7")}


def scene(name):
    """The SVG of names like dawn-6 or night-12-light."""
    sky, seed, *light = name.split("-")
    top, low, sun = SKIES[sky]
    dice = random.Random(int(seed) * 7919)
    ridges = []
    for layer in range(3):
        base, y, points = 118 + layer * 17, 0, []
        for x in range(0, 321, 20):
            y = y * 0.6 + dice.uniform(-15, 15) * (1 - layer * 0.2)
            points.append(f"{x},{base + y:.0f}")
        ridges.append(f'<polygon points="0,180 {" ".join(points)} 320,180" fill="{top}" opacity="{0.35 + layer * 0.28:.2f}"/>')
    left = dice.randint(-116, -30)  # small pictures show only the middle
    tower = (f'<g transform="translate({left})">'
             '<path d="M226 138l5-70h14l5 70z" fill="#f4f1ea"/><path d="M229.600 100h16.800l1.200 14h-19.200z" fill="#c8483f"/>'
             '<path d="M229 68v-13h18v13z" fill="#1b2230"/><path d="M234 57h8v9h-8z" fill="#ffe9a8"/><path d="M227 55l11-10 11 10z" fill="#c8483f"/></g>'
             if light else "")
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 180" preserveAspectRatio="xMidYMid slice"><defs>'
            f'<linearGradient id="s" x2="0" y2="1"><stop stop-color="{top}"/><stop offset=".8" stop-color="{low}"/></linearGradient></defs>'
            f'<rect width="320" height="180" fill="url(#s)"/><circle cx="{238 + left + dice.choice((-62, 58)) if light else dice.randint(60, 170)}" cy="{dice.randint(44, 84)}" r="13" fill="{sun}"/>'
            f'{ridges[0]}{ridges[1]}{tower}{ridges[2]}</svg>')


# ── What to do in the window. A function may return the part that is wanted, or the whole window is taken ──

def show(page, view):
    page.evaluate("view => { location.hash = view; }", view)
    page.wait_for_selector(f"[data-view={view}]:not([hidden])")


def downloads(page):
    page.evaluate("jobs => load_jobs(jobs)", ENDED + RUNNING)


def trust(page):
    page.evaluate("jobs => load_jobs(jobs)", TRUST)
    return page.locator("#ended")


def video(page):
    downloads(page)
    page.evaluate("args => show_format_picker(...args)",
                  ["https://video.example.com/watch/coastal-flight", "Coastal flight, 4K", "https://img.example.com/dawn-21-light.svg", 1112, FORMATS])
    page.select_option("#quality", "1080p")
    page.check("#withSubs")


def playlist(page):
    downloads(page)
    page.evaluate("args => show_playlist(...args)", ["Seamanship for beginners", PLAYLIST, "https://video.example.com/list/seamanship"])
    page.click("#playlistList li:has-text('Knots that hold') label")


def find(page):
    show(page, "find")
    page.fill("#findUrl", PAGE)
    page.click("#findForm button")
    page.evaluate("args => scan_results(args[0], args[1], requests.find)", [PAGE, FOUND])
    for name in PICKED:
        page.click(f"#findList li:has-text('{name}') label")
    page.evaluate("document.querySelector('#findList ul').scrollTop = 0")


def schedule(page):
    show(page, "schedule")
    page.evaluate("items => load_scheduled_downloads(items)", SCHEDULE)
    page.fill("#schedUrl", "https://files.example.org/lecture-08-lenses.mkv")
    page.fill("#schedTime", "23:00")


def history(page):
    show(page, "history")
    page.evaluate("([rows, stats]) => { load_history(rows); show_download_stats(stats); }", [HISTORY, STATS])


def narrow(page):
    page.evaluate("jobs => load_jobs(jobs)", NARROW)


# Name of the picture, width and height of the window, and what to do in it
PICTURES = {
    "downloads": (990, 768, downloads),
    "whole-files": (1040, 700, trust),
    "video": (480, 640, video),
    "playlist": (480, 640, playlist),
    "find-files": (880, 760, find),
    "schedule": (760, 592, schedule),
    "narrow-history": (390, 656, history),
    "narrow-downloads": (390, 656, narrow),
}


def save(shot, path, theme, exact):
    """Round the corners and draw the hairline of a window, so that white does not run into a white web page.
    Then keep 256 colours, which makes the file a third of the size and cannot be seen, except in drawn thumbnails."""
    image = Image.open(io.BytesIO(shot)).convert("RGB")
    (width, height), corner, line, fine = image.size, 14 * SCALE, SCALE, 4

    def rounded(inset):
        mask = Image.new("L", (width * fine, height * fine))
        box = [inset * fine, inset * fine, (width - inset) * fine - 1, (height - inset) * fine - 1]
        ImageDraw.Draw(mask).rounded_rectangle(box, (corner - inset) * fine, fill=255)
        return mask.resize(image.size, Image.Resampling.BOX)

    edge = (43, 50, 56) if theme == "dark" else (211, 217, 222)
    image.paste(edge, mask=ImageChops.invert(rounded(line)))
    if exact:
        image.putalpha(rounded(0))
        image.save(path, optimize=True)
        return
    # The last 16 places of the palette are the colour of the hairline, from clear to solid
    colours, steps = 240, 16
    few = image.quantize(colours, kmeans=6, dither=Image.Dither.NONE)
    palette = (few.getpalette() + [0] * 768)[:colours * 3]
    outline = rounded(0).point(lambda value: colours + round(value / 255 * (steps - 1)))
    few.paste(outline, mask=rounded(0).point(lambda value: 255 if value < 255 else 0))
    few.putpalette(palette + list(edge) * steps)
    few.save(path, optimize=True, transparency=bytes([255] * colours + [round(step * 255 / (steps - 1)) for step in range(steps)]))


def main(names):
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright, PageServer() as server:
        browser = launch(playwright, args=["--lang=en-GB"])
        for name in names or PICTURES:
            width, height, prepare = PICTURES[name]
            for theme in ("dark", "light"):
                context = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=SCALE, color_scheme=theme,
                                              reduced_motion="reduce", locale="en-GB", timezone_id="Europe/Berlin")
                context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(server.base) else route.abort())
                context.route("https://img.example.com/*", lambda route: route.fulfill(
                    content_type="image/svg+xml", body=scene(route.request.url.rsplit("/", 1)[1].removesuffix(".svg"))))
                page = context.new_page()
                page.clock.set_fixed_time(NOW)
                page.goto(f"{server.base}/index.html")
                part = prepare(page)
                page.evaluate("document.querySelectorAll('.fr-toast [aria-label=Close]').forEach((b) => b.click()); document.activeElement.blur()")
                page.mouse.move(0, 0)
                page.wait_for_timeout(500)
                clip = None
                if part:  # and the 14 pixels around it, where nothing else stands
                    box = part.bounding_box()
                    clip = {"x": box["x"] - 14, "y": box["y"] - 14, "width": box["width"] + 28, "height": box["height"] + 28}
                save(page.screenshot(clip=clip), OUT / f"{name}-{theme}.png", theme, exact=name in ("video", "playlist", "find-files"))
                context.close()
        browser.close()


if __name__ == "__main__":
    main(sys.argv[1:])
