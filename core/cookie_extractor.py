"""
Browser cookie extractor — uses Chrome DevTools Protocol (CDP) for Chromium
browsers and direct SQLite reads for Firefox.

Chrome v127+ uses App-Bound Encryption (v20) that can't be decrypted externally.
CDP sidesteps this entirely: we launch a headless browser instance with the
user's real profile and ask Chrome itself for decrypted cookies via
``Network.getAllCookies``.

Supports Chrome, Edge, Brave (Chromium-based) and Firefox on Windows.
Uses only Python stdlib (no pip dependencies).
"""

import base64
import glob
import hashlib
import json
import logging
import os
import shutil
import socket
import sqlite3
import struct
import subprocess
import tempfile
import time
from urllib.parse import urlparse
from urllib.request import urlopen
from urllib.error import URLError

log = logging.getLogger("omni.cookie_extractor")

# ── Paths ────────────────────────────────────────────────────────────────────

_APPDATA = os.environ.get("APPDATA", "")
_LOCALAPPDATA = os.environ.get("LOCALAPPDATA", "")
_PROGRAMFILES = os.environ.get("PROGRAMFILES", "")
_PROGRAMFILES_X86 = os.environ.get("PROGRAMFILES(X86)", "")

DEFAULT_COOKIES_PATH = os.path.join(
    os.path.expanduser("~"), ".omni-downloader", "cookies.txt"
)

# ── Browser executable paths (Windows) ───────────────────────────────────────

BROWSER_PATHS: dict[str, list[str]] = {
    "chrome": [
        os.path.join(_PROGRAMFILES, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(_PROGRAMFILES_X86, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(_LOCALAPPDATA, "Google", "Chrome", "Application", "chrome.exe"),
    ],
    "edge": [
        os.path.join(_PROGRAMFILES_X86, "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(_PROGRAMFILES, "Microsoft", "Edge", "Application", "msedge.exe"),
    ],
    "brave": [
        os.path.join(_PROGRAMFILES, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
        os.path.join(_PROGRAMFILES_X86, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
        os.path.join(_LOCALAPPDATA, "BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
    ],
}

# ── User data directories ────────────────────────────────────────────────────

USER_DATA_DIRS: dict[str, str] = {
    "chrome": os.path.join(_LOCALAPPDATA, "Google", "Chrome", "User Data"),
    "edge": os.path.join(_LOCALAPPDATA, "Microsoft", "Edge", "User Data"),
    "brave": os.path.join(_LOCALAPPDATA, "BraveSoftware", "Brave-Browser", "User Data"),
}

# ── Process names for running-detection ──────────────────────────────────────

_PROCESS_NAMES: dict[str, str] = {
    "chrome": "chrome.exe",
    "edge": "msedge.exe",
    "brave": "brave.exe",
    "firefox": "firefox.exe",
}

# ── Firefox profile root ─────────────────────────────────────────────────────

_FIREFOX_PROFILE_ROOT = os.path.join(_APPDATA, "Mozilla", "Firefox", "Profiles")


# ── Utility helpers ──────────────────────────────────────────────────────────

def _find_executable(browser_name: str) -> str | None:
    """Return the first existing executable path for *browser_name*, or None."""
    for p in BROWSER_PATHS.get(browser_name, []):
        if os.path.isfile(p):
            return p
    return None


def _is_browser_running(browser_name: str) -> bool:
    """Check if *browser_name* has a running process (Windows only)."""
    proc_name = _PROCESS_NAMES.get(browser_name)
    if not proc_name:
        return False
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {proc_name}"],
            capture_output=True, text=True, timeout=10,
        )
        return proc_name.lower() in result.stdout.lower()
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return False


def _find_free_port() -> int:
    """Return a free TCP port on localhost."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ── Minimal WebSocket client (stdlib only) ───────────────────────────────────

def _ws_connect(host: str, port: int, path: str) -> socket.socket:
    """Open a WebSocket connection and perform the upgrade handshake."""
    sock = socket.create_connection((host, port), timeout=30)

    key = base64.b64encode(os.urandom(16)).decode()
    handshake = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        f"Upgrade: websocket\r\n"
        f"Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        f"Sec-WebSocket-Version: 13\r\n"
        f"\r\n"
    )
    sock.sendall(handshake.encode())

    # Read response headers (we only need to consume them)
    response = b""
    while b"\r\n\r\n" not in response:
        chunk = sock.recv(4096)
        if not chunk:
            raise ConnectionError("WebSocket handshake failed: connection closed")
        response += chunk

    return sock


def _ws_send(sock: socket.socket, message: str) -> None:
    """Send a masked WebSocket text frame."""
    data = message.encode("utf-8")
    frame = bytearray()
    frame.append(0x81)  # FIN + text opcode

    mask_key = os.urandom(4)
    length = len(data)

    if length < 126:
        frame.append(0x80 | length)
    elif length < 65536:
        frame.append(0x80 | 126)
        frame.extend(struct.pack(">H", length))
    else:
        frame.append(0x80 | 127)
        frame.extend(struct.pack(">Q", length))

    frame.extend(mask_key)
    masked = bytearray(b ^ mask_key[i % 4] for i, b in enumerate(data))
    frame.extend(masked)

    sock.sendall(frame)


def _ws_recv(sock: socket.socket) -> str:
    """Receive one complete WebSocket message (handles continuation frames)."""
    data = b""
    while True:
        # Read 2-byte header
        header = b""
        while len(header) < 2:
            chunk = sock.recv(2 - len(header))
            if not chunk:
                break
            header += chunk
        if len(header) < 2:
            break

        fin = header[0] & 0x80
        masked = header[1] & 0x80
        length = header[1] & 0x7F

        if length == 126:
            raw = b""
            while len(raw) < 2:
                raw += sock.recv(2 - len(raw))
            length = struct.unpack(">H", raw)[0]
        elif length == 127:
            raw = b""
            while len(raw) < 8:
                raw += sock.recv(8 - len(raw))
            length = struct.unpack(">Q", raw)[0]

        mask = b""
        if masked:
            while len(mask) < 4:
                mask += sock.recv(4 - len(mask))

        payload = b""
        while len(payload) < length:
            chunk = sock.recv(min(65536, length - len(payload)))
            if not chunk:
                break
            payload += chunk

        if masked:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))

        data += payload

        if fin:
            break

    return data.decode("utf-8", errors="replace")


# ── CDP cookie extraction ────────────────────────────────────────────────────

def _clone_profile_for_cookies(user_data_dir: str) -> str:
    """Clone essential profile files to a temp dir so headless Chrome can read
    cookies without conflicting with the running browser instance.

    Copies: Local State, Default/Network/Cookies, Default/Cookies (legacy).
    The headless browser uses these to decrypt and serve cookies via CDP.
    """
    tmp_dir = tempfile.mkdtemp(prefix="omni_profile_")
    default_dir = os.path.join(tmp_dir, "Default")
    network_dir = os.path.join(default_dir, "Network")
    os.makedirs(network_dir, exist_ok=True)

    src_default = os.path.join(user_data_dir, "Default")

    # Copy Local State (contains the DPAPI-encrypted AES key)
    local_state = os.path.join(user_data_dir, "Local State")
    if os.path.isfile(local_state):
        _copy_locked_file(local_state, os.path.join(tmp_dir, "Local State"))

    # Copy Cookies DB (new location: Default/Network/Cookies)
    for cookies_file in ["Cookies", "Cookies-journal"]:
        src = os.path.join(src_default, "Network", cookies_file)
        if os.path.isfile(src):
            _copy_locked_file(src, os.path.join(network_dir, cookies_file))

    # Copy legacy Cookies location (Default/Cookies)
    for cookies_file in ["Cookies", "Cookies-journal"]:
        src = os.path.join(src_default, cookies_file)
        if os.path.isfile(src):
            _copy_locked_file(src, os.path.join(default_dir, cookies_file))

    log.debug("Cloned profile to %s", tmp_dir)
    return tmp_dir


def _extract_via_cdp(
    browser_name: str,
    executable: str,
    user_data_dir: str,
    domains: list[str] | None = None,
) -> list[str]:
    """Launch a headless Chromium browser and extract cookies via CDP.

    Uses ``Network.getAllCookies`` over WebSocket — Chrome decrypts cookies
    internally so App-Bound Encryption (v20) is not a problem.

    If the browser's profile is locked (browser already running), we clone
    the essential cookie files to a temp directory and launch against that.
    """
    port = _find_free_port()

    # Clone the profile so we don't conflict with the running browser
    cloned_dir = _clone_profile_for_cookies(user_data_dir)

    cmd = [
        executable,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={cloned_dir}",
        "--profile-directory=Default",
        "--headless=new",
        "--disable-gpu",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-background-networking",
        "--disable-sync",
        "--disable-translate",
        "--mute-audio",
        "--no-sandbox",
        "about:blank",
    ]

    proc: subprocess.Popen | None = None
    sock: socket.socket | None = None
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

        # Wait for the debug server to become available (up to 15 s)
        ws_url: str | None = None
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                resp = urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2)
                info = json.loads(resp.read())
                ws_url = info.get("webSocketDebuggerUrl")
                if ws_url:
                    break
            except (URLError, OSError, json.JSONDecodeError):
                pass
            # Check if process died
            if proc.poll() is not None:
                stderr_out = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
                log.warning("Headless %s exited early (rc=%s): %s", browser_name, proc.returncode, stderr_out[:500])
                return []
            time.sleep(0.5)

        if not ws_url:
            log.warning("Could not connect to headless %s CDP on port %d", browser_name, port)
            return []

        # Parse ws://host:port/path
        parsed = urlparse(ws_url)
        ws_host = parsed.hostname or "127.0.0.1"
        ws_port = parsed.port or port
        ws_path = parsed.path or "/"

        sock = _ws_connect(ws_host, ws_port, ws_path)
        _ws_send(sock, json.dumps({"id": 1, "method": "Network.getAllCookies"}))
        raw_response = _ws_recv(sock)

        response_data = json.loads(raw_response)
        cookies = response_data.get("result", {}).get("cookies", [])

        lines: list[str] = []
        for c in cookies:
            domain = c.get("domain", "")
            if domains and not _domain_matches(domain, domains):
                continue
            name = c.get("name", "")
            value = c.get("value", "")
            if not value:
                continue
            path = c.get("path", "/")
            expires = int(c.get("expires", 0))
            # CDP returns -1 for session cookies
            if expires < 0:
                expires = 0
            secure = c.get("secure", False)
            httponly = c.get("httpOnly", False)
            lines.append(_format_cookie_line(domain, name, value, path, expires, secure, httponly))

        log.info("Extracted %d cookies from %s via CDP", len(lines), browser_name)
        return lines

    except Exception as exc:
        log.warning("CDP extraction from %s failed: %s", browser_name, exc)
        return []

    finally:
        if sock:
            try:
                sock.close()
            except OSError:
                pass
        if proc:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=3)
                except Exception:
                    pass
        # Clean up cloned profile
        try:
            shutil.rmtree(cloned_dir, ignore_errors=True)
        except Exception:
            pass


# ── Firefox helpers ──────────────────────────────────────────────────────────

def _copy_locked_file(src: str, dst: str) -> bool:
    """Copy a file that may be locked by another process."""
    # Strategy 1: plain copy
    try:
        shutil.copy2(src, dst)
        return True
    except (OSError, PermissionError):
        pass

    # Strategy 2: raw read
    try:
        with open(src, "rb") as f:
            data = f.read()
        with open(dst, "wb") as f:
            f.write(data)
        return True
    except (OSError, PermissionError):
        pass

    # Strategy 3: robocopy (Windows — bypasses most file locks)
    if os.name == "nt":
        try:
            src_dir = os.path.dirname(src)
            src_name = os.path.basename(src)
            dst_dir = os.path.dirname(dst)
            subprocess.run(
                ["robocopy", src_dir, dst_dir, src_name, "/B", "/IS", "/NJH", "/NJS", "/NP"],
                capture_output=True, timeout=10,
            )
            copied = os.path.join(dst_dir, src_name)
            if os.path.isfile(copied):
                if copied != dst:
                    shutil.move(copied, dst)
                return True
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            pass

    # Strategy 4: Windows copy command
    if os.name == "nt":
        try:
            subprocess.run(
                ["cmd", "/c", "copy", "/Y", src, dst],
                capture_output=True, timeout=10,
            )
            if os.path.isfile(dst) and os.path.getsize(dst) > 0:
                return True
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            pass

    return False


def _find_firefox_cookie_db() -> str | None:
    """Return path to the default Firefox cookies.sqlite, or None."""
    pattern = os.path.join(_FIREFOX_PROFILE_ROOT, "*.default*", "cookies.sqlite")
    matches = glob.glob(pattern)
    if matches:
        matches.sort(key=os.path.getmtime, reverse=True)
        return matches[0]
    return None


def _extract_firefox(domains: list[str] | None = None) -> list[str]:
    """Extract cookies from Firefox's unencrypted cookies.sqlite."""
    db_path = _find_firefox_cookie_db()
    if not db_path:
        log.debug("Firefox cookie DB not found")
        return []

    tmp_fd, tmp_path = tempfile.mkstemp(suffix=".db", prefix="omni_firefox_")
    os.close(tmp_fd)
    if not _copy_locked_file(db_path, tmp_path):
        log.warning("Failed to copy Firefox cookie DB (file locked)")
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        return []

    lines: list[str] = []
    try:
        conn = sqlite3.connect(tmp_path)
        cursor = conn.execute(
            "SELECT host, name, value, path, expiry, isSecure, isHttpOnly "
            "FROM moz_cookies"
        )
        for host, name, value, path, expiry, is_secure, is_httponly in cursor:
            if domains and not _domain_matches(host, domains):
                continue
            if not value:
                continue
            lines.append(
                _format_cookie_line(
                    host, name, value, path, expiry or 0,
                    bool(is_secure), bool(is_httponly),
                )
            )
        conn.close()
        log.info("Extracted %d cookies from Firefox", len(lines))
    except sqlite3.Error as exc:
        log.warning("Failed to read Firefox cookie DB: %s", exc)
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass

    return lines


# ── Netscape cookie formatting ───────────────────────────────────────────────

def _format_cookie_line(
    domain: str,
    name: str,
    value: str,
    path: str,
    expires: int,
    is_secure: bool,
    is_httponly: bool,
) -> str:
    """Format a single cookie as a Netscape cookies.txt line."""
    prefix = "#HttpOnly_" if is_httponly else ""
    domain_flag = "TRUE" if domain.startswith(".") else "FALSE"
    secure_flag = "TRUE" if is_secure else "FALSE"
    return f"{prefix}{domain}\t{domain_flag}\t{path}\t{secure_flag}\t{expires}\t{name}\t{value}"


def _domain_matches(cookie_domain: str, filter_domains: list[str]) -> bool:
    """Check if a cookie domain matches any of the filter domains."""
    cookie_domain = cookie_domain.lstrip(".")
    for d in filter_domains:
        d = d.lstrip(".")
        if cookie_domain == d or cookie_domain.endswith("." + d):
            return True
    return False


# ── Public API ───────────────────────────────────────────────────────────────

def get_available_browsers() -> list[dict]:
    """
    Return a list of detected browsers with accessibility info.

    Each entry: ``{"name": str, "executable": str | None,
    "user_data_dir": str | None, "accessible": bool}``
    """
    browsers: list[dict] = []

    for name in ("chrome", "edge", "brave"):
        exe = _find_executable(name)
        udd = USER_DATA_DIRS.get(name)
        accessible = exe is not None and udd is not None and os.path.isdir(udd)
        browsers.append({
            "name": name,
            "executable": exe,
            "user_data_dir": udd,
            "accessible": accessible,
        })

    ff_path = _find_firefox_cookie_db()
    browsers.append({
        "name": "firefox",
        "executable": None,
        "user_data_dir": None,
        "path": ff_path or os.path.join(_FIREFOX_PROFILE_ROOT, "*.default*", "cookies.sqlite"),
        "accessible": ff_path is not None and os.path.isfile(ff_path),
    })

    return browsers


def extract_cookies(
    browser: str | None = None,
    domains: list[str] | None = None,
    output_path: str | None = None,
) -> str:
    """
    Extract cookies from installed browsers and save as Netscape cookies.txt.

    For Chromium browsers (Chrome, Edge, Brave) this uses Chrome DevTools
    Protocol — the browser itself decrypts cookies, so App-Bound Encryption
    (v20) is fully supported.

    For Firefox, cookies are read directly from the unencrypted SQLite DB.

    Args:
        browser:     Restrict to a single browser name (chrome, edge, brave,
                     firefox).  ``None`` = try all, preferring a Chromium
                     browser that is **not** currently running.
        domains:     Only keep cookies whose domain matches one of these
                     (e.g. ``["youtube.com", "instagram.com"]``).  ``None`` = all.
        output_path: Destination file.  Defaults to ``~/.omni-downloader/cookies.txt``.

    Returns:
        Absolute path to the written cookies.txt file.

    Raises:
        RuntimeError: If no cookies could be extracted from any browser.
    """
    output_path = output_path or DEFAULT_COOKIES_PATH
    all_lines: list[str] = []

    chromium_names = ("chrome", "edge", "brave")

    if browser:
        browser = browser.lower()
        if browser in chromium_names:
            exe = _find_executable(browser)
            udd = USER_DATA_DIRS.get(browser)
            if exe and udd and os.path.isdir(udd):
                if _is_browser_running(browser):
                    # Try to find an alternative Chromium browser that isn't running
                    log.info("%s is running — looking for an idle Chromium browser", browser)
                    found_alt = False
                    for alt in chromium_names:
                        if alt == browser:
                            continue
                        alt_exe = _find_executable(alt)
                        alt_udd = USER_DATA_DIRS.get(alt)
                        if alt_exe and alt_udd and os.path.isdir(alt_udd) and not _is_browser_running(alt):
                            log.info("Using idle %s instead of running %s", alt, browser)
                            all_lines.extend(_extract_via_cdp(alt, alt_exe, alt_udd, domains))
                            found_alt = True
                            break
                    if not found_alt:
                        # No idle alternative; try the requested browser anyway
                        log.info("No idle alternative found — attempting CDP on running %s", browser)
                        all_lines.extend(_extract_via_cdp(browser, exe, udd, domains))
                else:
                    all_lines.extend(_extract_via_cdp(browser, exe, udd, domains))
            else:
                log.warning("%s executable or user-data-dir not found", browser)
        elif browser == "firefox":
            all_lines.extend(_extract_firefox(domains))
        else:
            raise ValueError(
                f"Unknown browser '{browser}'. "
                f"Supported: chrome, edge, brave, firefox"
            )
    else:
        # Auto-detect: prefer an idle Chromium browser, then try running ones,
        # and always include Firefox.
        idle: list[tuple[str, str, str]] = []
        running: list[tuple[str, str, str]] = []

        for name in chromium_names:
            exe = _find_executable(name)
            udd = USER_DATA_DIRS.get(name)
            if exe and udd and os.path.isdir(udd):
                if _is_browser_running(name):
                    running.append((name, exe, udd))
                else:
                    idle.append((name, exe, udd))

        # Try idle browsers first (they can safely open the profile)
        extracted_from_chromium = False
        for name, exe, udd in idle:
            lines = _extract_via_cdp(name, exe, udd, domains)
            if lines:
                all_lines.extend(lines)
                extracted_from_chromium = True
                break  # one successful Chromium extraction is enough

        # If no idle browser worked, try a running one
        if not extracted_from_chromium:
            for name, exe, udd in running:
                lines = _extract_via_cdp(name, exe, udd, domains)
                if lines:
                    all_lines.extend(lines)
                    break

        # Always try Firefox too (it's non-exclusive)
        all_lines.extend(_extract_firefox(domains))

    if not all_lines:
        raise RuntimeError(
            "No cookies extracted. Ensure at least one supported browser is "
            "installed and has cookies stored. For Chromium browsers, the "
            "browser must not have its profile locked by another instance."
        )

    # Deduplicate (same domain+name+path → keep last occurrence)
    seen: dict[tuple[str, str, str], str] = {}
    for line in all_lines:
        if line.startswith("#HttpOnly_"):
            parts = line[len("#HttpOnly_"):].split("\t")
        else:
            parts = line.split("\t")
        if len(parts) >= 7:
            key = (parts[0], parts[5], parts[2])  # domain, name, path
            seen[key] = line
    deduped = list(seen.values())

    # Write
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("# Netscape HTTP Cookie File\n")
        f.write("# Generated by omni-downloader cookie_extractor\n")
        f.write(f"# {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write("#\n")
        for line in deduped:
            f.write(line + "\n")

    log.info(
        "Saved %d cookies to %s (from %d raw entries)",
        len(deduped), output_path, len(all_lines),
    )
    return os.path.abspath(output_path)


def extract_cookies_for_site(url: str, output_path: str | None = None) -> str:
    """
    Convenience wrapper: extract cookies relevant to a URL's domain.

    Parses the domain from *url*, extracts matching cookies from all browsers,
    and writes them to *output_path* (or the default location).

    Returns:
        Absolute path to the written cookies.txt file.
    """
    parsed = urlparse(url)
    hostname = parsed.hostname
    if not hostname:
        raise ValueError(f"Cannot parse domain from URL: {url}")

    base_domain = hostname.lower()
    if base_domain.startswith("www."):
        base_domain = base_domain[4:]

    log.info("Extracting cookies for domain: %s", base_domain)
    return extract_cookies(domains=[base_domain], output_path=output_path)
