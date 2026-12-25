"""The real page in a real browser, with a recorder in place of Python. Used by test_page.py and
scripts/readme_pictures.py. Needs `pip install playwright` and Chrome, Edge or Chromium."""

import os
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"

# eel.name(1, 2) is kept in window.calls. eel.name()() answers with window.answers[name].
EEL = """
window.calls = [];
window.answers = { get_ui_prefs: %s, save_ui_pref: true, save_settings: [], remove_download: true, schedule_download: null };
window.eel = new Proxy({ expose() {} }, { get: (own, name) => own[name] || ((...args) => {
    window.calls.push([name, ...args]);
    return (done) => done ? done(window.answers[name]) : Promise.resolve(window.answers[name]);
}) });
"""


class _Files(SimpleHTTPRequestHandler):
    prefs = "{}"

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path != "/eel.js":
            return super().do_GET()
        body = (EEL % self.server.prefs).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/javascript")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _Server(ThreadingHTTPServer):
    request_queue_size = 128  # with the usual 5, Windows refuses a connection when a page asks for many files at once


class PageServer:
    def __enter__(self):
        self.http = _Server(("127.0.0.1", 0), partial(_Files, directory=str(WEB)))
        self.http.prefs = "{}"
        self.base = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.http.shutdown()
        self.http.server_close()


def launch(playwright, **options):
    """The first browser that starts: FROSTFLOW_BROWSER (a path), Chrome, Edge, or Playwright's own."""
    path = os.environ.get("FROSTFLOW_BROWSER")
    problem = None
    for how in [{"executable_path": path}] if path else [{"channel": "chrome"}, {"channel": "msedge"}, {}]:
        try:
            return playwright.chromium.launch(**how, **options)
        except Exception as e:
            problem = problem or e
    raise problem


def job(id, name, status, url="https://files.example.org/", size=0, done=0, speed=0, eta=0, **more):
    """A row for load_jobs, as main.get_jobs sends it."""
    percent = done * 100 / size if size else 0
    return {"download_id": id, "title": name, "url": url + name, "status": status, "size": size, "can_pause": True,
            "progress": {"download_id": id, "percent": percent, "downloaded": done, "file_size": size, "speed": speed,
                         "speed_formatted": "", "eta": eta} if done or speed else {},
            "error": None, "error_kind": None, "filename": name if status == "completed" else None,
            "hash": "a" * 64 if status == "completed" else None, "ended_at": None, **more}
