# Contributing to Frostflow

Thank you for your interest in contributing to Frostflow. This guide covers everything you need to get started.

---

## Development Setup

### Prerequisites

- Python 3.10 or later
- Git
- Google Chrome or Microsoft Edge (for the Eel GUI)
- ffmpeg (optional, for video compression features)

### Clone and Install

```bash
git clone https://github.com/dbeglaryan/frostflow.git
cd frostflow
python -m venv .venv
source .venv/bin/activate      # Linux/macOS
.venv\Scripts\activate         # Windows
pip install -r requirements.txt
pip install -e .
```

### Run the Application

```bash
# GUI
python main.py

# CLI
python omni_dl.py version
```

### Run the Test Suite

```bash
pip install pytest pytest-asyncio
pytest tests/ -v
```

---

## Code Style

- **Language**: Python 3.10+. Use type hints where the surrounding code already uses them.
- **Line length**: 120 characters maximum.
- **Formatting**: Follow the patterns already established in each module. The codebase uses `async`/`await` extensively; ensure async paths are properly awaited.
- **Imports**: Standard library first, then third-party, then local (`core.*`). One blank line between groups.
- **Logging**: Use the `logging` module via `log = logging.getLogger("frostflow.<module>")`. Avoid `print()` in library code.
- **Strings**: Double quotes for user-facing strings and docstrings, single or double for internal use -- just stay consistent within a file.
- **Error handling**: Catch specific exceptions. Never use bare `except:`. Propagate errors with meaningful messages.

---

## How to Add New Features

### Adding a New Extractor (Video Site)

1. Open `core/extractors.py`.
2. Add a regex pattern to the `VIDEO_SITE_PATTERNS` list that matches the site's URL structure.
3. If the site requires special yt-dlp options, add a handler in `extract_with_ytdlp()` that detects the domain and applies custom `ydl_opts`.
4. Test with a real URL to confirm format listing and download work.

### Adding a New CLI Command

1. Open `core/api.py`.
2. Define a new `async` handler function following the existing pattern (e.g., `cmd_download`, `cmd_scan`).
3. Register the subparser in `build_parser()` with arguments and help text.
4. Wire the handler in `cli_main()`.
5. Add a corresponding REST endpoint if the feature makes sense over HTTP.

### Adding a New UI Modal

1. Add the modal HTML to `web/index.html` following the existing glass-morphism panel structure.
2. Add the JavaScript logic in `web/app.js` -- open/close handlers, data binding, and any `eel.expose` callbacks.
3. If the modal needs backend data, add an `@eel.expose` function in `main.py` and call it from JS via `eel.<function_name>()`.

---

## Testing

### Running Tests

```bash
# All tests
pytest tests/ -v

# Specific test file
pytest tests/test_engine_downloads.py -v

# With coverage
pytest tests/ --cov=core --cov-report=term-missing
```

### Writing Tests

- Place test files in the `tests/` directory, named `test_<module>.py`.
- Use `pytest-asyncio` for async tests. Decorate with `@pytest.mark.asyncio`.
- Download from the local server in `tests/fault_server.py`. It can drop, refuse, lie and change files. Never contact a real site.
- After a change to the download engine, also run `python tests/kill_stress.py 50`. It kills running downloads at random moments and checks every finished file.
- Test both success and failure paths. Include edge cases (empty input, malformed URLs, network timeouts).

---

## Pull Request Process

1. **Fork** the repository and create a feature branch from `main`:
   ```bash
   git checkout -b feature/my-feature
   ```

2. **Implement** your changes, keeping commits focused and atomic.

3. **Test** your changes:
   ```bash
   pytest tests/ -v
   ```

4. **Push** to your fork and open a Pull Request against `main`.

5. In the PR description, include:
   - What changed and why
   - How it was tested
   - Any breaking changes or new dependencies

6. Address review feedback promptly. All PRs require at least one approval before merging.

### PR Checklist

- [ ] Tests pass (`pytest tests/`)
- [ ] No new dependencies added without prior discussion
- [ ] Code follows the existing style conventions
- [ ] Documentation updated if the change affects user-facing behavior

---

## Reporting Issues

When opening an issue, include:

- **Steps to reproduce** the problem, with the exact URL or input used (redact credentials).
- **Expected vs. actual behavior**.
- **Frostflow version** (`frostflow version`).
- **Python version and OS** (`python --version`, operating system name and version).
- **Error logs** -- copy the terminal output or attach a log file. Run with `--no-color` for cleaner log output.

For feature requests, describe the use case and why existing functionality does not cover it.

---

## License

By contributing, you agree that your contributions will be licensed under the MIT License.
