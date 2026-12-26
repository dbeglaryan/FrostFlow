"""The window's local server answers the window only."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import aiohttp
import pytest

from tests.conftest import import_main

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def window(tmp_path_factory):
    """The real main.py and Eel server with a temp home and no browser."""
    home = tmp_path_factory.mktemp("home")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home)}
    code = ("import main, eel; eel.start('index.html', mode=None, host='127.0.0.1', "
            f"port={port}, close_callback=lambda *a: None)")
    proc = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(300):
        try:
            socket.create_connection(("127.0.0.1", port), 0.2).close()
            break
        except OSError:
            assert proc.poll() is None, "the app did not start"
            time.sleep(0.1)
    yield port, home / ".frostflow" / "config.json"
    proc.kill()
    proc.wait()


async def call(port, function, args, headers):
    """Call one exposed function over the socket. None when there is no answer."""
    async with aiohttp.ClientSession() as session:
        try:
            async with session.ws_connect(f"http://127.0.0.1:{port}/eel?page=index.html", headers=headers) as ws:
                await ws.send_json({"call": 1, "name": function, "args": args})
                while True:
                    msg = await ws.receive(timeout=3)
                    if msg.type is not aiohttp.WSMsgType.TEXT:
                        return None
                    data = json.loads(msg.data)
                    if data.get("return") == 1:
                        return data
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return None


def test_the_start_does_not_wait_for_the_name_of_the_computer(monkeypatch):
    """That lookup can take half a minute on a Mac."""
    import_main()
    from gevent import pywsgi
    monkeypatch.setattr(pywsgi.socket, "getfqdn", lambda *a: pytest.fail("the name of the computer was looked up"))
    server = pywsgi.WSGIServer(("127.0.0.1", 0), None)
    server.update_environ()
    assert server.environ["SERVER_NAME"] == "127.0.0.1"


async def test_the_window_itself_works(window):
    port, saved = window
    for host in ("127.0.0.1", "localhost"):
        own = {"Host": f"{host}:{port}", "Origin": f"http://{host}:{port}"}
        assert (await call(port, "save_settings", [{"bandwidth_limit": 1024}], own))["value"] == []
    assert json.loads(saved.read_text())["bandwidth_limit"] == 1024


@pytest.mark.parametrize("headers", [
    {"Origin": "http://other.example"},
    {"Origin": "http://127.0.0.1:1"},
    {"Origin": "null"},
    {},
    {"Host": "other.example", "Origin": "http://other.example"},
])
async def test_other_origins_and_hosts_get_no_answer(window, headers):
    port, saved = window
    assert await call(port, "save_settings", [{"bandwidth_limit": 777}], headers) is None
    assert not saved.exists() or json.loads(saved.read_text())["bandwidth_limit"] != 777


async def test_pages_are_refused_to_other_hosts_and_frames(window):
    port, _ = window
    async with aiohttp.ClientSession() as session:
        async def status(path, **headers):
            async with session.get(f"http://127.0.0.1:{port}{path}", headers=headers) as r:
                return r.status
        assert await status("/index.html") == 200
        assert await status("/eel.js") == 200
        assert await status("/index.html", Host="other.example") == 403
        assert await status("/index.html", **{"Sec-Fetch-Dest": "iframe"}) == 403
