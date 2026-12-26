"""Reading a cURL command."""

import pytest

from core.curl_import import parse_curl


def test_a_command_copied_from_a_browser():
    got = parse_curl("curl 'https://x.test/f.zip?a=1' \\\n  -H 'Accept: */*' \\\n  -H 'Authorization: Bearer T' "
                     "-b 'sid=1; b=2' --compressed -A Mine/1 -o out.zip")
    assert got.url == "https://x.test/f.zip?a=1" and got.output == "out.zip" and not got.ignored
    assert got.headers == {"Accept": "*/*", "Authorization": "Bearer T", "Cookie": "sid=1; b=2", "User-Agent": "Mine/1"}


def test_the_value_of_an_option_is_never_taken_for_the_address():
    got = parse_curl("curl -x http://proxy.test:81 -H 'Authorization: T' https://x.test/f")
    assert (got.url, got.proxy) == ("https://x.test/f", "http://proxy.test:81")
    assert parse_curl("curl --proxy=p.test:81 x.test/f").proxy == "http://p.test:81"


@pytest.mark.parametrize("command", [
    "curl --doh-url http://a.test/ -H 'Authorization: SECRET' http://b.test/f",
    "curl -H 'Authorization: SECRET'", "curl http://x.test/ -H", "curl 'http://x.test/", "curl -H SECRET http://x.test/",
    "curl -x socks5://p.test:1 http://x.test/", "",
])
def test_a_command_that_is_not_clear_is_refused(command):
    with pytest.raises(ValueError) as problem:
        parse_curl(command)
    assert "SECRET" not in str(problem.value)


def test_ignored_options_are_named_without_their_values():
    got = parse_curl("curl http://x.test/f --max-time=SECRET -XPOST --data-raw=SECRET")
    assert got.ignored == ["--max-time", "-X", "--data-raw"]


def test_an_address_without_a_scheme():
    assert parse_curl("curl x.test/f").url == "http://x.test/f"


def test_window_import_sends_the_headers(gui, faults, tmp_path):
    faults.add("/a.bin", b"x" * 5000, cookie="sid=1")
    gui.main.import_curl(f"curl -b sid=1 -o ../../mine.bin {faults.url('/a.bin')}")
    gui.wait()
    assert (tmp_path / "dl" / "mine.bin").read_bytes() == b"x" * 5000
    gui.main.import_curl("curl http://a.test/ http://b.test/")
    assert "more than one address" in gui.eel.named("show_error")[0][0]
