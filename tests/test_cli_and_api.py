"""The command line and the REST API against the local server."""

import asyncio
import hashlib
import json
import sys

import pytest
from aiohttp.test_utils import TestClient, TestServer

from core import api
from tests.fault_server import random_bytes

MB = 1 << 20
BODY = random_bytes(MB)
PAGE = b"""<html><body><a href="/a.bin.zip">zip</a><img src="/pic.png"><a href="/two">two</a></body></html>"""


@pytest.fixture
def cli(monkeypatch, settings):
    def run(*args):
        monkeypatch.setattr(sys, "argv", ["frostflow", *map(str, args)])
        return api.cli_main()
    return run


@pytest.fixture
def site(faults):
    faults.add("/", PAGE, content_type="text/html")
    faults.add("/two", PAGE, content_type="text/html")
    faults.add("/a.bin.zip", BODY)
    faults.add("/pic.png", b"png", content_type="image/png")
    return faults


# ── CLI ──

@pytest.mark.parametrize("flags", [[], ["--quiet"], ["--json"]], ids=["plain", "quiet", "json"])
def test_download(cli, faults, tmp_path, capsys, flags):
    faults.add("/a.bin", BODY)
    assert cli("download", faults.url("/a.bin"), "-o", tmp_path / "out", *flags) == 0
    assert (tmp_path / "out" / "a.bin").read_bytes() == BODY
    if flags == ["--json"]:
        events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        assert events[0]["event"] == "start"
        assert events[-1]["event"] == "complete"
        assert events[-1]["hash"] == hashlib.sha256(BODY).hexdigest()


def test_download_of_a_missing_file_returns_an_error_code(cli, faults):
    assert cli("download", faults.url("/missing.bin"), "--quiet") != 0


def test_batch(cli, faults, tmp_path):
    faults.add("/a.bin", BODY)
    faults.add("/b.bin", BODY[::-1])
    links = tmp_path / "urls.txt"
    links.write_text(f"{faults.url('/a.bin')}\n# note\n{faults.url('/b.bin')}\n")
    assert cli("batch", links, "-o", tmp_path / "out") == 0
    assert (tmp_path / "out" / "a.bin").read_bytes() == BODY
    assert (tmp_path / "out" / "b.bin").read_bytes() == BODY[::-1]


def test_curl(cli, faults, tmp_path):
    faults.add("/a.bin", BODY)
    assert cli("curl", f"curl -H 'X-Test: 1' {faults.url('/a.bin')}") == 0
    assert (tmp_path / "dl" / "a.bin").read_bytes() == BODY


def test_scan_inspect_and_crawl(cli, site):
    assert cli("scan", site.url("/")) == 0
    assert cli("inspect", site.url("/a.bin.zip")) == 0
    assert cli("crawl", site.url("/"), "--depth", "1") == 0


# ── REST API ──

@pytest.fixture
async def rest(settings):
    api._active_downloads.clear()
    async with TestClient(TestServer(api.create_api_app())) as client:
        yield client


async def finished(rest, dl_id):
    for _ in range(500):
        entry = await (await rest.get(f"/api/status/{dl_id}")).json()
        if entry["status"] in ("completed", "failed"):
            return entry
        await asyncio.sleep(0.01)
    raise AssertionError("download did not finish")


async def test_rest_download(rest, faults, tmp_path):
    faults.add("/a.bin", BODY)
    reply = await rest.post("/api/download", json={"url": faults.url("/a.bin")})
    assert reply.status == 201
    entry = await finished(rest, (await reply.json())["download_id"])
    assert entry["status"] == "completed"
    assert (tmp_path / "dl" / "a.bin").read_bytes() == BODY


async def test_rest_batch(rest, faults):
    faults.add("/a.bin", BODY)
    faults.add("/b.bin", BODY)
    reply = await rest.post("/api/batch", json={"urls": [faults.url("/a.bin"), {"url": faults.url("/b.bin")}]})
    started = (await reply.json())["downloads"]
    assert len(started) == 2
    for item in started:
        assert (await finished(rest, item["download_id"]))["status"] == "completed"


async def test_rest_failure_is_visible(rest, faults):
    reply = await rest.post("/api/download", json={"url": faults.url("/missing.bin")})
    entry = await finished(rest, (await reply.json())["download_id"])
    assert entry["status"] == "failed" and "404" in entry["error"]


async def test_rest_rejects_bad_requests(rest):
    assert (await rest.get("/api/health")).status == 200
    assert (await rest.get("/api/status/nope")).status == 404
    assert (await rest.delete("/api/download/nope")).status == 404
    for path in ("download", "batch", "scan", "crawl"):
        assert (await rest.post(f"/api/{path}", data=b"not json")).status == 400
        assert (await rest.post(f"/api/{path}", json={})).status == 400


async def test_rest_scan_and_crawl(rest, site):
    scan = await (await rest.post("/api/scan", json={"url": site.url("/")})).json()
    assert site.url("/pic.png") in {r["url"] for r in scan["resources"]}
    crawl = await (await rest.post("/api/crawl", json={"url": site.url("/"), "max_depth": 1})).json()
    assert crawl["page_count"] >= 1
