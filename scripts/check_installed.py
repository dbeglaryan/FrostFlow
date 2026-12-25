"""Check an installed FrostFlow. Run it from a folder outside the repository, with the Python that has it.

    python check_installed.py [the version it must be]
"""

import os
import subprocess
import sys
from importlib.metadata import distribution

here = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if p and os.path.abspath(p) != here]

dist = distribution("frostflow")
assert {e.name for e in dist.entry_points} == {"frostflow", "frostflow-gui"}
import main  # noqa: E402

root = os.path.dirname(os.path.abspath(main.__file__))
assert not os.path.exists(os.path.join(root, "pyproject.toml")), f"this is the repository, not an install: {root}"
assert dist.version == main.__version__
assert dist.metadata["License-Expression"] == "MIT"
if len(sys.argv) > 1 and sys.argv[1]:
    assert dist.version == sys.argv[1].removeprefix("v"), f"{sys.argv[1]} was asked for, {dist.version} is installed"
subprocess.run([sys.executable, os.path.join(root, "main.py"), "--check"], check=True)
