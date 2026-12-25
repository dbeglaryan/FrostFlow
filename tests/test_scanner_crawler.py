"""Scanner, crawler and analyzer against a local server on 127.0.0.1."""

import asyncio
import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from core.scraper import ScanError, SiteCrawler, WebsiteScanner


@pytest.fixture
def site():
    """site.pages[path] = body | (status, headers, body). A callable gets the handler."""
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            server.hits.append(self.path)
            page = server.pages.get(self.path, (404, {}, b""))
            if not isinstance(page, tuple):
                page = (200, {"Content-Type": "text/html"}, page)
            status, headers, body = page
            body = body.encode() if isinstance(body, str) else body
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command == "GET":
                self.wfile.write(body)

        do_HEAD = do_GET

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.pages, server.hits = {}, []
    server.port = server.server_address[1]
    server.url = f"http://127.0.0.1:{server.port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def crawl(url, **kw):
    return asyncio.run(SiteCrawler(url, delay=0, **kw).crawl())


def scan(url):
    return asyncio.run(WebsiteScanner(url).scan())


def redirect(to):
    return (302, {"Location": to}, b"")


BAD_LINKS = "".join(f'<a href="{u}">x</a>' for u in (
    "http://[your-server]/setup", "http://[IP]:8080/", "http://[oops/x", "//[bad/y"))


# ── robots.txt ──

def test_ban_on_another_bot_does_not_empty_the_crawl(site):
    site.pages.update({
        "/robots.txt": "User-agent: *\nDisallow: /admin\n\nUser-agent: GPTBot\nDisallow: /\n",
        "/": '<a href="/a">a</a><a href="/admin">b</a>', "/a": "a", "/admin": "no"})
    assert [p["path"] for p in crawl(site.url + "/")] == ["/", "/a"]
    assert "/admin" not in site.hits


def test_blocked_start_page_says_so(site):
    site.pages.update({"/robots.txt": "User-agent: *\nDisallow: /\n", "/": "x"})
    with pytest.raises(Exception, match="robots.txt"):
        crawl(site.url + "/")


def test_redirect_into_a_blocked_path_is_dropped(site):
    site.pages.update({
        "/robots.txt": "User-agent: *\nDisallow: /private\n",
        "/": '<a href="/go">a</a>', "/go": redirect("/private"), "/private": "secret"})
    assert [p["path"] for p in crawl(site.url + "/")] == ["/"]


def test_crawl_delay_covers_pages_that_are_dropped(site, monkeypatch):
    naps = []

    async def nap(seconds):
        naps.append(seconds)
    monkeypatch.setattr(asyncio, "sleep", nap)
    site.pages.update({
        "/robots.txt": "User-agent: *\nCrawl-delay: 1.5\n",
        "/": '<a href="/m1">a</a><a href="/m2">b</a><a href="/gone">c</a>',
        "/m1": redirect("/"), "/m2": redirect("/")})
    assert len(crawl(site.url + "/")) == 1
    assert naps.count(1.5) == 3


# ── redirects ──

def test_site_that_redirects_to_another_host(site):
    home = f"http://localhost:{site.port}"
    site.pages.update({
        "/": redirect(home + "/home"),
        "/home": f'<a href="{home}/abs">1</a><a href="rel.html">2</a>',
        "/abs": "1", "/rel.html": "2"})
    assert sorted(p["path"] for p in crawl(site.url + "/")) == ["/abs", "/home", "/rel.html"]


def test_links_that_end_on_one_page_list_it_once(site):
    site.pages["/"] = "".join(f'<a href="/m{i}">x</a>' for i in range(5)) + '<a href="/login">x</a>'
    site.pages["/login"] = "login"
    for i in range(5):
        site.pages[f"/m{i}"] = redirect("/login")
    assert [p["path"] for p in crawl(site.url + "/")] == ["/", "/login"]


def test_link_that_leaves_the_site_is_dropped(site):
    site.pages.update({"/": '<a href="/out">x</a>',
                       "/out": redirect(f"http://localhost:{site.port}/else"), "/else": "x"})
    assert [p["path"] for p in crawl(site.url + "/")] == ["/"]


def test_www_and_bare_host_are_one_site():
    c = SiteCrawler("https://www.example.com/")
    assert c._is_same_domain("https://example.com/a")
    assert not c._is_same_domain("https://example.org/a")
    assert c._normalize_url("https://example.com/a/") == c._normalize_url("https://www.example.com/a")


# ── odd pages ──

def test_malformed_links_do_not_stop_the_crawl(site):
    site.pages.update({"/": BAD_LINKS + '<a href="/a">a</a>', "/a": "a"})
    assert [p["path"] for p in crawl(site.url + "/")] == ["/", "/a"]


def test_malformed_links_do_not_stop_the_scan(site):
    site.pages["/"] = BAD_LINKS + '<img src="http://[host]/a.png"><a href="/ok.zip">z</a>'
    assert [r["filename"] for r in scan(site.url + "/")] == ["ok.zip"]


@pytest.mark.parametrize("item", [
    {"@type": ["Article", "VideoObject"]}, {"@type": "http://schema.org/VideoObject"},
    {"@type": "VideoObject", "name": {"@value": "t"}}, {"@type": "VideoObject", "name": 5},
])
def test_unusual_json_ld_still_gives_the_video(site, item):
    item["contentUrl"] = "/v.mp4"
    site.pages["/"] = f'<script type="application/ld+json">{json.dumps(item)}</script>'
    assert [(r["filename"], r["category"]) for r in scan(site.url + "/")] == [("v.mp4", "video")]


@pytest.mark.parametrize("ld_type", [None, [None], {"a": 1}, 7])
def test_json_ld_type_that_is_not_text(site, ld_type):
    from core.html_analyzer import HTMLAnalyzer
    html = ('<script type="application/ld+json">' + json.dumps({"@type": ld_type, "url": "http://x.test/a.mp4"})
            + '</script><a href="/ok.zip">z</a>')
    site.pages["/"] = html
    assert "ok.zip" in [r["filename"] for r in scan(site.url + "/")]
    assert HTMLAnalyzer().analyze(html, "http://x.test/")["resources"]


def test_analyzer_accepts_a_list_type():
    from core.html_analyzer import HTMLAnalyzer
    html = ('<script type="application/ld+json">'
            '{"@type": ["Article", "NewsArticle"], "image": {"@type": ["ImageObject"], "url": "http://x.test/i"}}</script>')
    found = HTMLAnalyzer().analyze(html, "http://x.test/")["resources"]
    assert [(r["url"], r["type"]) for r in found] == [("http://x.test/i", "image")]


# ── character sets ──

@pytest.mark.parametrize("codec,label,title", [
    ("latin-1", "iso-8859-1", "Caf\u00e9"),
    ("cp1251", "windows-1251", "\u041f\u0440\u0438\u0432\u0435\u0442"),
    ("cp932", "Shift_JIS", "\u65e5\u672c\u2460"),   # the last sign is only in the cp932 superset
    ("gbk", "gb2312", "\u4e2d\u6587\u9555"),        # the last sign is only in the gbk superset
    ("utf-8", "utf-8", "\u65e5\u672c"),
])
@pytest.mark.parametrize("where", ["meta", "header"])
def test_declared_charset(site, codec, label, title, where):
    meta = f'<meta charset="{label}">' if where == "meta" else ""
    kind = "text/html" + (f"; charset={label}" if where == "header" else "")
    body = f'{meta}<title>{title}</title><a href="/a.zip">x</a>'.encode(codec)
    site.pages["/"] = (200, {"Content-Type": kind}, body)
    assert [r["filename"] for r in scan(site.url + "/")] == ["a.zip"]
    assert crawl(site.url + "/")[0]["title"] == title


@pytest.mark.parametrize("kind", ["text/html", "text/html; charset=utf-8", "text/html; charset=utf8mb4"])
def test_one_stray_byte_keeps_the_rest(site, kind):
    body = "<title>\u00e9 ".encode() + b"\xe9</title>" + b'<a href="/a.zip">x</a><p>\xff</p><a href="/b.zip">y</a>'
    site.pages["/"] = (200, {"Content-Type": kind}, body)
    assert len(scan(site.url + "/")) == 2
    assert crawl(site.url + "/")[0]["title"] == "\u00e9 \ufffd"


def test_window_scan_of_several_pages_keeps_the_good_ones(gui, site):
    site.pages.update({"/a": '<a href="/a.zip">x</a>', "/c": '<a href="/c.zip">x</a>'})
    gui.main._run_multi_scan([site.url + p for p in ("/a", "/missing", "/c")])
    (_, found, _), = gui.eel.named("scan_results")
    assert sorted(r["filename"] for r in found) == ["a.zip", "c.zip"]
    (message,), = gui.eel.named("show_error")
    assert message.startswith("1 of 3 pages could not be read") and "/missing: The site answered HTTP 404" in message


# ── a page that cannot be read is an error, not an empty result ──

@pytest.mark.parametrize("read", [scan, crawl])
def test_unreadable_start_page_is_an_error(site, read):
    with pytest.raises(ScanError, match="HTTP 404"):
        read(site.url + "/missing")
    with pytest.raises(ScanError, match="could not be reached"):
        read("http://127.0.0.1:1/")
    for odd in ("http://[bad/", "example.com", "file:///c:/x", "http://h:port/"):
        with pytest.raises(ScanError, match="not a web address"):
            read(odd)


def test_crawl_of_a_file_says_it_is_not_a_page(site):
    site.pages["/a.zip"] = (200, {"Content-Type": "application/zip"}, b"PK")
    with pytest.raises(ScanError, match="not a web page"):
        crawl(site.url + "/a.zip")


@pytest.mark.parametrize("pad", ["", " "])
def test_meta_utf16_is_read_as_utf8(site, pad):
    site.pages["/"] = '<meta charset="utf-16"><title>T</title><a href="/a.zip">x</a>' + pad
    assert [r["filename"] for r in scan(site.url + "/")] == ["a.zip"]
    assert crawl(site.url + "/")[0]["title"] == "T"


# ── a login in the start link ──

def test_login_reaches_every_page_but_no_other_host(site):
    seen = []
    handler = site.RequestHandlerClass
    plain = handler.do_GET

    def do_GET(self):
        seen.append((self.headers["Host"].split(":")[0], self.headers.get("Authorization")))
        return plain(self)
    handler.do_GET = do_GET
    site.pages.update({"/": '<a href="/x">x</a><a href="/out">y</a>', "/x": "x",
                       "/out": redirect(f"http://localhost:{site.port}/else"), "/else": "e"})
    want = "Basic " + base64.b64encode(b"u:p").decode()
    assert [p["path"] for p in crawl(f"http://u:p@127.0.0.1:{site.port}/")] == ["/", "/x"]
    assert all((a == want) == (h == "127.0.0.1") for h, a in seen)
    # the whole site moves to another host: no login goes there
    seen.clear()
    site.pages["/"] = redirect(f"http://localhost:{site.port}/home")
    site.pages["/home"] = '<a href="/x">x</a>'
    assert [p["path"] for p in crawl(f"http://u:p@127.0.0.1:{site.port}/")] == ["/home", "/x"]
    assert not any(a for h, a in seen if h == "localhost")


def test_login_scope():
    c = SiteCrawler("http://u:p@h.test/")
    assert c._login_for("http://h.test/a") and c._login_for("https://h.test/a")
    for other in ("http://www.h.test/", "http://h.test:81/", "https://h.test:444/", "http://x.test/"):
        assert not c._login_for(other)
    assert not SiteCrawler("https://u:p@h.test/")._login_for("http://h.test/")


def test_start_page_that_cannot_be_parsed_is_an_error(site, monkeypatch):
    def odd(*a):
        raise KeyError("odd")
    monkeypatch.setattr(SiteCrawler, "_resolve_link", odd)
    site.pages["/"] = '<a href="/x">x</a>'
    with pytest.raises(KeyError):
        crawl(site.url + "/")
