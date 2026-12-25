"""Checks that hold the parts together: page calls, settings, version, README, package data."""

import ast
import re
import tomllib
from pathlib import Path

from core.config import DEFAULT_CONFIG, RETIRED_KEYS, UI_PREFS, WINDOW_SETTINGS, Config
from core.scraper import CATEGORY_MAP
from core.version import __version__

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
MAIN = (ROOT / "main.py").read_text(encoding="utf-8")
JS = "\n".join(p.read_text(encoding="utf-8") for p in WEB.glob("*.js"))
HTML = (WEB / "index.html").read_text(encoding="utf-8")
CSS = (WEB / "app.css").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
GUIDE = (ROOT / "docs" / "USAGE.md").read_text(encoding="utf-8")


def python_exposed():
    return {n.name for n in ast.parse(MAIN).body if isinstance(n, ast.FunctionDef)
            and any(ast.unparse(d) == "eel.expose" for d in n.decorator_list)}


def python_calls():
    return {n.func.attr for n in ast.walk(ast.parse(MAIN)) if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute) and ast.unparse(n.func.value) == "ui"}


def test_python_and_the_page_call_only_what_is_there():
    page_has = set(re.findall(r"eel\.expose\((\w+)\)", JS))
    page_calls = set(re.findall(r"\beel\.(\w+)\s*\(", JS)) - {"expose"}
    from_loop = {"add_download_card", "update_progress"}  # _pump_page sends these by name
    assert python_calls() | from_loop == page_has
    assert page_calls == python_exposed()


def test_the_page_needs_nothing_from_outside():
    texts = [HTML, JS, CSS, *(p.read_text(encoding="utf-8") for p in (WEB / "frost").glob("*.css"))]
    loads = re.findall(r"""(?:src=|<link[^>]*href=|url\(|@import|import\()\s*["']?(https?:|//)""", "\n".join(texts))
    assert loads == []
    assert "unsafe" not in HTML and not re.search(r"\son\w+=", HTML) and "innerHTML" not in JS
    for name in re.findall(r'(?:src|href)="([\w./-]+\.\w+)"', HTML):
        assert name == "eel.js" or (WEB / name).is_file(), name


def test_every_id_icon_and_class_exists():
    ids = set(re.findall(r'\bid="([^"]+)"', HTML))
    assert len(ids) == len(re.findall(r'\bid="([^"]+)"', HTML)), "an id is used twice"
    assert set(re.findall(r'\$\("([\w-]+)"\)', JS)) <= ids
    for name in ("for", "aria-labelledby", "aria-describedby", "aria-controls"):
        assert set(" ".join(re.findall(rf'\b{name}="([^"]+)"', HTML)).split()) <= ids, name
    icons = {i[2:] for i in ids if i.startswith("i-")}
    used = set(re.findall(r'href="#i-([\w-]+)"', HTML)) | set(re.findall(r'(?:icon|iconButton|menuItem|setButton)\((?:[\w.]+, )?"([\w-]+)"', JS))
    assert used <= icons
    look = CSS + (WEB / "frost" / "frost.css").read_text(encoding="utf-8")
    classes = set(re.findall(r"\b(?:fr|flow)-[a-z][\w-]*", " ".join(re.findall(r'class="([^"]+)"', HTML))))
    assert {c for c in classes if f".{c}" not in look} <= {"fr-brand"}


def test_the_page_knows_every_kind_of_file():
    kinds = re.search(r"const KINDS = \{(.+?)\};", JS).group(1)
    assert set(re.findall(r"(\w+):", kinds)) == {*CATEGORY_MAP, "other"}


def test_settings_in_the_page_are_the_ones_the_window_may_change():
    shown = re.findall(r'data-setting="(\w+)"', HTML)
    assert sorted(shown) == sorted(WINDOW_SETTINGS)
    for key, allowed in UI_PREFS.items():
        assert allowed[0] == DEFAULT_CONFIG[key]
    assert set(re.findall(r'data-theme-pick="(\w+)"', HTML)) == set(UI_PREFS["ui_theme"])


def test_every_setting_does_something():
    read = set(UI_PREFS)
    for path in [ROOT / "main.py", *(ROOT / "core").glob("*.py")]:
        if path.name != "config.py":
            read |= set(re.findall(r'(?:cfg|config|Config\(\))(?:\.get\(|\[)\s*"(\w+)"', path.read_text(encoding="utf-8")))
    assert set(DEFAULT_CONFIG) - read == set()


def test_old_settings_file_loads_without_the_retired_ones(settings):
    cfg = settings(auto_compress=True, max_retries=9)
    assert cfg.get("max_retries") == 9 and cfg.get("auto_compress") is None
    cfg.save()
    assert not set(RETIRED_KEYS) & {*Config().load()._data, *DEFAULT_CONFIG}


def test_the_version_is_written_once():
    skip = {".git", "build", "dist", "frost", ".venv", "venv", "node_modules"}
    found = {p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*")
             if p.suffix in {".py", ".toml", ".md", ".html", ".js", ".yml"} and not skip & set(p.parts[len(ROOT.parts):])
             and re.search(rf"(?<![\d.]){re.escape(__version__)}(?![\d.])", p.read_text(encoding="utf-8"))}
    assert found == {"core/version.py", "CHANGELOG.md"}


def test_package_metadata():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["project"]["license"] == "MIT" and "MIT License" in (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert set(project["project"]["dynamic"]) == {"version", "dependencies"}
    # Every folder of the page goes into the package, or the installed window has no look
    patterns = project["tool"]["setuptools"]["package-data"]["web"]
    packed = {p for pattern in patterns for p in WEB.glob(pattern) if p.is_file()}
    assert packed == {p for p in WEB.rglob("*") if p.is_file()}


def test_documented_settings_and_pictures_exist():
    table = GUIDE[GUIDE.index("## Settings file"):]
    assert set(re.findall(r"^\| `(\w+)`", table, re.M)) <= set(DEFAULT_CONFIG)
    for src in re.findall(r'(?:src|srcset)="([^"]+)"', README):
        assert src.startswith(("https://img.shields.io/", "https://github.com/")) or (ROOT / src).is_file(), src
    # Every picture is shown, and every link to a file or a heading leads somewhere
    assert {p.name for p in (ROOT / "docs" / "images").iterdir()} == set(re.findall(r'"docs/images/([^"]+)"', README))
    headings = {re.sub(r"[^\w -]", "", line.lstrip("# ").lower()).replace(" ", "-") for line in GUIDE.splitlines() if line.startswith("#")}
    for link in re.findall(r"\]\((?!https?:)([^)]+)\)", README):
        path, _, heading = link.partition("#")
        assert (ROOT / path).is_file() and (not heading or path == "docs/USAGE.md" and heading in headings), link
