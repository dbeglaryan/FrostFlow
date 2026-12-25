"""The app window's download path, with a recording stub in place of eel."""

import asyncio
import json

from tests.conftest import wait_for
from tests.fault_server import random_bytes

MB = 1 << 20
BODY = random_bytes(MB)


def test_direct_download_reports_done_and_calls_the_webhook_once(gui, faults, tmp_path):
    faults.add("/a.bin", BODY)
    gui.configure(webhook_url=faults.url("/hook"))
    gui.main.trigger_download(faults.url("/a.bin"))
    gui.eel.wait()
    (_, name, sha), = gui.eel.named("download_completed")
    assert name == "a.bin" and len(sha) == 64
    assert (tmp_path / "dl" / "a.bin").read_bytes() == BODY
    wait_for(lambda: faults.posts("/hook"), what="the webhook")
    post, = faults.posts("/hook")
    payload = json.loads(post.body)
    assert payload["url"] == faults.url("/a.bin") and payload["hash"] == sha


def test_cancelled_while_running_is_not_reported_as_done(gui, faults):
    gui.configure(webhook_url=faults.url("/hook"))
    res = faults.add("/a.bin", BODY, hold_after=1000)
    gui.main.trigger_download(faults.url("/a.bin"))
    wait_for(lambda: faults.data_requests("/a.bin"), what="the download")
    gui.main.cancel_download(gui.eel.named("add_download_card")[0][0])
    res.release.set()
    gui.eel.wait()
    assert gui.eel.named("download_completed") == []
    assert faults.posts("/hook") == []


def test_failed_download_is_reported(gui, faults):
    gui.main.trigger_download(faults.url("/missing.bin"))
    gui.eel.wait()
    assert "404" in gui.eel.named("download_error")[0][1]


def test_only_403_counts_as_forbidden(gui):
    for text in ("HTTP Error 403", "403 Forbidden", "unable to download video data: x"):
        assert gui.main._is_forbidden_error(text)
    assert not gui.main._is_forbidden_error("HTTP Error 404: Not Found")


def test_retry_with_other_clients_keeps_the_original_options(gui):
    before = {"http_chunk_size": 1, "extractor_args": {"youtube": {"lang": ["en"]}}}
    after = gui.main._with_player_clients(before, ["tv"])
    assert after["extractor_args"]["youtube"] == {"lang": ["en"], "player_client": ["tv"]}
    assert "http_chunk_size" not in after
    assert before == {"http_chunk_size": 1, "extractor_args": {"youtube": {"lang": ["en"]}}}


def start(gui, url):
    """Start a direct download the way the window does. Returns its id."""
    gui.main.trigger_download(url)
    return gui.eel.named("add_download_card")[-1][0]


def files(folder):
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


def row(gui, dl_id):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(gui.main.StateManager().get_download(dl_id))
    finally:
        loop.close()


def test_sorted_file_never_replaces_one_and_its_new_path_is_known(gui, faults, tmp_path):
    gui.configure(auto_categorize=True, webhook_url=faults.url("/hook"))
    (tmp_path / "dl" / "Document").mkdir()
    (tmp_path / "dl" / "Document" / "report.pdf").write_bytes(b"mine")
    faults.add("/report.pdf", BODY)
    dl_id = start(gui, faults.url("/report.pdf"))
    gui.eel.wait()
    assert files(tmp_path / "dl") == ["Document/report (1).pdf", "Document/report.pdf"]
    assert (tmp_path / "dl" / "Document" / "report.pdf").read_bytes() == b"mine"
    final = tmp_path / "dl" / "Document" / "report (1).pdf"
    assert final.read_bytes() == BODY
    assert row(gui, dl_id)["filepath"] == str(final)
    wait_for(lambda: faults.posts("/hook"), what="the webhook")
    assert json.loads(faults.posts("/hook")[0].body)["filename"] == "report (1).pdf"


def test_pause_then_quick_resume_gives_one_good_file(gui, faults, tmp_path):
    res = faults.add("/a.bin", BODY, rate=MB // 4)
    dl_id = start(gui, faults.url("/a.bin"))
    wait_for(lambda: res.sent > MB // 4, what="some data")
    gui.main.pause_download(dl_id)
    res.rate = 0
    gui.main.resume_download(dl_id)  # the first run may still be closing its file
    gui.eel.wait()
    assert files(tmp_path / "dl") == ["a.bin"]
    assert (tmp_path / "dl" / "a.bin").read_bytes() == BODY
    assert len(gui.eel.named("download_completed")) == 1
    assert row(gui, dl_id)["status"] == "completed"


def test_cancel_after_pause_leaves_nothing(gui, faults, tmp_path):
    res = faults.add("/a.bin", BODY, rate=MB // 4)
    dl_id = start(gui, faults.url("/a.bin"))
    wait_for(lambda: res.sent > MB // 4, what="some data")
    gui.main.pause_download(dl_id)
    gui.eel.wait()
    assert files(tmp_path / "dl") == ["a.bin.frostflow.part"]
    gui.main.cancel_download(dl_id)
    assert files(tmp_path / "dl") == []
    assert row(gui, dl_id) is None


def test_web_page_in_place_of_a_file_can_be_saved_anyway(gui, faults, tmp_path):
    faults.add("/setup.exe", b"<html>sign in</html>", content_type="text/html")
    url = faults.url("/setup.exe")
    gui.configure(auto_retry=True)  # retrying cannot help here
    gui.main.trigger_download(url)
    gui.eel.wait()
    (_, message, kind), = gui.eel.named("download_error")
    assert "web page" in message and kind == "web_page"
    assert files(tmp_path / "dl") == []
    gui.main.trigger_download(url, None, True)
    gui.eel.wait()
    assert len(gui.eel.named("download_completed")) == 1
