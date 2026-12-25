"""The page in a real browser, with a recorder in place of Python. Every address outside is refused."""

import re
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api", reason="pip install playwright")

from tests.conftest import REAL_ENV  # noqa: E402
from tests.page_stub import PageServer, job, launch  # noqa: E402

VIEWS = ["downloads", "schedule", "history", "tools", "find", "crawl", "source", "check", "settings"]
DIALOGS = ["mediaDialog", "playlistDialog", "batchDialog", "foldersDialog", "curlDialog", "helpDialog"]
LONG = "a-very-long-name-" * 9 + ".tar.gz"
JOBS = [
    job("done", "film.mp4", "completed", size=5 << 20, ended_at=time.time()),
    job("bad", "report.pdf", "failed", error="The site sent a web page in place of the file.", error_kind="web_page"),
    job("held", LONG, "paused", size=100, done=40),
    job("next", "waiting.zip", "queued"),
    job("run", "big.iso", "running", size=5 << 30, done=2 << 30, speed=9 << 20, eta=300),
    job("video", "clip.mp4", "running", size=100, done=10, speed=5, eta=9, can_pause=False),
]


def formats():
    whole = [("best", 99999, "best"), ("fmt1080", 1080, "1080p"), ("fmt360", 360, "360p")]
    return ([{"format_id": i, "height": h, "resolution": r, "has_video": True, "has_audio": True} for i, h, r in whole]
            + [{"format_id": i, "height": h, "resolution": "", "has_video": True, "has_audio": False}
               for i, h in (("best_muted", 50000), ("1080_muted", 1079))])


def files(*names):
    kinds = {"jpg": "image", "mp4": "video", "mp3": "audio", "pdf": "document", "zip": "archive", "exe": "software"}
    return [{"url": f"https://example.com/{n}", "filename": n, "extension": n[-3:].upper(), "size": 0, "thumbnail": "",
             "category": kinds.get(n[-3:], "other"), "source_page": "https://example.com/"} for n in names]


@pytest.fixture(scope="module")
def browser():
    with PageServer() as server, sync_api.sync_playwright() as playwright:
        try:
            chrome = launch(playwright, env=REAL_ENV)
        except Exception as e:
            if REAL_ENV.get("CI"):
                raise
            pytest.skip(f"no browser starts here: {str(e)[:200]}")
        chrome.base = server.base
        yield chrome
        chrome.close()


@pytest.fixture
def opened(browser):
    """open(width, height, theme) gives the page after its start. No error and no outside request may happen."""
    problems, contexts = [], []

    def open_page(width=1200, height=800, theme="dark"):
        context = browser.new_context(viewport={"width": width, "height": height}, color_scheme=theme, reduced_motion="reduce",
                                      permissions=["clipboard-read", "clipboard-write"])
        contexts.append(context)

        def guard(route):
            if route.request.url.startswith(browser.base):
                return route.continue_()
            if not route.request.url.startswith("https://example.com/"):  # pictures of found files
                problems.append(route.request.url)
            route.abort()
        context.route("**/*", guard)
        page = context.new_page()
        page.on("pageerror", lambda e: problems.append(str(e)))
        page.on("console", lambda m: m.type == "error" and "net::ERR_FAILED" not in m.text and problems.append(m.text))
        page.goto(f"{browser.base}/index.html")
        until(page, "document.documentElement.dataset.theme")
        return page
    yield open_page
    for context in contexts:
        context.close()
    assert problems == []


@pytest.fixture
def page(opened):
    return opened()


def until(page, js):
    """wait_for_function needs eval, and the page does not allow it."""
    end = time.time() + 10
    while not page.evaluate(js):
        assert time.time() < end, f"timed out waiting for {js}"
        time.sleep(0.03)


def calls(page, name):
    return page.evaluate("name => window.calls.filter(c => c[0] === name).map(c => c.slice(1))", name)


def show(page, view):
    page.evaluate("view => { location.hash = view; }", view)
    page.wait_for_selector(f"[data-view={view}]:not([hidden])")


def load(page):
    page.evaluate("jobs => load_jobs(jobs)", JOBS)


def fill(page):
    """Something in every view."""
    load(page)
    page.evaluate("""([files, now]) => {
        for (const tool in requests) requests[tool] = 1;
        scan_results("u", files, 1);
        crawl_results("u", [{ url: "https://example.com/a", path: "/a", title: "A page", resource_hints: 4 }], 1);
        inspection_results({ url: "https://example.com/a", status: 200, status_text: "OK", headers: { ETag: "x" }, redirects: [], content_length: 5 }, 1);
        analysis_results({ resources: [{ url: "https://example.com/a.mp4", type: "video" }], players: [], meta: { title: "T" },
            security: [{ type: "DRM", severity: "high", description: "A licence is needed", evidence: "x" }] }, 1);
        load_history([{ url: "https://example.com/a.zip", filename: "a.zip", file_size: 5, avg_speed: 5, completed_at: now }]);
        load_scheduled_downloads([{ id: "s", url: "https://example.com/a.zip", scheduled_time: "2020-01-01T10:00:00", status: "missed" }]);
        show_about({ version: "1", facts: [["yt-dlp", "1"]] });
        show_error("A message that stays");
    }""", [files("a.jpg", "b.mp4", "c.mp3", "d.pdf", "e.zip", "f.exe", "g.xyz"), time.time()])


def open_dialog(page, name):
    page.evaluate("""([name, formats]) => ({
        mediaDialog: () => show_format_picker("https://example.com/v", "A film", "", 90, formats),
        playlistDialog: () => show_playlist("List", [1, 2, 3].map((i) => ({ url: "https://example.com/" + i, title: "Part " + i, index: i, duration: 60 })), "u"),
        batchDialog: () => askForSeveral("https://example.com/1 https://example.com/2"),
        foldersDialog: () => askForFolders([{ url: "https://example.com/1" }]),
        curlDialog: () => openDialog("curlDialog"), helpDialog: () => openDialog("helpDialog"),
    })[name]()""", [name, formats()])
    page.wait_for_selector(f"#{name}[open]")


# ── Offline, sizes, contrast, names ──

def test_it_starts_without_anything_from_outside(page):
    assert page.locator("dialog[open]").count() == 0
    assert page.evaluate("document.activeElement.id") == "urlInput"
    fonts = page.evaluate("document.fonts.load('600 16px Figtree').then(f => f.map(x => x.status))")
    assert fonts == ["loaded"]
    assert page.evaluate("getComputedStyle(document.body).backgroundColor") == "rgb(0, 0, 0)"


# 1440 x 800 at 200 percent zoom is 720 x 400, 1280 x 1024 at 400 percent is 320 x 256
@pytest.mark.parametrize("size", [(1200, 800), (900, 640), (720, 400), (480, 800), (320, 256)])
def test_nothing_is_cut_off(opened, size):
    page = opened(*size)
    fill(page)
    cut = """() => {
        const wide = document.documentElement.scrollWidth - innerWidth;
        const out = [...document.querySelectorAll("button, input, select, textarea, a, h1, h2, p")].filter((el) => {
            if (!el.checkVisibility({ visibilityProperty: true, opacityProperty: true }) || el.closest(".fr-hidden-text, .fr-skip, .fr-tabs, .fr-table-wrap")) return false;
            const box = el.getBoundingClientRect();
            return box.width > 0 && (box.left < -1 || box.right > innerWidth + 1);
        });
        return [wide > 0 ? wide + " px too wide" : "", ...out.map((el) => el.outerHTML.slice(0, 90))].filter(Boolean);
    }"""
    for view in VIEWS:
        show(page, view)
        assert page.evaluate(cut) == [], view
        assert page.evaluate("matchMedia('(max-height: 28.75em)').matches || document.documentElement.scrollHeight <= innerHeight + 1"), view
    for name in DIALOGS:
        open_dialog(page, name)
        assert page.evaluate(cut) == [], name
        last = page.locator(f"#{name} .fr-dialog-foot button").last
        last.scroll_into_view_if_needed()
        box = last.bounding_box()
        assert 0 <= box["y"] and box["y"] + box["height"] <= size[1] + 1, name
        page.keyboard.press("Escape")
        until(page, "!document.querySelector('dialog[open]')")


CONTRAST = """() => {
    const canvas = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
    const rgba = (colour) => { canvas.clearRect(0, 0, 1, 1); canvas.fillStyle = colour; canvas.fillRect(0, 0, 1, 1); return [...canvas.getImageData(0, 0, 1, 1).data]; };
    const over = (top, under) => { const a = top[3] / 255; return [0, 1, 2].map((i) => top[i] * a + under[i] * (1 - a)); };
    const light = (c) => { const [r, g, b] = c.map((v) => { v /= 255; return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; }); return .2126 * r + .7152 * g + .0722 * b; };
    const ground = (el) => { const parts = []; for (; el; el = el.parentElement) parts.unshift(rgba(getComputedStyle(el).backgroundColor)); return parts.reduce((under, top) => over(top, under), [255, 255, 255]); };
    const bad = [];
    for (const el of document.querySelectorAll("body *")) {
        if (![...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim())) continue;
        if (!el.checkVisibility({ visibilityProperty: true, opacityProperty: true }) || el.closest("option, :disabled, .fr-hidden-text, .fr-skip")) continue;
        const style = getComputedStyle(el), under = ground(el), text = over(rgba(style.color), under);
        const [a, b] = [light(text), light(under)].sort((x, y) => y - x);
        const large = parseFloat(style.fontSize) >= 24 || (parseFloat(style.fontSize) >= 18.66 && style.fontWeight >= 700);
        if ((a + .05) / (b + .05) < (large ? 3 : 4.5)) bad.push(`${((a + .05) / (b + .05)).toFixed(2)} ${el.textContent.trim().slice(0, 40)}`);
        if (parseFloat(style.fontSize) < 12) bad.push(`${style.fontSize} ${el.textContent.trim().slice(0, 40)}`);
    }
    return bad;
}"""


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_all_text_can_be_read(opened, theme):
    page = opened(theme=theme)
    assert page.evaluate(CONTRAST) == []
    fill(page)
    page.evaluate("showPart('check', 'Error', 'No answer')")
    for view in VIEWS:
        show(page, view)
        assert page.evaluate(CONTRAST) == [], view
    for name in DIALOGS:
        open_dialog(page, name)
        assert page.evaluate(CONTRAST) == [], name
        page.keyboard.press("Escape")
        until(page, "!document.querySelector('dialog[open]')")


def test_every_control_has_a_name(page):
    fill(page)
    page.click("#headersToggle")
    tree = page.context.new_cdp_session(page)
    kinds = {"button", "textbox", "searchbox", "checkbox", "radio", "switch", "combobox", "link", "spinbutton",
             "progressbar", "dialog", "menu", "menuitem", "Date", "InputTime", "image"}

    def nameless():
        nodes = tree.send("Accessibility.getFullAXTree")["nodes"]
        found = []
        for node in nodes:
            role = node.get("role", {}).get("value")
            if node.get("ignored") or role not in kinds:
                continue
            name = node.get("name", {})
            used = [s["type"] for s in name.get("sources", []) if s.get("value") and not s.get("superseded")]
            if not name.get("value", "").strip() or used == ["placeholder"]:
                found.append((role, name.get("value")))
        return found
    for view in VIEWS:
        show(page, view)
        assert nameless() == [], view
    for name in DIALOGS:
        open_dialog(page, name)
        assert nameless() == [], name
        page.keyboard.press("Escape")
        until(page, "!document.querySelector('dialog[open]')")


@pytest.mark.parametrize("width", [320, 400, 760])
def test_the_history_fits_a_narrow_window(opened, width):
    page = opened(width, 800)
    show(page, "history")
    page.evaluate("""([name, now]) => load_history([{ url: "https://example.com/a", filename: name, file_size: 5e7, avg_speed: 3e6,
        completed_at: now - 9e5 }])""", [LONG, time.time()])
    box = page.evaluate("(() => { const b = document.getElementById('historyBox'); return [b.scrollWidth, b.clientWidth]; })()")
    assert box[0] <= box[1]
    text = page.inner_text("#historyRows")
    assert "47.7 MB" in text and "2.9 MB/s" in text


# ── Keyboard and dialogs ──

@pytest.mark.parametrize("name", DIALOGS)
def test_a_dialog_holds_the_focus_and_gives_it_back(page, name):
    page.focus("#openHelp")
    open_dialog(page, name)
    for _ in range(25):
        page.keyboard.press("Tab")
        assert page.evaluate("id => document.activeElement === document.body || document.getElementById(id).contains(document.activeElement)", name)
    page.keyboard.press("Escape")
    until(page, "!document.querySelector('dialog[open]')")
    assert page.evaluate("document.activeElement.id") == "openHelp"


def test_the_sidebar_moves_the_focus_to_the_page(page):
    page.focus("a.fr-nav-link[href='#history']")
    page.keyboard.press("Enter")
    until(page, "document.activeElement.matches('h1') && document.activeElement.textContent === 'History'")
    assert page.locator(".fr-nav-link[aria-current=page]").inner_text() == "History"
    assert page.title().startswith("History")
    assert calls(page, "get_history") and calls(page, "get_download_stats")


def test_the_menu_of_a_download_works_by_keyboard(page):
    load(page)
    page.focus("#dl-done button[aria-label=More]")
    page.keyboard.press("Enter")
    page.wait_for_selector("#jobMenu:popover-open")
    assert page.evaluate("document.activeElement.textContent") == "Open the file"
    page.keyboard.press("End")
    assert page.evaluate("document.activeElement.textContent") == "Remove from the list"
    page.keyboard.press("Escape")
    page.wait_for_selector("#jobMenu", state="hidden")
    assert page.evaluate("document.activeElement.getAttribute('aria-label')") == "More"
    page.keyboard.press("Enter")
    page.click("#jobMenu >> text=Convert to another format")
    page.click("#jobMenu >> text=Convert to MP3")
    assert calls(page, "convert_file") == [["done", "mp3"]]


def test_delete_cancels_a_download_but_not_while_typing(page):
    load(page)
    page.fill("#urlInput", "abc")
    page.keyboard.press("Home")
    page.keyboard.press("Delete")
    assert page.input_value("#urlInput") == "bc" and calls(page, "cancel_download") == []
    page.focus("#dl-run button[aria-label=Pause]")
    page.keyboard.press("Delete")
    assert calls(page, "cancel_download") == [["run"]]


def test_a_message_over_a_dialog_can_be_read_and_stays(page):
    open_dialog(page, "helpDialog")
    page.evaluate("show_error('The disk is full')")
    assert page.locator("#helpDialog .fr-notice").inner_text().startswith("The disk is full")
    until(page, "document.querySelector('#helpDialog #spokenProblem').textContent === 'The disk is full'")
    page.keyboard.press("Escape")
    page.wait_for_selector("main .fr-notice")
    page.click("[aria-label='Close this message']")
    assert page.locator(".fr-notice:visible").count() == 0


# ── Downloads ──

def test_cards_say_what_python_says(page):
    load(page)
    text = {id: page.locator(f"#dl-{id}").inner_text() for id in ("done", "bad", "held", "next", "run", "video")}
    assert "2 of 5 GB, 40%" in text["run"] and "9 MB/s" in text["run"] and "5 min 0 s" in text["run"]
    assert "Paused at 40 of 100 bytes" in text["held"]
    assert "waiting for its turn" in text["next"]
    assert "Problem: The site sent a web page" in text["bad"] and "Save the page anyway" in text["bad"]
    assert page.locator("#running .fr-job").count() == 3 and page.locator("#ended .fr-job").count() == 3
    assert page.locator("#dl-video button[aria-label=Pause]:visible").count() == 0
    assert page.locator("#totals").inner_text() == "2 running, 9 MB/s together"
    assert page.title().startswith("25%, 2 running, Downloads")
    assert page.locator(".fr-toast").count() == 0  # nothing here is news
    page.click("#dl-bad >> text=Save the page anyway")
    assert calls(page, "resume_download") == [["bad", True]]


def test_a_card_waits_for_python_before_it_says_paused(page):
    load(page)
    page.click("#dl-run [aria-label=Pause]")
    assert "Pausing" in page.inner_text("#dl-run") and page.locator("#dl-run [aria-label=Cancel]").is_disabled()
    page.evaluate("""update_progress({ download_id: "run", percent: 90, downloaded: 9, file_size: 10, speed: 5 })""")
    assert "Pausing" in page.inner_text("#dl-run")
    page.evaluate("download_paused('run')")
    assert page.locator("#ended #dl-run [aria-label=Continue]").count() == 1
    page.evaluate("download_running('run')")
    assert page.locator("#running #dl-run [aria-label=Pause]").is_enabled()


def test_focus_stays_with_a_card_that_moves(page):
    load(page)
    page.focus("#dl-run [aria-label=Pause]")
    page.evaluate("download_paused('run')")
    assert page.evaluate("document.activeElement.closest('article').id + document.activeElement.ariaLabel") == "dl-runContinue"
    page.evaluate("download_completed('video', 'clip.mp4', '', 5)")
    assert page.evaluate("document.activeElement.closest('article').id") == "dl-run"


def test_no_bar_without_a_known_size(page):
    page.evaluate("""() => { add_download_card("x", "x.bin", "https://example.com/x.bin", 0); download_running("x");
        update_progress({ download_id: "x", percent: 0, downloaded: 2048, file_size: 0, speed: 10, speed_formatted: "10 B/s" }); }""")
    assert "2 KB so far" in page.inner_text("#dl-x") and page.locator("#dl-x [role=progressbar]").count() == 0
    page.evaluate("""update_progress({ download_id: "x", percent: 99, speed: 0, speed_formatted: "Merging streams..." })""")
    assert "Merging streams" in page.inner_text("#dl-x")


def test_done_is_said_once_and_removing_asks_python(page):
    page.evaluate("""() => { add_download_card("x", "x.bin", "https://example.com/x.bin", 0); download_running("x");
        download_completed("x", "x (1).bin", "abc", 2048); }""")
    assert page.locator(".fr-toast").inner_text().startswith("x (1).bin is done")
    page.click("#dl-x [aria-label=More]")
    page.click("text=Remove from the list")
    page.wait_for_selector("#emptyState")
    assert calls(page, "remove_download") == [["x"]] and page.locator("#dl-x").count() == 0


def test_search_and_filter(page):
    load(page)
    page.click("[data-filter=error]")
    assert page.locator(".fr-job:visible").count() == 1
    page.click("[data-filter=all]")
    page.keyboard.press("Control+k")
    page.keyboard.type("waiting")
    assert page.locator(".fr-job:visible").all_inner_texts()[0].startswith("waiting.zip")
    page.keyboard.type("zzz")
    assert page.locator("#noMatch").is_visible()
    page.keyboard.press("Escape")
    assert page.locator(".fr-job:visible").count() == 6


def test_text_from_outside_is_only_text(page):
    evil = "<img src=x onerror=window.hacked=1>"
    page.evaluate("""([evil, jobs, files]) => {
        load_jobs(jobs.map((j) => ({ ...j, title: evil, filename: evil, error: evil })));
        show_format_picker("https://example.com/v", evil, "javascript:alert(1)", 1, []);
        show_error(evil);
        requests.find = 1; scan_results("u", files.map((f) => ({ ...f, filename: evil, url: "javascript:alert(1)" })), 1);
    }""", [evil, JOBS, files("a.jpg")])
    page.wait_for_timeout(100)
    assert page.evaluate("window.hacked") is None
    assert page.locator("a[href^=javascript], img[src^=javascript]").count() == 0


# ── Adding links ──

def test_only_the_form_sends_the_typed_headers_and_only_once(page):
    page.click("#headersToggle")
    page.fill("[aria-label='Name of header 1']", "X-Token")
    page.fill("[aria-label='Value of header 1']", "secret")
    page.evaluate("startFromText('https://example.com/other')")
    page.fill("#urlInput", "https://example.com/mine")
    page.keyboard.press("Enter")
    page.fill("#urlInput", "https://example.com/next")
    page.keyboard.press("Enter")
    assert calls(page, "trigger_download") == [["https://example.com/other", None], ["https://example.com/mine", {"X-Token": "secret"}],
                                               ["https://example.com/next", None]]


@pytest.mark.parametrize("in_field", [True, False])
def test_several_pasted_links_are_shown_first(page, in_field):
    page.evaluate("navigator.clipboard.writeText('# mine\\nhttps://example.com/1\\r\\nhttps://example.com/2')")
    page.focus("#urlInput" if in_field else "#openHelp")
    page.keyboard.press("ControlOrMeta+v")
    page.wait_for_selector("#batchDialog[open]")
    assert calls(page, "trigger_download") == []
    page.click("#batchList li:nth-child(2) label")
    assert page.inner_text("#batchStart") == "Download 1 link"
    page.click("#batchStart")
    assert calls(page, "trigger_download") == [["https://example.com/1"]]


def test_one_pasted_link_starts_only_outside_a_field(page):
    page.evaluate("navigator.clipboard.writeText('https://example.com/a b')")
    page.keyboard.press("ControlOrMeta+v")
    assert page.input_value("#urlInput") == "https://example.com/a b" and calls(page, "trigger_download") == []
    page.focus("#openHelp")
    page.keyboard.press("ControlOrMeta+v")
    until(page, "window.calls.some((c) => c[0] === 'trigger_download')")
    assert calls(page, "trigger_download") == [["https://example.com/a", None]]


def test_the_clipboard_is_watched_only_after_the_switch(page):
    page.evaluate("navigator.clipboard.writeText('https://example.com/old')")
    show(page, "tools")
    page.check("#watchClipboard")
    until(page, "clipboardTimer !== null")
    page.evaluate("navigator.clipboard.writeText('https://example.com/new')")
    until(page, "window.calls.some((c) => c[0] === 'trigger_download')")
    assert calls(page, "trigger_download") == [["https://example.com/new", None]]


def test_videos_ask_one_after_the_other(page):
    page.evaluate("""(formats) => { for (const n of [1, 2, 3]) show_format_picker("https://example.com/" + n, "Film " + n, "", 5, formats);
        show_social_action_picker("https://example.com/post"); }""", formats())
    page.select_option("#quality", "fmt1080")
    page.check("#noSound")
    page.click("#mediaStart")
    assert calls(page, "start_video_download") == [["https://example.com/1", "1080_muted"]]
    assert page.inner_text("#mediaTitle") == "Film 2"
    page.keyboard.press("Escape")
    until(page, "document.getElementById('mediaTitle').textContent === 'Film 3'")
    page.select_option("#quality", "fmt360")
    assert page.locator("#noSound").is_disabled()
    page.click("[data-kind=audio]")
    page.select_option("#audioType", "m4a")
    page.check("#mediaAll")
    page.click("#mediaStart")
    until(page, "!document.querySelector('dialog[open]')")
    assert calls(page, "extract_audio") == [["https://example.com/3", "m4a"], ["https://example.com/post", "m4a"]]


def test_a_playlist_that_was_closed_while_loading_stays_closed(page):
    page.evaluate("playlist_loading('Reading', 'u1')")
    page.click("#playlistDialog [data-close]")
    until(page, "!document.querySelector('dialog[open]')")
    page.evaluate("playlist_loading('Reading', 'u1'); show_playlist('List', [{ url: 'a', title: 'A', index: 1 }], 'u1')")
    assert page.locator("dialog[open]").count() == 0
    page.evaluate("show_playlist('List', [{ url: 'a', title: 'A', index: 1 }, { url: 'b', title: 'B', index: 2 }], 'u2')")
    page.click("#playlistList li:nth-child(1) label")
    page.select_option("#playlistQuality", "transcript")
    page.click("#playlistStart")
    assert calls(page, "download_playlist_transcripts") == [[[{"url": "b", "title": "B", "thumbnail": None}], "en", "srt"]]


# ── Tools ──

def test_files_of_a_page_by_kind(page):
    show(page, "find")
    page.fill("#findUrl", "https://example.com/")
    page.keyboard.press("Enter")
    (url, request), = calls(page, "scan_website")
    page.evaluate("([f, r]) => scan_results('u', f, r)", [files("a.jpg", "b.mp4", "c.mp3", "d.pdf", "e.zip", "f.exe", "g.xyz"), request])
    tabs = page.locator("#findKinds button").all_inner_texts()
    assert [re.sub(r"\s", "", t) for t in tabs] == ["All7", "Pictures1", "Videos1", "Sound1", "Documents1", "Archives1", "Programs1", "Others1"]
    page.click("[data-category=archive]")
    assert page.locator("#findList li:visible").count() == 1
    page.click("#findList >> text=Pick all 1")
    page.click("#findList >> text=Download 1 file")
    page.click("text=All in the download folder")
    page.click("#foldersStart")
    (picked, rule, sort), = calls(page, "download_selected_resources")
    assert [p["filename"] for p in picked] == ["e.zip"] and (rule, sort) == ("", False)


@pytest.mark.parametrize("tool, call, error, results", [
    ("find", "scan_website", "scan_error", "scan_results"), ("crawl", "crawl_website", "crawl_error", "crawl_results")])
def test_late_answers_and_errors_of_a_search(page, tool, call, error, results):
    show(page, tool)
    numbers = []
    for address in ("https://example.com/slow", "https://example.com/fast"):
        page.fill(f"#{tool}Url", address)
        page.keyboard.press("Enter")
        numbers.append(calls(page, call)[-1][-1])
    assert numbers[0] != numbers[1] and min(numbers) > 1e12  # from the clock, so two windows differ
    page.evaluate(f"n => {results}('u', [], n)", numbers[0])
    assert page.locator(f"#{tool}Busy").is_visible()
    page.evaluate(f"n => {error}('HTTP 503', n)", numbers[1])
    assert "HTTP 503" in page.inner_text(f"#{tool}Error") and page.locator(f"#{tool}Empty").is_hidden()


def test_a_failed_analysis_keeps_the_pasted_text(page):
    show(page, "source")
    page.click("#sourceForm button")
    assert calls(page, "analyze_html") == [] and page.locator("#sourceError").is_visible()
    page.fill("#sourceHtml", "<p>x</p>")
    page.click("#sourceForm button")
    page.evaluate("r => analysis_results({ error: 'broken', resources: [] }, r)", calls(page, "analyze_html")[0][2])
    assert "broken" in page.inner_text("#sourceError") and page.input_value("#sourceHtml") == "<p>x</p>"


def test_old_facts_do_not_stay_after_a_failed_check(page):
    fill(page)
    show(page, "check")
    page.fill("#checkUrl", "https://example.com/b")
    page.keyboard.press("Enter")
    page.evaluate("r => inspection_results({ error: 'The server did not answer in time' }, r)", calls(page, "inspect_url")[0][1])
    assert page.locator("#checkResults").is_hidden() and "in time" in page.inner_text("#checkError")


def test_a_schedule_in_the_past_is_refused(page):
    show(page, "schedule")
    page.fill("#schedUrl", "https://example.com/a")
    page.fill("#schedDate", "2020-01-01")
    page.keyboard.press("Enter")
    assert "has passed" in page.inner_text("#scheduleError") and calls(page, "schedule_download") == []


def test_space_picks_a_row_and_keeps_the_focus(page):
    open_dialog(page, "batchDialog")
    page.focus("#batchList li:nth-child(1) input")
    page.keyboard.press("Space")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Space")
    assert page.inner_text("#batchList .fr-note") == "0 of 2 picked" and page.locator("#batchStart").is_disabled()


# ── Settings ──

def test_a_setting_is_saved_at_once_and_a_wrong_one_says_why(page):
    show(page, "settings")
    page.uncheck("#set-auto_categorize", force=True) if page.is_checked("#set-auto_categorize") else page.check("#set-auto_categorize")
    page.evaluate("window.answers.save_settings = ['max_concurrent_downloads']")
    page.fill("#set-max_concurrent_downloads", "99")
    page.keyboard.press("Tab")
    assert calls(page, "save_settings") == [[{"auto_categorize": True}], [{"max_concurrent_downloads": 99}]]
    assert page.inner_text("#help-max_concurrent_downloads") == "Enter a number from 1 to 20."
    assert page.get_attribute("#set-max_concurrent_downloads", "aria-invalid") == "true"
    page.evaluate("window.answers.save_settings = []")
    page.fill("#set-bandwidth_limit", "500")
    page.keyboard.press("Tab")
    assert calls(page, "save_settings")[-1] == [{"bandwidth_limit": 512000}]


def test_the_look_comes_from_python_and_goes_back(page):
    show(page, "settings")
    page.click("[data-theme-pick=light]")
    assert calls(page, "save_ui_pref") == [["ui_theme", "light"]]
    assert page.evaluate("getComputedStyle(document.body).backgroundColor") == "rgb(255, 255, 255)"
    page.evaluate("window.answers.get_ui_prefs = { ui_theme: 'dark', ui_sound: 'bell' }")
    page.evaluate("loadPrefs()")
    assert page.input_value("#soundPick") == "bell"
    assert page.evaluate("getComputedStyle(document.body).backgroundColor") == "rgb(0, 0, 0)"
