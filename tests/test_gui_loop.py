"""The window must keep answering while work is running. Real Eel loop, see gui_probe.py."""

import json
import os
import subprocess
import sys

import pytest

from tests.fault_server import random_bytes

PROBE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gui_probe.py")


@pytest.fixture
def probe(tmp_path):
    (tmp_path / ".frostflow").mkdir()
    (tmp_path / "dl").mkdir()
    (tmp_path / ".frostflow" / "config.json").write_text(json.dumps({"download_dir": str(tmp_path / "dl")}))

    def run(scenario, url):
        env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
        out = subprocess.run([sys.executable, PROBE, scenario, url], env=env, capture_output=True, text=True, timeout=60)
        assert out.stdout.strip(), out.stderr
        return json.loads(out.stdout.strip().splitlines()[-1])
    return run


def names(result):
    return [c[0] for c in result["calls"]]


def test_cancel_is_shown_as_cancelled_and_leaves_no_file(probe, faults, tmp_path):
    faults.add("/x.zip", random_bytes(6 << 20), rate=100_000)
    seen = names(probe("cancel", faults.url("/x.zip")))
    assert "download_cancelled" in seen and "download_completed" not in seen
    assert [p for p in (tmp_path / "dl").rglob("*") if p.is_file()] == []


@pytest.mark.parametrize("scenario,path,answer", [
    ("lookup", "/clip.mp4", "show_format_picker"), ("scan", "/page", "scan_results"),
    ("video", "/clip.mp4", "download_completed")])
def test_blocking_work_does_not_stop_the_window(probe, faults, scenario, path, answer):
    faults.add("/clip.mp4", b"v" * 1000, content_type="video/mp4", delay=1.5)
    faults.add("/page", b"<a href='/clip.mp4'>x</a>", content_type="text/html", delay=1.5)
    result = probe(scenario, faults.url(path))
    assert answer in names(result), result
    assert result["longest"] < 0.5  # the server alone waits 1.5 s


def test_reload_shows_a_running_job_as_running(probe, faults):
    faults.add("/live.bin", random_bytes(6 << 20), rate=50_000)
    jobs = [c[1][0] for c in probe("reload", faults.url("/live.bin"))["calls"] if c[0] == "load_jobs"]
    assert jobs and [j["status"] for j in jobs[0]] == ["running"]
    assert jobs[0][0]["progress"]["downloaded"] > 0
