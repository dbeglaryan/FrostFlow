"""The command line. Most cases run in this process, a few as a user runs them."""

import csv
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

from core import api
from core.jobs import JobService
from tests.conftest import wait_for
from tests.fault_server import random_bytes

ROOT = Path(__file__).resolve().parent.parent
MB = 1 << 20
BODY = random_bytes(MB)
PAGE = b"""<html><body><a href="/a.zip">zip</a><img src="/pic.png"><a href="/two">two</a></body></html>"""


@pytest.fixture
def cli(monkeypatch, settings, tmp_path):
    monkeypatch.chdir(tmp_path)

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["frostflow", *map(str, args)])
        return api.cli_main()
    return run


@pytest.fixture
def site(faults):
    faults.add("/", PAGE, content_type="text/html")
    faults.add("/two", b"two", content_type="text/html")
    faults.add("/a.zip", BODY)
    faults.add("/pic.png", b"png", content_type="image/png")
    faults.add("/bad", b'<a href="/missing.pdf">x</a>', content_type="text/html")
    return faults


def strict(text):
    def bad(name):
        raise AssertionError(f"not JSON: {name}")
    return json.loads(text, parse_constant=bad)


def events(capsys):
    return [strict(line) for line in capsys.readouterr().out.splitlines()]


# ── download ──

@pytest.mark.parametrize("flags", [[], ["--quiet"], ["--json"]], ids=["plain", "quiet", "json"])
def test_download(cli, faults, tmp_path, capsys, flags):
    faults.add("/a.bin", BODY)
    assert cli("download", faults.url("/a.bin"), "-o", tmp_path / "out", *flags) == 0
    assert (tmp_path / "out" / "a.bin").read_bytes() == BODY
    if flags == ["--json"]:
        first, *_, last = events(capsys)
        assert first["event"] == "start"
        assert (last["event"], last["size"], last["hash"]) == ("complete", MB, hashlib.sha256(BODY).hexdigest())
        assert last["file"] == str(tmp_path / "out" / "a.bin")


def test_failure_gives_one_error_event_and_a_code(cli, faults, capsys):
    assert cli("download", faults.url("/missing.bin"), "--json") == api.EXIT_NETWORK_ERROR
    assert [e["event"] for e in events(capsys)] == ["start", "error"]


def test_unknown_size_is_null_and_the_result_has_the_real_one(cli, faults, capsys):
    faults.add("/a.bin", BODY, chunked=True, rate=MB)
    assert cli("download", faults.url("/a.bin"), "--json") == 0
    got = events(capsys)
    # A slow machine also shows the very last step, when all bytes are there and the size is known
    steps = [e for e in got if e["event"] == "progress" and e["percent"] != 100]
    assert steps and all(e["file_size"] is None and e["percent"] is None and e["eta"] is None for e in steps)
    assert got[-1]["size"] == MB


def test_hooks_run_for_success_and_failure_and_stay_out_of_the_json(cli, faults, capfd):
    faults.add("/a.bin", BODY)
    hook = f'"{Path(sys.executable).as_posix()}" -c "import os; print(\'HOOK\', os.environ[\'OMNI_SIZE\'])"'
    assert cli("download", faults.url("/a.bin"), "--json", "--on-complete", hook, "--on-error", "none") == 0
    out, err = capfd.readouterr()
    [strict(line) for line in out.splitlines()]
    assert f"HOOK {MB}" in err
    assert cli("download", faults.url("/missing"), "--json", "--on-error", hook) != 0
    assert "HOOK 0" in capfd.readouterr().err


def test_headers_reach_every_request_and_engine_headers_are_not_overridden(cli, faults, tmp_path, capsys):
    faults.add("/p.bin", BODY, cookie="sid=1")
    assert cli("download", faults.url("/p.bin"), "-H", "Cookie: sid=1", "--header", "user-agent: Me",
               "-H", "Range: bytes=5-9", "-H", "Accept-Encoding: SECRET", "-q", "-o", "out") == 0
    assert (tmp_path / "out" / "p.bin").read_bytes() == BODY
    for r in faults.requests:
        assert r.headers["Cookie"] == "sid=1" and r.headers["Accept-Encoding"] == "identity"
        assert [v for k, v in r.headers.items() if k.lower() == "user-agent"] == ["Me"]
    said = "".join(capsys.readouterr())
    assert "Range" in said and "SECRET" not in said and "sid=1" not in said


@pytest.mark.parametrize("args", [
    ["download", "http://127.0.0.1:9/a", "-H", "Authorization SECRET"],
    ["download", "http://127.0.0.1:9/a", "--format", "1080"],
    ["download", "https://www.youtube.com/watch?v=x", "-H", "Authorization: SECRET"],
    ["download", "https://www.youtube.com/watch?v=x", "--filename", "a.mp4"],
    ["curl", "curl -x socks5://127.0.0.1:9 http://127.0.0.1:9/a"],
    ["curl", "curl --doh-url http://127.0.0.1:9/ -H 'Authorization: SECRET' http://127.0.0.1:9/f"],
    ["config", "set", "max_concurrent_downloads", "many"],
])
def test_an_option_that_cannot_work_is_refused(cli, capsys, args, monkeypatch):
    monkeypatch.setattr(JobService, "submit", None)  # nothing may start
    assert cli(*args) == 2
    assert "SECRET" not in "".join(capsys.readouterr())


def test_ctrl_c_keeps_the_part_and_the_same_command_continues(cli, faults, tmp_path):
    import _thread
    import threading
    body = random_bytes(4 * MB)
    res = faults.add("/c.bin", body, rate=400_000)
    command = ["download", faults.url("/c.bin"), "-q", "-c", "4", "-o", "out"]

    def press():
        wait_for(lambda: res.sent > MB)
        _thread.interrupt_main()
    threading.Thread(target=press, daemon=True).start()
    assert cli(*command) == 1
    assert [p.name for p in (tmp_path / "out").iterdir()] == ["c.bin.frostflow.part"]
    res.rate, before = 0, res.sent
    assert cli(*command) == 0
    assert (tmp_path / "out" / "c.bin").read_bytes() == body and res.sent - before < 3.3 * MB


# ── video sites ──

@pytest.fixture
def videos(monkeypatch):
    """Pretend that every link is a video. Records the jobs instead of running yt-dlp."""
    from core import runners
    ran = []

    def run(kind):
        def runner(job):
            ran.append((kind, job.url, job.args))
            path = os.path.join(job.args["dest"], f"{len(ran)}.mp4")
            os.makedirs(job.args["dest"], exist_ok=True)
            with open(path, "w") as f:
                f.write("v")
            return {"files": [path]}
        return runner
    monkeypatch.setitem(runners.RUNNERS, "video", run("video"))
    monkeypatch.setitem(runners.RUNNERS, "audio", run("audio"))
    return ran


def test_video_options_reach_the_job(cli, videos):
    url = "https://www.youtube.com/watch?v=x"
    assert cli("download", url, "-q", "--format", "720", "-H", "Cookie: a=1") == 0
    assert cli("download", url, "-q", "--format", "audio") == 0
    assert cli("download", "https://www.youtube.com/playlist?list=1", "-q") == 0
    assert [(k, a.get("format"), a.get("playlist")) for k, _, a in videos] == [
        ("video", "720", False), ("audio", "mp3", None), ("video", "best", True)]
    assert videos[0][2]["headers"] == {"Cookie": "a=1"}


@pytest.fixture
def playlist(cli, videos, monkeypatch):
    items = [{"url": f"http://x.test/{i}", "title": f"t{i}", "duration": 60} for i in range(1, 5)]
    monkeypatch.setattr(api, "extract_entries", lambda url, quality: [dict(i) for i in items])

    def run(*args):
        videos.clear()
        return cli("playlist", "http://x.test/list", *args), "".join(url[-1] for _, url, _ in videos)
    run.items = items
    return run


@pytest.mark.parametrize("select,code,got", [
    ("9", 2, ""), ("3-1", 2, ""), ("abc", 2, ""), ("0", 2, ""), ("2,4", 0, "24"), ("3-9", 0, "34"),
    ("1-99999999999", 0, "1234")])
def test_playlist_select(playlist, select, code, got):
    assert playlist("--select", select, "--json") == (code, got)


def test_playlist_entry_without_a_link_is_a_failure(playlist, capsys):
    playlist.items[1]["url"] = None
    assert playlist("--json") == (1, "134")
    assert [e["index"] for e in events(capsys) if e["event"] == "error"] == [2]


def test_playlist_that_cannot_be_read_says_why(cli, monkeypatch, capsys):
    def fail(*args):
        raise RuntimeError("Private playlist")
    monkeypatch.setattr(api, "extract_entries", fail)
    assert cli("playlist", "http://x.test/list", "--json") == 1
    assert events(capsys) == [{"event": "error", "error": "Private playlist"}]


# ── batch ──

@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
@pytest.mark.parametrize("flag", ["--json", "--quiet"])
def test_batch_file(cli, faults, tmp_path, capsys, encoding, flag):
    for name in ("ok1.zip", "it's.zip", "q.zip", "n.zip"):
        faults.add(f"/{name}", name.encode() * 100)
    base = faults.url("")
    (tmp_path / "b.txt").write_bytes((
        f"{base}/ok1.zip\r\n# c\r\n\r\n{base}/it's.zip\r\n\"{base}/q.zip\"\r\n"
        f"{base}/n.zip --filename \"my file.zip\"\r\n").encode(encoding))
    assert cli("batch", "b.txt", flag, "-o", "out") == 0
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["it's.zip", "my file.zip", "ok1.zip", "q.zip"]
    if flag == "--json":
        got = events(capsys)
        assert all("index" in e for e in got if e["event"] in ("start", "complete"))
        assert got[-1] == {"event": "batch_complete", "completed": 4, "failed": 0}
    else:
        assert capsys.readouterr().out == ""


def test_batch_reports_bad_lines_and_goes_on(cli, faults, tmp_path, capsys):
    faults.add("/b.zip", BODY)
    (tmp_path / "b.txt").write_text(f"{faults.url('/a.zip')} -f it's\n{faults.url('/b.zip')}\n{faults.url('/no.zip')}\n")
    assert cli("batch", "b.txt", "--json", "-o", "out") == 1
    out, err = capsys.readouterr()
    got = [strict(line) for line in out.splitlines()]
    assert [e["line"] for e in got if "line" in e] == [1] and "Line 1" in err
    assert (got[0]["total"], got[-1]["completed"], got[-1]["failed"]) == (3, 1, 2)


def test_batch_parallel_and_organize(cli, faults, tmp_path):
    for i in range(5):
        faults.add(f"/files/{i}.zip", BODY, rate=3 * MB)
    (tmp_path / "b.txt").write_text("\n".join(faults.url(f"/files/{i}.zip") for i in range(5)))
    assert cli("batch", "b.txt", "-q", "--parallel", "2", "--organize", "-o", "out") == 0
    assert faults.peak_paths <= 2
    folder, = (tmp_path / "out").iterdir()
    assert folder.name.startswith("127.0.0.1") and len(list((folder / "files").iterdir())) == 5


# ── scan, crawl, inspect, curl ──

def test_scan_with_downloads(cli, site, tmp_path, capsys):
    assert cli("scan", site.url("/"), "--json", "--download", "-o", "out") == 0
    got = {r["filename"]: r["download"]["status"] for r in strict(capsys.readouterr().out)}
    assert got == {"a.zip": "complete", "pic.png": "complete"}
    assert (tmp_path / "out" / "a.zip").read_bytes() == BODY
    assert cli("scan", site.url("/"), "--json", "--filter", "archives") == 0
    assert [r["filename"] for r in strict(capsys.readouterr().out)] == ["a.zip"]
    assert cli("scan", site.url("/bad"), "--download") == 1


def test_scan_and_crawl_of_a_page_that_is_gone(cli, site, capsys):
    for command in ("scan", "crawl"):
        assert cli(command, site.url("/gone"), "--json") == api.EXIT_NETWORK_ERROR
        out, err = capsys.readouterr()
        assert out == "" and "HTTP 404" in err


def test_crawl_with_scan(cli, site, capsys, monkeypatch):
    assert cli("crawl", site.url("/"), "--json", "--scan", "--depth", "1") == 0
    assert [len(p["resources"]) for p in strict(capsys.readouterr().out)] == [2, 0]
    real = api.WebsiteScanner.scan

    async def scan(self):
        if self.url.endswith("two"):
            raise ValueError("odd page")
        return await real(self)
    monkeypatch.setattr(api.WebsiteScanner, "scan", scan)
    assert cli("crawl", site.url("/"), "--json", "--scan") == 1
    assert [p.get("scan_error") for p in strict(capsys.readouterr().out)] == [None, "odd page"]


def test_curl(cli, faults, tmp_path, capsys):
    faults.add("/a.bin", BODY, cookie="sid=1")
    assert cli("curl", f"curl -b sid=1 {faults.url('/a.bin')} -o sub/c.bin --max-time 5") == 0
    assert (tmp_path / "sub" / "c.bin").read_bytes() == BODY
    assert "--max-time" in capsys.readouterr().err


def test_curl_sends_everything_through_its_proxy(cli, faults):
    proxy = faults.url("").split("//")[1]
    faults.add("http://target.invalid/c.bin", BODY)
    assert cli("curl", f"curl -b sid=TESTPW -x {proxy} http://target.invalid/c.bin") == 0
    assert all(r.path == "http://target.invalid/c.bin" and r.headers["Cookie"] == "sid=TESTPW" for r in faults.requests)


def test_inspect_queue_and_version(cli, site, capsys):
    assert cli("inspect", site.url("/a.zip")) == 0
    assert cli("queue") == 0 and cli("version") == 0 and cli() == 0


# ── history and settings ──

def test_history_export_has_every_record(cli, faults, tmp_path):
    assert cli("history", "--export", "csv", "--output", "e.csv") == 0
    with open("e.csv", encoding="utf-8", newline="") as f:
        assert len(list(csv.reader(f))) == 1
    for i in range(22):
        faults.add(f"/{i}.zip", b"x" * 4000)
    (tmp_path / "b.txt").write_text("\n".join(faults.url(f"/{i}.zip") for i in range(22)))
    assert cli("batch", "b.txt", "-q") == 0
    assert cli("history", "--export", "csv", "--output", "h.csv") == 0
    with open("h.csv", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 22 and rows[0]["file_size"] == "4000"
    assert cli("history", "--export", "json", "--output", "h.json", "--last", "3") == 0
    assert len(json.loads(Path("h.json").read_text("utf-8"))) == 3
    assert cli("history") == 0


def test_home_folder_in_options(cli, faults, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    for name in "abc":
        faults.add(f"/{name}.zip", BODY)
    assert cli("download", faults.url("/a.zip"), "-q", "-o", "~/Downloads") == 0
    assert cli("config", "set", "download_dir", "~/Videos") == 0
    assert cli("download", faults.url("/b.zip"), "-q") == 0
    assert cli("curl", f"curl -o ~/c.zip {faults.url('/c.zip')}") == 0
    home = tmp_path / "home"
    assert all(p.exists() for p in (home / "Downloads" / "a.zip", home / "Videos" / "b.zip", home / "c.zip"))
    assert not (tmp_path / "~").exists()


# ── as a child process, with redirected output ──

@pytest.fixture
def child(tmp_path):
    """No UTF-8 or unbuffered override that would hide a fault."""
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING", "PYTHONUNBUFFERED")}
    env.update(HOME=str(tmp_path), USERPROFILE=str(tmp_path))

    def start(*args):
        return subprocess.Popen([sys.executable, str(ROOT / "omni_dl.py"), *map(str, args)], cwd=tmp_path, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return start


@pytest.mark.parametrize("command", ["download", "scan", "none"])
def test_redirected_output_works(child, site, command):
    site.add("/%E6%97%A5%E6%9C%AC.zip", BODY)
    args = {"download": ["download", site.url("/%E6%97%A5%E6%9C%AC.zip")], "scan": ["scan", site.url("/")], "none": []}
    p = child(*args[command])
    out, err = p.communicate(timeout=60)
    assert p.returncode == 0, err
    if command == "download":
        assert "\u65e5\u672c.zip" in out.decode("utf-8")


def test_events_arrive_live_and_the_same_command_continues_after_a_kill(child, faults, tmp_path):
    body = random_bytes(4 * MB)
    res = faults.add("/c.bin", body, rate=200_000, cookie="sid=1")
    command = ["download", faults.url("/c.bin"), "--json", "-c", "4", "-o", tmp_path / "out", "-H", "Cookie: sid=1"]
    first = child(*command)
    assert strict(first.stdout.readline())["event"] == "start"
    assert strict(first.stdout.readline())["event"] == "progress"  # while the download still runs
    wait_for(lambda: res.sent > MB)
    time.sleep(2.3)  # progress is saved every 2 seconds
    first.kill()
    first.wait()
    res.rate, before = 0, res.sent
    out, err = child(*command).communicate(timeout=60)
    assert strict(out.splitlines()[-1])["event"] == "complete", err
    assert [p.name for p in (tmp_path / "out").iterdir()] == ["c.bin"]
    assert (tmp_path / "out" / "c.bin").read_bytes() == body
    assert res.sent - before < 3.5 * MB


# ── video quality ──

KNOWN = {
    "18": {"height": 360, "width": 640, "vcodec": "h264", "acodec": "aac"},
    "135": {"height": 480, "width": 854, "vcodec": "h264", "acodec": "none"},
    "136": {"height": 720, "width": 1280, "vcodec": "h264", "acodec": "none"},
    "137": {"height": 1080, "width": 1920, "vcodec": "h264", "acodec": "none"},
    "140": {"vcodec": "none", "acodec": "aac", "ext": "m4a"},
}


def pick(monkeypatch, quality, formats=tuple(KNOWN), ffmpeg=True):
    import yt_dlp
    from yt_dlp.postprocessor.ffmpeg import FFmpegMergerPP
    from core.media import base_opts, format_opts
    monkeypatch.setattr(FFmpegMergerPP, "available", property(lambda self: ffmpeg))
    monkeypatch.setattr(FFmpegMergerPP, "can_merge", lambda self: ffmpeg)
    info = {"id": "v", "title": "t", "extractor": "x", "extractor_key": "X", "webpage_url": "http://x.test/v",
            "formats": [{"url": "http://x.test/v", "ext": "mp4", "format_id": f, **KNOWN[f]} for f in formats]}
    with yt_dlp.YoutubeDL({**base_opts(), **format_opts(quality), "simulate": True}) as ydl:
        return ydl.process_video_result(info, download=False)["format_id"]


@pytest.mark.parametrize("quality,want", [
    ("best", "137+140"), (None, "137+140"), ("1080", "137+140"), ("720", "136+140"), ("480", "135+140"),
    ("audio", "140"), ("bestvideo[height<=720]+bestaudio", "136+140")])
def test_quality_names(monkeypatch, quality, want):
    assert pick(monkeypatch, quality) == want


def test_quality_falls_back(monkeypatch):
    assert pick(monkeypatch, "1080", ffmpeg=False) == "18"
    assert pick(monkeypatch, "best", ffmpeg=False) == "18"
    assert pick(monkeypatch, "480", ("137", "140")) == "137+140"


# ── the README and the guide ──

def test_documented_examples_and_flags_exist():
    parser = api.build_cli_parser()
    text = "".join((ROOT / name).read_text("utf-8") for name in ("README.md", "docs/USAGE.md"))
    lines = re.findall(r"^frostflow (.+)$", text, re.M)
    assert len(lines) > 10
    for line in lines:
        parser.parse_args(shlex.split(line, comments=True))
    flags = re.search(r"\| Option \|(.+?)\n\n", text, re.S).group(1)
    known = {s for sub in parser._subparsers._group_actions[0].choices.values() for s in sub._option_string_actions}
    assert set(re.findall(r"`(--?[\w-]+)`", flags)) <= known
