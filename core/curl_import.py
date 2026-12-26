"""Read a cURL command, for example one copied from a browser."""

import re
import shlex
from types import SimpleNamespace
from urllib.parse import urlparse

# Already how FrostFlow works, or without a meaning for a download
_FLAGS = {"-L", "--location", "--compressed", "-s", "--silent", "-S", "--show-error", "-f", "--fail"}


def parse_headers(values):
    """Turn "Key: Value" strings into a dict. Raises ValueError on a bad one."""
    headers = {}
    for number, item in enumerate(values or [], 1):
        key, sep, val = item.partition(":")
        if not sep or not key.strip() or "\r" in item or "\n" in item:
            # The text may be a login, so do not repeat it
            raise ValueError(f"Header {number} is not in the form 'Key: Value'")
        headers[key.strip()] = val.strip()
    return headers


def parse_proxy(value):
    """curl accepts host:port. The engine needs a scheme and only speaks HTTP proxies."""
    proxy = value if "://" in value else f"http://{value}"
    if urlparse(proxy).scheme.lower() not in ("http", "https"):
        raise ValueError("Only http:// and https:// proxies are supported")
    return proxy


def parse_curl(command):
    """Returns url, headers, output, proxy and the names of ignored options.

    Raises ValueError with a text for the user. It never holds a header value.
    """
    # Line ends of a copied command: \ in a Unix shell, ^ in cmd, ` in PowerShell
    command = re.sub(r"[\\^`]\r?\n", " ", command)
    try:
        parts = shlex.split(command)
    except ValueError as e:
        raise ValueError(f"The command could not be read: {e}") from None
    if parts and parts[0].lower() in ("curl", "curl.exe"):
        parts = parts[1:]

    url, bare, output, proxy, header_args, ignored = None, None, None, None, [], []
    parts = iter(parts)
    for p in parts:
        name, eq, joined = p.partition("=")
        if p.startswith("--") and eq and name != "--":
            value = joined
        elif p in ("-H", "--header", "-b", "--cookie", "-A", "--user-agent", "-e", "--referer",
                   "-x", "--proxy", "-o", "--output", "--url"):
            name, value = p, next(parts, None)
            if value is None:
                raise ValueError(f"{p} needs a value")
        else:
            name, value = p, None
        if name in ("-H", "--header"):
            header_args.append(value)
        elif name in ("-b", "--cookie"):
            header_args.append(f"Cookie: {value}")
        elif name in ("-A", "--user-agent"):
            header_args.append(f"User-Agent: {value}")
        elif name in ("-e", "--referer"):
            header_args.append(f"Referer: {value}")
        elif name in ("-x", "--proxy"):
            proxy = parse_proxy(value)
        elif name in ("-o", "--output"):
            output = value
        elif name in _FLAGS:
            pass
        elif name == "--url" or p.startswith(("http://", "https://")):
            # Two addresses: one may be the value of an option we do not know.
            # Headers may hold a login, so do not guess which one is the target.
            address = value or p
            if url and address != url:
                raise ValueError("The command holds more than one address")
            url = address
        elif p.startswith("-"):
            ignored.append(name if p.startswith("--") else p[:2])
        else:
            bare = bare or p
    url = url or bare
    if not url:
        raise ValueError("No address found in the cURL command")
    if "://" not in url:
        url = "http://" + url  # as curl does
    return SimpleNamespace(url=url, headers=parse_headers(header_args), output=output, proxy=proxy,
                           ignored=ignored)
