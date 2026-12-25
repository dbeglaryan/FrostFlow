"""REST server: who may call it, where it may write, and answers that are true."""

import asyncio
import os

import pytest
from aiohttp.test_utils import TestClient, TestServer

from core import api
from tests.fault_server import random_bytes

TOKEN = "test-token-0123456789abcdef"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
MB = 1 << 20
BODY = random_bytes(MB)


@pytest.fixture
def folder(settings, tmp_path):
    return tmp_path / "dl"


@pytest.fixture
async def rest(folder):
    async with TestClient(TestServer(api.create_api_app(TOKEN)), headers=AUTH) as client:
        yield client


def files(folder):
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*"))


async def status(rest, dl_id):
    return await (await rest.get(f"/api/status/{dl_id}")).json()


async def until(rest, dl_id, test):
    for _ in range(1000):
        entry = await status(rest, dl_id)
        if test(entry):
            return entry
        await asyncio.sleep(0.01)
    pytest.fail(f"timed out, last status {entry}")


async def finished(rest, reply):
    assert reply.status == 201, await reply.text()
    return await until(rest, (await reply.json())["download_id"], lambda e: e["status"] in ("completed", "failed"))


# ── who may call ──

ROUTES = [("GET", "/api/health"), ("GET", "/api/status"), ("GET", "/api/status/x"), ("POST", "/api/download"),
          ("POST", "/api/batch"), ("POST", "/api/scan"), ("POST", "/api/crawl"), ("DELETE", "/api/download/x"),
          ("POST", "/api/download/x/pause"), ("POST", "/api/download/x/resume")]


def test_default_address_is_this_computer_only():
    assert api.build_cli_parser().parse_args(["server"]).host == "127.0.0.1"
    assert api.start_api_server.__defaults__[0] == "127.0.0.1"


async def test_every_route_needs_the_token(rest):
    listed = {(r.method, r.resource.canonical) for r in rest.app.router.routes() if r.method != "HEAD"}
    assert len(listed) == len(ROUTES)
    for method, path in ROUTES:
        for sent in ("", "Bearer wrong", TOKEN, "Bearer \u00e9"):
            r = await rest.request(method, path, json={}, headers={"Authorization": sent})
            assert r.status == 401, (method, path, sent)


@pytest.mark.parametrize("extra", [
    {"Origin": "http://other.example"}, {"Origin": "null"}, {"Host": "other.example"}])
async def test_web_pages_are_refused_even_with_the_token(rest, extra):
    assert (await rest.get("/api/health")).status == 200
    assert (await rest.get("/api/health", headers=extra)).status == 403


async def test_body_must_be_a_json_object(rest):
    r = await rest.post("/api/download", data='{"url": "http://127.0.0.1:1/x"}', headers={"Content-Type": "text/plain"})
    assert r.status == 415
    for path in ("download", "batch", "scan", "crawl"):
        for body in (b"not json", b"[]", b"{}"):
            r = await rest.post(f"/api/{path}", data=body, headers={"Content-Type": "application/json"})
            assert r.status == 400, (path, body)


def test_token_file_is_made_once_and_the_variable_wins(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "API_TOKEN_PATH", str(tmp_path / "x" / "api_token"))
    monkeypatch.delenv("FROSTFLOW_API_TOKEN", raising=False)
    first = api.load_api_token()
    assert len(first) >= 40 and api.load_api_token() == first
    monkeypatch.setenv("FROSTFLOW_API_TOKEN", "a" * 24)
    assert api.load_api_token() == "a" * 24
    monkeypatch.setenv("FROSTFLOW_API_TOKEN", "short")
    with pytest.raises(ValueError):
        api.load_api_token()


# ── where it may write ──

@pytest.mark.parametrize("fields", [
    {"dest": ".."}, {"dest": "sub/../../other"}, {"dest": "FULL PATH"}, {"subfolder": "../other"}, {"dest": 5},
    {"dest": "~/other"}])
@pytest.mark.parametrize("route", ["download", "batch"])
async def test_folders_outside_download_dir_are_refused(rest, faults, folder, route, fields, monkeypatch):
    monkeypatch.chdir(folder)  # if this ever fails, stay inside the temp folder
    if fields.get("dest") == "FULL PATH":
        fields = {"dest": str(folder.parent / "other")}
    faults.add("/ok.bin", BODY)
    url = faults.url("/ok.bin")
    if route == "download":
        body = {"url": url, **fields}
    else:
        body = {"urls": [url, {"url": url, "subfolder": fields.get("subfolder")}], "dest": fields.get("dest", "")}
    assert (await rest.post(f"/api/{route}", json=body)).status == 400
    assert api._jobs().jobs() == [] and files(folder.parent) == ["dl"]


@pytest.mark.skipif(os.name != "nt", reason="Windows paths")
@pytest.mark.parametrize("dest", ["Z:/x", "C:/", r"\\server.invalid\share", r"\\?\C:\x", "/x"])
def test_windows_paths_outside_are_refused_without_touching_them(folder, dest, monkeypatch):
    seen = []
    real = os.path.realpath
    monkeypatch.setattr(os.path, "realpath", lambda p, **k: seen.append(p) or real(p, **k))
    with pytest.raises(ValueError):
        api._resolve_dest(str(folder), dest)
    assert seen == []


@pytest.mark.skipif(os.name != "nt", reason="Windows paths")
def test_download_dir_may_be_the_root_of_a_share_or_a_drive(monkeypatch):
    monkeypatch.setattr(os.path, "realpath", os.path.abspath)  # contact no server
    assert api._resolve_dest(r"\\nas\share", None, "sub") == r"\\nas\share\sub"
    assert api._resolve_dest("Q:\\", None, "sub") == "Q:\\sub"
    for bad in (r"\\nas\share2\x", r"\\nas\other", "C:/x"):
        with pytest.raises(ValueError):
            api._resolve_dest(r"\\nas\share", bad)


async def test_a_link_out_of_the_folder_is_refused(rest, folder):
    outside = folder.parent / "outside"
    outside.mkdir()
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(outside), str(folder / "link"))
    else:
        (folder / "link").symlink_to(outside)
    r = await rest.post("/api/download", json={"url": "http://127.0.0.1:1/ok.bin", "dest": "link"})
    assert r.status == 400


async def test_a_file_name_cannot_leave_the_folder(rest, faults, folder):
    faults.add("/ok.bin", BODY)
    done = await finished(rest, await rest.post("/api/download", json={
        "url": faults.url("/ok.bin"), "filename": "../../escaped.txt", "subfolder": "sub"}))
    assert done["status"] == "completed" and os.path.dirname(done["filepath"]) == str(folder / "sub")
    assert len(files(folder.parent)) == 3  # dl, dl/sub and the file


async def test_a_full_path_inside_download_dir_works(rest, faults, folder):
    faults.add("/ok.bin", BODY)
    await finished(rest, await rest.post("/api/download", json={
        "url": faults.url("/ok.bin"), "dest": str(folder / "a" / "b")}))
    assert (folder / "a" / "b" / "ok.bin").read_bytes() == BODY


@pytest.mark.parametrize("fields", [
    {"url": "file:///c:/x"}, {"url": 5}, {"connections": "8"}, {"connections": 0}, {"connections": True}, {"filename": 5}])
async def test_bad_values_are_refused(rest, fields):
    r = await rest.post("/api/download", json={"url": "http://127.0.0.1:1/x", **fields})
    assert r.status == 400 and api._jobs().jobs() == []


# ── downloads ──

async def test_download_batch_and_failure(rest, faults, folder):
    faults.add("/a.bin", BODY)
    faults.add("/b.bin", BODY)
    done = await finished(rest, await rest.post("/api/download", json={"url": faults.url("/a.bin")}))
    assert (done["status"], done["percent"], done["file_size"]) == ("completed", 100, MB)
    assert (folder / "a.bin").read_bytes() == BODY
    reply = await rest.post("/api/batch", json={"urls": [faults.url("/a.bin"), {"url": faults.url("/b.bin")}]})
    started = (await reply.json())["downloads"]
    for item in started:
        assert (await until(rest, item["download_id"], lambda e: e["completed_at"]))["status"] == "completed"
    failed = await finished(rest, await rest.post("/api/download", json={"url": faults.url("/missing.bin")}))
    assert failed["status"] == "failed" and "404" in failed["error"]
    assert (await rest.get("/api/status/nope")).status == 404


async def test_a_login_in_the_link_is_never_shown(rest, faults):
    faults.add("/a.bin", BODY)
    url = faults.url("/a.bin").replace("http://", "http://alice:TESTPW@")
    reply = await rest.post("/api/download", json={"url": url})
    assert "TESTPW" not in await reply.text()
    await finished(rest, reply)
    assert "TESTPW" not in await (await rest.get("/api/status")).text()


@pytest.mark.parametrize("options", [
    {"rate": 200_000}, {"hold_after": 1000}, {"chunked": True, "rate": 200_000}], ids=["slow", "silent", "no-size"])
async def test_cancel_stops_the_transfer_and_stays_cancelled(rest, faults, folder, options):
    res = faults.add("/x.bin", BODY * 4, **options)
    dl_id = (await (await rest.post("/api/download", json={"url": faults.url("/x.bin")})).json())["download_id"]
    while not res.sent:
        await asyncio.sleep(0.02)
    r = await rest.delete(f"/api/download/{dl_id}")
    assert (r.status, (await r.json())["status"]) == (200, "cancelled")
    assert files(folder) == []
    res.release.set()
    await asyncio.sleep(0.3)
    assert (await status(rest, dl_id))["status"] == "cancelled" and files(folder) == []
    assert (await rest.delete(f"/api/download/{dl_id}")).status == 200  # asking again is harmless


async def test_cancel_leaves_a_finished_download_alone(rest, faults, folder):
    faults.add("/ok.bin", BODY)
    done = await finished(rest, await rest.post("/api/download", json={"url": faults.url("/ok.bin")}))
    assert (await rest.delete(f"/api/download/{done['id']}")).status == 409
    assert (await rest.post(f"/api/download/{done['id']}/pause")).status == 409
    assert files(folder) == ["ok.bin"]
    assert (await rest.delete("/api/download/nope")).status == 404


async def test_limit_pause_and_resume(rest, faults, folder, settings):
    settings(max_concurrent_downloads=2)
    for i in range(4):
        faults.add(f"/r{i}.zip", BODY, rate=100_000)
    made = await (await rest.post("/api/batch", json={
        "urls": [faults.url(f"/r{i}.zip") for i in range(4)], "organize": False})).json()
    ids = [d["download_id"] for d in made["downloads"]]
    shown = (await (await rest.get("/api/status")).json())["downloads"]
    assert [d["status"] for d in shown] == ["downloading"] * 2 + ["queued"] * 2
    r = await rest.post(f"/api/download/{ids[0]}/pause")
    assert r.status == 200 and (await r.json())["status"] == "paused"
    assert (await rest.post(f"/api/download/{ids[0]}/resume")).status == 200
    for i in ids:
        assert (await rest.delete(f"/api/download/{i}")).status == 200
    assert files(folder) == []


# ── scan and crawl ──

async def test_scan_and_crawl(rest, faults):
    faults.add("/", b'<a href="/two">two</a><img src="/pic.png">', content_type="text/html")
    faults.add("/two", b"two", content_type="text/html")
    scan = await (await rest.post("/api/scan", json={"url": faults.url("/")})).json()
    assert [r["url"] for r in scan["resources"]] == [faults.url("/pic.png")]
    for depth, count in ({"depth": 0}, 1), ({"max_depth": 1}, 2):
        crawl = await (await rest.post("/api/crawl", json={"url": faults.url("/"), **depth})).json()
        assert crawl["page_count"] == count
    faults.add("/robots.txt", b"User-agent: *\nDisallow: /")
    r = await rest.post("/api/crawl", json={"url": faults.url("/")})
    assert r.status == 502 and "robots.txt" in (await r.json())["error"]
    assert (await rest.post("/api/scan", json={"url": faults.url("/gone")})).status == 502
