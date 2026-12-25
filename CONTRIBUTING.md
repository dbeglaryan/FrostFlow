# Contributing to FrostFlow

Thank you for helping. For a larger change, open an issue first, so that nobody works for nothing.

## Set up

You need Python 3.11 or newer, Git, and Chrome or Edge. ffmpeg is needed for some tests of videos, which are skipped without it. Node is needed only to check the copy of the look in `web/frost`.

```bash
git clone https://github.com/dbeglaryan/frostflow.git
cd frostflow
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
python main.py                   # the window
frostflow version                # the command line
```

## Where things are

| Place | What it holds |
|---|---|
| `main.py` | The window: what the page may ask for, and what it is told |
| `omni_dl.py`, `core/api.py` | The command line and the local server |
| `core/jobs.py` | The queue. Every download, video and conversion is a job here |
| `core/engine.py` | Downloads one file over several connections |
| `core/media.py`, `core/runners.py` | Videos through yt-dlp, and ffmpeg |
| `core/scraper.py`, `core/html_analyzer.py` | Finding files and pages |
| `core/config.py`, `core/state_manager.py` | Settings, and the database |
| `web/` | The page. `base.js` has the helpers, the other scripts are named after what they do |
| `web/frost/` | A copy of the shared look. Do not edit it |

## Test

```bash
python -m pytest
ruff check .
node web/frost/build.mjs --check && node --test web/frost/test.mjs
```

- Tests download from `tests/fault_server.py`, a local server that drops, refuses, lies and changes files. Never contact a real site. `python tests/fault_server.py` starts it, to try the window by hand.
- `tests/test_page.py` opens the real page in Chrome or Edge with a recorder in place of Python. Set `FROSTFLOW_BROWSER` to the path of another browser. Without a browser these tests are skipped, except in the checks on GitHub.
- After a change to the download engine, also run `python tests/kill_stress.py 50`. It kills running downloads at random moments and checks every finished file.
- A test must fail without your change.

## Rules for the code

- Nothing in the page may come from the internet. The page has a policy that blocks it.
- Text from outside goes into the page as text (`h()` in `base.js`), never as HTML.
- Python may talk to the page only through `ui.name(...)`, and the page to Python only through functions with `@eel.expose`. `tests/test_contracts.py` checks that both sides exist.
- Work that takes time belongs in a job or a thread. The loop of the window must never wait.
- A new setting goes into `DEFAULT_CONFIG` and must be read somewhere. If the window may change it, add it to `WINDOW_SETTINGS` with a check.
- Use the parts and values of `web/frost`. Own classes start with `flow-` and stand in `web/app.css`.
- Plain, short words in the window. Say what happened and what to do.

## Build

```bash
pip install -e ".[build]"
python scripts/build_app.py             # Windows: dist/FrostFlow and a zip of it
dist/FrostFlow/FrostFlow.exe --check    # starts, reads its own page and ends with 0
python -m build                         # the Python package (pip install build)
python scripts/readme_pictures.py       # the pictures in docs/images
```

## Release

1. Set the version in `core/version.py`, the only place that has it, and the date in `CHANGELOG.md`.
2. Merge, and wait until the checks on `main` are green.
3. Tag it `v` and the version, and push the tag. The checks compare both.
4. Make a draft release with the files from the `package` and `windows` jobs. Unpack the zip on a clean Windows computer and try a file and a video before you publish it.

By contributing, you agree that your work gets the MIT licence of the project.
