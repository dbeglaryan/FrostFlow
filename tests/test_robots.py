"""robots.txt rules (RFC 9309)."""

import time

import pytest

from core.robots import MAX_CRAWL_DELAY, RobotsRules


def allowed(text, *paths):
    rules = RobotsRules(text)
    return [rules.allowed("http://x.test" + p) for p in paths]


def test_rules_for_other_bots_do_not_apply():
    text = "User-agent: *\nDisallow: /admin\n\nUser-agent: GPTBot\nDisallow: /\n"
    assert allowed(text, "/", "/a", "/admin/x") == [True, True, False]


def test_only_other_bots_named():
    assert allowed("User-agent: GPTBot\nDisallow: /\n", "/") == [True]


def test_consecutive_agents_are_one_group():
    text = "User-agent: *\nUser-agent: Googlebot\nDisallow: /shop\n"
    assert allowed(text, "/shop", "/") == [False, True]


def test_own_token_replaces_the_star_group():
    text = "User-agent: *\nDisallow: /\n\nUser-agent: FrostFlow\nDisallow: /private\n"
    assert allowed(text, "/", "/private") == [True, False]


def test_two_groups_for_one_agent_are_joined():
    text = "User-agent: *\nDisallow: /a\nUser-agent: x\nDisallow: /b\nUser-agent: *\nDisallow: /c\n"
    assert allowed(text, "/a", "/b", "/c") == [False, True, False]


def test_longest_match_wins_and_allow_wins_a_tie():
    text = "User-agent: *\nDisallow: /docs/\nAllow: /docs/public/\nDisallow: /t\nAllow: /t\n"
    assert allowed(text, "/docs/a", "/docs/public/x", "/t") == [False, True, True]


@pytest.mark.parametrize("rule,path,ok", [
    ("/*?sort=", "/l?sort=1", False),
    ("/*?sort=", "/l?page=1", True),
    ("/private*", "/privatestuff", False),
    ("/*.pdf$", "/a/b.pdf", False),
    ("/*.pdf$", "/a/b.pdf?x=1", True),
    ("/a$", "/a", False),
    ("/a$", "/ab", True),
    ("/a*b$", "/ab", False),
    ("/ab*b$", "/ab", True),
    ("*", "/anything", False),
    ("/%7Ejoe", "/~joe/x", False),
    ("/caf\u00e9", "/caf%C3%A9", False),
    ("", "/x", True),
])
def test_patterns(rule, path, ok):
    assert allowed(f"User-agent: *\nDisallow: {rule}\n", path) == [ok]


def test_comments_case_and_junk():
    text = "\ufeffjunk\n# c\nUSER-AGENT : *  # all\nDISALLOW : /x # no\nSitemap: http://x.test/s.xml\n"
    assert allowed(text, "/x", "/y") == [False, True]


@pytest.mark.parametrize("value,delay", [("2", 2.0), ("900", MAX_CRAWL_DELAY), ("nan", 0), ("-1", 0), ("x", 0)])
def test_crawl_delay(value, delay):
    assert RobotsRules(f"User-agent: *\nCrawl-delay: {value}\n").crawl_delay == delay


def test_hostile_pattern_is_fast():
    rules = RobotsRules("User-agent: *\nDisallow: /" + "*a" * 5000 + "b\n")
    start = time.perf_counter()
    assert rules.allowed("http://x.test/" + "a" * 20000)
    assert time.perf_counter() - start < 1


def test_a_version_after_the_name_still_names_us():
    assert not RobotsRules("User-agent: FrostFlow/3.0\nDisallow: /p\n").allowed("http://x.test/p")
