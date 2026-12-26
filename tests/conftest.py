"""Shared fixtures for the FrostFlow test suite."""

import importlib
import json
import os
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

# Before any core import: the paths in core are fixed at import time. After this,
# no test can read or write the developer's real ~/.frostflow.
REAL_ENV = dict(os.environ)  # a browser cannot start without the real one
_HOME = tempfile.mkdtemp(prefix="frostflow-tests-")
os.environ["HOME"] = os.environ["USERPROFILE"] = _HOME

import pytest  # noqa: E402

from tests.fault_server import FaultServer  # noqa: E402


class StubEel:
    """Stands in for eel. Records every call that Python makes to the page."""

    def __init__(self):
        self.calls = []

    def init(self, *args, **kwargs):
        pass

    def expose(self, func):
        return func

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def call(*args):
            self.calls.append((name, args))
            return lambda *a: None
        return call

    def named(self, name):
        return [args for called, args in self.calls if called == name]


def import_main():
    """Import main.py without starting eel, and leave sys.modules as it was."""
    real = sys.modules.get("eel")
    sys.modules["eel"] = StubEel()
    try:
        return importlib.import_module("main")
    finally:
        if real is None:
            del sys.modules["eel"]
        else:
            sys.modules["eel"] = real


@pytest.fixture(autouse=True)
def isolated_state(tmp_path_factory, monkeypatch):
    """A fresh config file, database, schedule file and singletons for every test."""
    from core import config, scheduler, state_manager
    home = tmp_path_factory.mktemp("state")
    monkeypatch.setattr(config, "CONFIG_PATH", str(home / "config.json"))
    monkeypatch.setattr(state_manager, "DB_PATH", str(home / "state.db"))
    monkeypatch.setattr(scheduler, "SCHEDULE_DIR", str(home))
    monkeypatch.setattr(scheduler, "SCHEDULE_PATH", str(home / "schedule.json"))

    def reset():
        config.Config._instance = None
        state_manager.close_db()
        state_manager.StateManager._instance = None
        scheduler.DownloadScheduler._instance = None
    reset()
    yield
    reset()


@pytest.fixture
def faults():
    with FaultServer() as server:
        yield server


@pytest.fixture
def settings(tmp_path):
    """Write settings to disk, because each engine reloads them from there."""
    from core import config
    values = {"download_dir": str(tmp_path / "dl"), "max_connections_per_download": 4,
              "retry_base_delay": 0.02, "max_retries": 2, "connect_timeout": 5,
              "stall_timeout": 5, "flush_interval": 0.05}
    os.makedirs(values["download_dir"])

    def apply(**changes):
        values.update(changes)
        with open(config.CONFIG_PATH, "w") as f:
            json.dump(values, f)
        return config.Config().load()
    apply()
    return apply


@pytest.fixture
def gui(settings, monkeypatch):
    """main.py with a recorder in place of the page. Jobs run for real."""
    main = import_main()
    page, threads = StubEel(), []
    monkeypatch.setattr(main, "ui", page)
    monkeypatch.setattr(main, "cfg", settings(auto_categorize=False))
    monkeypatch.setattr(main, "_service", None)

    def in_thread(fn, *args):
        thread = threading.Thread(target=fn, args=args, daemon=True)
        threads.append(thread)
        thread.start()
    monkeypatch.setattr(main, "_in_thread", in_thread)

    def configure(**changes):
        monkeypatch.setattr(main, "cfg", settings(**changes))

    def wait(timeout=20):
        """Until every lookup and every job has ended."""
        for thread in threads:
            thread.join(timeout)
            assert not thread.is_alive(), "a window thread did not finish"
        for job in main.service().jobs():
            assert job.done.wait(timeout), "a job did not finish"

    def last():
        return main.service().jobs()[-1]
    yield SimpleNamespace(main=main, eel=page, configure=configure, wait=wait, last=last)
    if main._service:
        main._service.shutdown(5)


def wait_for(check, timeout=10, what="condition"):
    end = time.time() + timeout
    while time.time() < end:
        if check():
            return
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {what}")
