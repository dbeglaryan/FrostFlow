"""The app window's download path, with a recording stub in place of eel."""

from tests.fault_server import random_bytes

MB = 1 << 20
BODY = random_bytes(MB)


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
