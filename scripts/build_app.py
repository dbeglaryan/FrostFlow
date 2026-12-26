"""Build the Windows program: a folder dist/FrostFlow with FrostFlow.exe, and a zip of it.

    pip install -e ".[build]"
    python scripts/build_app.py

The folder holds Python, the page, yt-dlp and Deno. It does not hold ffmpeg or a browser.
On macOS and Linux the same command makes a folder for that system, but only Windows is released.
"""

import os
import re
import shutil
import subprocess
import sys
import sysconfig
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from core.version import __version__  # noqa: E402

APP = ROOT / "dist" / "FrostFlow"
EXE = ".exe" if os.name == "nt" else ""


def packages(name, seen):
    """The installed package `name` and everything it needs."""
    key = re.sub(r"[-_.]+", "-", name).lower()
    try:
        dist = metadata.distribution(key)
    except metadata.PackageNotFoundError:  # only needed on another system
        return seen
    if key not in seen:
        seen[key] = dist
        for need in dist.requires or []:
            if "extra ==" not in need or key == "yt-dlp":
                packages(re.match(r"[\w.-]+", need).group(0), seen)
    return seen


def copy_licences(folder):
    """The licence of every package in the program, one folder for each."""
    found = {}
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            packages(re.match(r"[\w.-]+", line).group(0), found)
    del found["mutagen"]  # left out of the program, see main()
    for key, dist in sorted(found.items()):
        texts = [f for f in dist.files or [] if re.search(r"licen[cs]e|copying|notice|authors", f.name, re.I) and f.suffix != ".py"]
        to = folder / f"{key}-{dist.version}"
        to.mkdir(parents=True)
        for f in texts:
            shutil.copy(dist.locate_file(f), to / f.name)
        if not texts:
            facts = dist.metadata
            (to / "LICENSE.txt").write_text(
                f"{facts['Name']} {dist.version}\nLicence: {facts.get('License-Expression') or facts.get('License')}\n"
                f"{facts.get('Home-page') or ''}\n" + "\n".join(facts.get_all("Project-URL") or []), encoding="utf-8")
    python = next((p for p in (Path(sys.base_prefix) / "LICENSE.txt", Path(os.__file__).parent / "LICENSE.txt") if p.is_file()), None)
    if python:
        (folder / "python").mkdir()
        shutil.copy(python, folder / "python" / "LICENSE.txt")
    shutil.copy(ROOT / "LICENSE", folder / "FrostFlow-LICENSE.txt")


def main():
    shutil.rmtree(APP, ignore_errors=True)
    subprocess.check_call([
        sys.executable, "-m", "PyInstaller", "--name=FrostFlow", "--onedir", "--windowed", "--noconfirm", "--clean",
        f"--icon={ROOT / 'web' / 'icon.ico'}", f"--add-data={ROOT / 'web'}{os.pathsep}web",
        f"--distpath={ROOT / 'dist'}", f"--workpath={ROOT / 'build'}", f"--specpath={ROOT / 'build'}",
        # mutagen has another licence (GPL) than FrostFlow. yt-dlp needs it only to put pictures into music files
        "--exclude-module=mutagen", "--collect-data=eel", "--hidden-import=bottle_websocket", str(ROOT / "main.py"),
    ], cwd=ROOT)
    # YouTube needs a JavaScript runtime, and yt-dlp looks for it beside the program
    deno = Path(sysconfig.get_path("scripts")) / f"deno{EXE}"
    if not deno.is_file():
        sys.exit("Deno is missing. Run: pip install -r requirements.txt")
    shutil.copy(deno, APP)
    copy_licences(APP / "licences")
    system = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")
    made = shutil.make_archive(str(ROOT / "dist" / f"FrostFlow-{__version__}-{system}"), "zip", ROOT / "dist", "FrostFlow")
    print(f"Made {APP}\nMade {made}")


if __name__ == "__main__":
    main()
