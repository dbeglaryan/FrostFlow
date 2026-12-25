"""Logins and custom headers go to their own site and nowhere else."""

import logging
import re
import sqlite3
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from core import config, state_manager
from core.engine import SwarmEngine
from core.utils import auto_organize_path, host_port, redact_log_record, strip_login

SECRET = "TESTPW"
BODY = b"z" * 2_000_000


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.setattr(state_manager, "DB_PATH", str(tmp_path / "state.db"))
    monkeypatch.setattr(state_manager.StateManager, "_instance", None)
    return tmp_path


@pytest.fixture
async def sites():
    """first redirects to second. Both record the headers they get."""
    seen = {"first": [], "second": []}
    servers = {}

    def handler(name):
        async def handle(request):
            seen[name].append(dict(request.headers))
            if request.path == "/away.bin":
                raise web.HTTPFound(f"http://localhost:{servers['second'].port}/file.bin")
            return web.FileResponse(handle.file)
        return handle

    async def start(name, file):
        app = web.Application()
        h = handler(name)
        h.file = file
        app.router.add_route("*", "/{p}", h)
        servers[name] = TestServer(app)
        await servers[name].start_server()

    async def begin(folder):
        file = folder / "served.bin"
        file.write_bytes(BODY)
        await start("first", file)
        await start("second", file)
        return servers["first"].port, seen
    yield begin
    for s in servers.values():
        await s.close()


async def run(url, folder, headers=None):
    engine = SwarmEngine(url, str(folder / "out"), 4)
    engine._extra_headers = headers or {}
    await engine.execute()
    assert engine.status == "completed" and Path(engine.filepath).read_bytes() == BODY
    return engine


async def test_a_login_reaches_only_its_own_site(home, sites):
    port, seen = await sites(home)
    await run(f"http://alice:{SECRET}@127.0.0.1:{port}/away.bin", home)
    assert all(h["Authorization"].startswith("Basic ") for h in seen["first"])
    assert seen["second"] and not any("Authorization" in h for h in seen["second"])
    assert SECRET not in str(seen)
    assert all(h["Referer"] == f"http://127.0.0.1:{port}/" for h in seen["first"] + seen["second"])
    for file in home.glob("state.db*"):
        assert SECRET.encode() not in file.read_bytes()


async def test_custom_headers_do_not_follow_a_redirect_away(home, sites):
    port, seen = await sites(home)
    mine = {"X-Demo-Token": "for-first", "User-Agent": "Mine/1"}
    await run(f"http://127.0.0.1:{port}/away.bin", home, mine)
    assert all(h["X-Demo-Token"] == "for-first" for h in seen["first"])
    assert seen["second"] and not any("X-Demo-Token" in h for h in seen["second"])
    assert all(h["User-Agent"] == "Mine/1" for h in seen["second"])


async def test_custom_headers_are_sent_on_every_request_to_their_site(home, sites):
    port, seen = await sites(home)
    await run(f"http://127.0.0.1:{port}/file.bin", home, {"X-Demo-Token": "t"})
    assert len(seen["first"]) >= 3 and all(h["X-Demo-Token"] == "t" for h in seen["first"])


async def test_logins_saved_by_older_versions_are_removed(home):
    await state_manager.StateManager().init_db()
    db = sqlite3.connect(home / "state.db")
    db.execute("INSERT INTO history (url, filename, completed_at) VALUES (?, 'a', 1)",
               (f"https://bob:{SECRET}@h.example/a?x=1@2",))
    db.execute("INSERT INTO history (url, filename, completed_at) VALUES ('https://h.example/@me', 'b', 1)")
    db.commit()
    db.close()
    state_manager.close_db()  # as after a restart
    state = state_manager.StateManager()
    await state.init_db()
    assert {h["url"] for h in await state.get_history()} == {"https://h.example/a?x=1@2", "https://h.example/@me"}
    for file in home.glob("state.db*"):
        assert SECRET.encode() not in file.read_bytes()


@pytest.mark.parametrize("url,clean", [
    ("http://u:p@h.example:81/a", "http://h.example:81/a"),
    ("http://u:p%40q@[::1]:81/a", "http://[::1]:81/a"),
    ("https://h.example/@me?x=a@b", "https://h.example/@me?x=a@b"),
    ("not a link", "not a link"), ("", ""),
])
def test_strip_login(url, clean):
    assert strip_login(url) == clean


def test_folder_names_and_log_lines_hold_no_login():
    url = f"http://alice:{SECRET}@h.example:81/files/a.zip"
    assert host_port(url) == "h.example:81"
    assert SECRET not in auto_organize_path(url)
    record = logging.LogRecord("x", 20, "", 0, "Failed %s twice", (url,), None)
    assert redact_log_record(record) and SECRET not in record.getMessage()


# ── The page ──

APP_JS = (Path(__file__).resolve().parent.parent / "web" / "app.js").read_text(encoding="utf-8")


def test_no_remote_text_inside_inline_code():
    assert re.findall(r"""\son\w+="[^"]*\$\{escapeHtml\(""", APP_JS) == []


def test_only_the_form_sends_typed_headers():
    html = (Path(__file__).resolve().parent.parent / "web" / "index.html").read_text(encoding="utf-8")
    assert html.count("startDownload(true)") == 2 and "startDownload()" not in html
    assert "startDownload(true)" not in APP_JS
