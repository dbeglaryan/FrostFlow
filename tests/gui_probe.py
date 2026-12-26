"""Run main.py on a real Eel event loop with a fake page, then print what happened.

Used by test_gui_loop.py in a child process, because other tests replace the eel module.
Usage: gui_probe.py SCENARIO URL   (HOME must point at an empty folder)
"""

import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)
sys.path.insert(0, ROOT)

import eel  # noqa: E402
import main  # noqa: E402

scenario, url = sys.argv[1:3]
calls, longest = [], [0.0]


class Page:
    def send(self, text):
        msg = json.loads(text)
        if "call" in msg:
            calls.append((msg["name"], msg["args"]))
            eel._process_message({"return": msg["call"], "status": "ok", "value": None}, self)


def heartbeat():
    last = time.monotonic()
    while True:
        eel.sleep(0.02)
        now = time.monotonic()
        longest[0] = max(longest[0], now - last)
        last = now


def wait(*names):
    end = time.monotonic() + 25
    while time.monotonic() < end and not any(n in names for n, _ in calls):
        eel.sleep(0.05)
    eel.sleep(0.2)


for name in eel._js_functions:
    eel._import_js_function(name)
eel._websockets = [("index.html", Page())]
main._start_background()
eel.spawn(heartbeat)
import yt_dlp  # noqa: E402,F401  loading it is slow once and not what is measured
eel.sleep(0.2)
longest[0] = 0

if scenario == "cancel":
    main.trigger_download(url)
    eel.sleep(1.5)
    main.cancel_download(main.service().jobs()[0].id)
    wait("download_cancelled", "download_completed")
elif scenario == "lookup":
    main.is_video_site = lambda u: True
    main.trigger_download(url)
    wait("show_format_picker", "show_error")
elif scenario == "scan":
    main.scan_website(url)
    wait("scan_results", "scan_error")
elif scenario == "video":
    main.social_download_video(url)
    wait("download_completed", "download_error")
elif scenario == "reload":
    main.trigger_download(url)
    eel.sleep(1.5)
    calls.clear()
    main.get_jobs()
    eel.sleep(0.5)

print(json.dumps({"calls": [c for c in calls if c[0] != "update_progress"], "longest": longest[0]}), flush=True)
os._exit(0)
