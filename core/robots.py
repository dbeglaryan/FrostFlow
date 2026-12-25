"""robots.txt rules, following RFC 9309.

The standard library parser is not used: up to at least Python 3.14.3 it has no
`*` / `$` support and takes the first matching rule instead of the longest one.
"""

import re
from urllib.parse import quote, urlsplit

PRODUCT_TOKEN = "frostflow"
MAX_ROBOTS_BYTES = 512 * 1024
MAX_CRAWL_DELAY = 5.0

_UNRESERVED = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
)


def _norm(path):
    """Give equal paths equal text: /%7Ea and /~a, /é and /%C3%A9."""
    path = quote(path, safe="%/:?#[]@!$&'()*+,;=~", errors="replace")

    def fix(match):
        char = chr(int(match.group(1), 16))
        return char if char in _UNRESERVED else match.group(0).upper()

    return re.sub(r"%([0-9a-fA-F]{2})", fix, path)


def _matches(pattern, target):
    """Match a rule. Linear time, so a hostile robots.txt cannot stall us."""
    anchored = pattern.endswith("$")
    first, *rest = (pattern[:-1] if anchored else pattern).split("*")
    if not target.startswith(first):
        return False
    pos = len(first)
    if not rest:
        return not anchored or pos == len(target)
    for part in rest[:-1]:
        pos = target.find(part, pos)
        if pos < 0:
            return False
        pos += len(part)
    last = rest[-1]
    if anchored:
        return target.endswith(last) and len(target) - len(last) >= pos
    return target.find(last, pos) >= 0


class RobotsRules:
    """The rules that apply to one product token."""

    def __init__(self, text="", token=PRODUCT_TOKEN):
        self.rules = []          # (pattern, allowed)
        self.crawl_delay = 0.0
        groups = {}              # agent -> [(field, value)]
        agents, in_rules = [], True
        for line in text.splitlines():
            field, sep, value = line.split("#", 1)[0].partition(":")
            if not sep:
                continue
            field, value = field.strip().lower(), value.strip()
            if field == "user-agent":
                if in_rules:     # a rule came before, so this starts a new group
                    agents, in_rules = [], False
                agent = value.split("/", 1)[0].strip().lower()   # "FrostFlow/3.0" names us too
                agents.append(agent)
                groups.setdefault(agent, [])
            elif field in ("allow", "disallow", "crawl-delay"):
                in_rules = True
                for agent in agents:
                    groups[agent].append((field, value))

        for field, value in groups.get(token, groups.get("*", [])):
            if field == "crawl-delay":
                try:
                    delay = float(value)
                except ValueError:
                    continue
                if delay > 0:    # also false for nan
                    self.crawl_delay = min(delay, MAX_CRAWL_DELAY)
            elif value:          # an empty Disallow means "nothing is blocked"
                self.rules.append((_norm(value), field == "allow"))

    def allowed(self, url):
        """The longest matching rule wins. Allow wins a tie."""
        parts = urlsplit(url)
        target = _norm((parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
        best = max(
            ((len(p), ok) for p, ok in self.rules if _matches(p, target)),
            default=(0, True),
        )
        return best[1]
