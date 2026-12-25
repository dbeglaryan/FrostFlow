"""What main.py sends to the page beside downloads: choices, request numbers, folders."""

import asyncio
import json

import pytest

from core import config, scraper
from core.config import Config


@pytest.mark.parametrize("raw", [b'{"download_dir": "D:/x",}', b"[]", b"\xff\xfe"])
def test_a_settings_file_that_cannot_be_read_is_never_replaced(gui, raw):
    with open(config.CONFIG_PATH, "wb") as f:
        f.write(raw)
    assert gui.main.save_ui_pref("ui_theme", "light") is False
    assert gui.main.save_settings({"auto_retry": True}) == ["config.json"]
    with open(config.CONFIG_PATH, "rb") as f:
        assert f.read() == raw


def test_edits_made_by_hand_while_the_window_is_open_survive(gui):
    hooks = [{"pattern": "*", "command": "mine"}]
    with open(config.CONFIG_PATH, "w") as f:
        json.dump({"post_download_hooks": hooks}, f)
    assert gui.main.save_ui_pref("ui_theme", "light") is True
    assert gui.main.save_settings({"auto_retry": True}) == []
    with open(config.CONFIG_PATH) as f:
        assert json.load(f) == {"post_download_hooks": hooks, "ui_theme": "light", "auto_retry": True}
    assert Config().load().get("ui_theme") == "light"


def test_only_known_choices_are_kept(gui):
    assert gui.main.save_ui_pref("ui_theme", "pink") is False
    assert gui.main.save_ui_pref("download_dir", "system") is False
    gui.configure(ui_theme="pink", ui_sound="bell")
    assert gui.main.get_ui_prefs() == {"ui_theme": "system", "ui_sound": "bell"}


def test_answers_carry_the_number_of_their_request(gui, faults, monkeypatch):
    faults.add("/page", b'<a href="/a.zip">A</a>', content_type="text/html")
    gui.main.scan_website(faults.url("/page"), 7)
    gui.main.crawl_website(faults.url("/page"), 1, 5, 8)
    gui.main.inspect_url(faults.url("/page"), 9)
    gui.main.analyze_html("<p>x</p>", "", 10)
    gui.main.scan_website(faults.url("/missing"), 11)
    gui.wait()
    assert [a[-1] for a in gui.eel.named("scan_results")] == [7]
    assert [a[-1] for a in gui.eel.named("crawl_results")] == [8]
    assert gui.eel.named("inspection_results")[0][1] == 9
    assert gui.eel.named("analysis_results")[0][1] == 10
    (reason, number), = gui.eel.named("scan_error")
    assert number == 11 and "404" in reason

    async def slow(self, *a, **k):
        raise asyncio.TimeoutError()
    monkeypatch.setattr(scraper.WebsiteScanner, "scan", slow)
    gui.main.scan_website(faults.url("/page"), 12)
    gui.wait()
    assert gui.eel.named("scan_error")[-1] == ("The server did not answer in time", 12)


def test_pages_that_fail_are_named(gui, faults):
    faults.add("/good", b'<a href="/a.zip">A</a>', content_type="text/html")
    gui.main.scan_selected_pages([faults.url("/bad"), faults.url("/good")], 1)
    gui.wait()
    assert len(gui.eel.named("scan_results")[0][1]) == 1
    assert "1 of 2 pages" in gui.eel.named("show_error")[0][0] and "/bad" in gui.eel.named("show_error")[0][0]
    gui.main.scan_selected_pages([faults.url("/bad")], 2)
    gui.wait()
    assert gui.eel.named("scan_error")[0][1] == 2


def test_remove_takes_ended_downloads_off_the_list_and_keeps_files(gui, faults, tmp_path):
    faults.add("/a.bin", b"x" * 5000)
    held = faults.add("/b.bin", b"x" * 5000, hold_after=100)
    gui.main.trigger_download(faults.url("/a.bin"))
    gui.wait()
    done = gui.last().id
    gui.main.trigger_download(faults.url("/b.bin"))
    running = gui.last().id
    assert gui.main.remove_download(running) is False
    gui.main.cancel_download(running)
    held.release.set()
    gui.wait()
    assert gui.main.remove_download(done) is True and gui.main.remove_download("nobody") is False
    gui.main.get_jobs()
    assert [j["download_id"] for j in gui.eel.named("load_jobs")[-1][0]] == [running]
    assert (tmp_path / "dl" / "a.bin").read_bytes() == b"x" * 5000


def test_show_in_folder_opens_the_folder_of_the_file(gui, faults, tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr("os.startfile", opened.append, raising=False)
    monkeypatch.setattr("subprocess.Popen", lambda args: opened.append(args[1]))
    gui.configure(auto_categorize=True)
    faults.add("/a.zip", b"x" * 500)
    gui.main.trigger_download(faults.url("/a.zip"))
    gui.wait()
    gui.main.open_folder(gui.last().id)
    gui.main.open_folder()
    assert opened == [str(tmp_path / "dl" / "Archive"), str(tmp_path / "dl")]


def test_about_never_needs_the_internet(gui, monkeypatch):
    monkeypatch.setattr("socket.create_connection", lambda *a, **k: pytest.fail("network"))
    gui.main.get_about_info()
    gui.wait()
    info, = gui.eel.named("show_about")[0]
    assert info["version"] and [name for name, _ in info["facts"]] == ["yt-dlp", "JavaScript", "ffmpeg", "Python", "System"]
