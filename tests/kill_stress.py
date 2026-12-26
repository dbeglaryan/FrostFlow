"""Kill the app again and again at random moments. No finished file may ever be wrong.

    python tests/kill_stress.py [kills] [seed]

Not part of the normal test run, because it takes minutes. Every download runs in its
own process and is killed from outside, then started again, until it completes. Half of
the rounds use a slow server, so the kill lands in the transfer. The other half use a
fast one, so it also lands in the last write, the hash and the rename.
"""

import os
import random
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tests.fault_server import one_file, random_bytes, sha  # noqa: E402

MB = 1 << 20
CHILD = """
import asyncio, sys
sys.path.insert(0, sys.argv[1])
import core.config, core.state_manager
core.state_manager.DB_PATH = sys.argv[2]
core.config.CONFIG_PATH = sys.argv[2] + ".none"
from core.engine import SwarmEngine
asyncio.run(SwarmEngine(sys.argv[3], sys.argv[4], 8, "card").execute())
"""


def main(kills, seed):
    rnd = random.Random(seed)
    done = resumed = files = 0
    wrong = []
    body = random_bytes(48 * MB, seed)
    good = sha(body)
    with one_file(body) as server, tempfile.TemporaryDirectory() as work:
        while done < kills:
            files += 1
            slow = files % 2 == 1
            folder = os.path.join(work, str(files))
            dest = os.path.join(folder, "dl")
            os.makedirs(dest)
            command = [sys.executable, "-c", CHILD, ROOT, os.path.join(folder, "state.db"),
                       f"{server.base}/{files}.bin", dest]
            server.rate, server.sent = (0.9 * MB if slow else 0), 0
            this_file = 0
            while True:
                child = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                limit = rnd.uniform(0.2, 9) if slow else rnd.uniform(0.3, 2.5)
                if this_file >= 6:  # let it finish now
                    server.rate, limit = 0, 120
                try:
                    code = child.wait(limit)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
                    code, done, this_file = None, done + 1, this_file + 1
                finished = [n for n in os.listdir(dest) if not n.endswith(".frostflow.part")]
                for name in finished:
                    with open(os.path.join(dest, name), "rb") as f:
                        if sha(f.read()) != good:
                            wrong.append((files, name, code))
                if code is not None or wrong:
                    break
            if not wrong and (not finished or code):
                wrong.append((files, "no finished file", code))
            if this_file and server.sent < (this_file + 1) * len(body) * 0.9:
                resumed += 1
            print(f"file {files}: killed {this_file} times, sent {server.sent // MB} MB, "
                  f"{finished}, total kills {done}, wrong {len(wrong)}", flush=True)
            for name in os.listdir(dest):
                os.remove(os.path.join(dest, name))
            if wrong:
                break
            time.sleep(0.05)
    print(f"{done} kills, {files} files, {len(wrong)} wrong {wrong}")
    return 1 if wrong else 0


if __name__ == "__main__":
    args = [int(a) for a in sys.argv[1:]]
    sys.exit(main(args[0] if args else 50, args[1] if len(args) > 1 else 1))
