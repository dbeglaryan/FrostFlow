"""Shared fixtures for the Frostflow test suite."""

import asyncio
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
_HOME = tempfile.mkdtemp(prefix="frostflow-tests-")
os.environ["HOME"] = os.environ["USERPROFILE"] = _HOME

import pytest  # noqa: E402

from tests.fault_server import FaultServer  # noqa: E402


class StubEel:
    """Stands in for eel. Records every call that Python makes to the page."""

    def __init__(self):
        self.calls = []
        self.jobs = []

    def init(self, *args, **kwargs):
        pass

    def expose(self, func):
        return func

    def sleep(self, seconds):
        time.sleep(min(seconds, 0.02))

    def spawn(self, func, *args):
        job = threading.Thread(target=func, args=args, daemon=True)
        self.jobs.append(job)
        job.start()

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def call(*args):
            self.calls.append((name, args))
            return lambda *a: None
        return call

    def named(self, name):
        return [args for called, args in self.calls if called == name]

    def wait(self, timeout=20):
        for job in self.jobs:
            job.join(timeout)
            assert not job.is_alive(), "a GUI job did not finish"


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
    from core.state_manager import StateManager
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
    # Parallel first use can fail with "database is locked". Create the database here,
    # so that cannot make unrelated tests fail at random.
    asyncio.run(StateManager().init_db())
    return apply


@pytest.fixture
def gui(settings, monkeypatch):
    """main.py with a recording stub in place of eel."""
    main = import_main()
    eel = StubEel()
    monkeypatch.setattr(main, "eel", eel)
    monkeypatch.setattr(main, "cfg", settings(auto_categorize=False))
    main._active_engines.clear()

    def configure(**changes):
        monkeypatch.setattr(main, "cfg", settings(**changes))
    return SimpleNamespace(main=main, eel=eel, configure=configure)


def wait_for(check, timeout=10, what="condition"):
    end = time.time() + timeout
    while time.time() < end:
        if check():
            return
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {what}")
