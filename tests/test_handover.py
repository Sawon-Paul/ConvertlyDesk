"""Files opened from Explorer while a window is open, opening or just closing
must always end up in a window, and never in two.

    python tests/test_handover.py [ROUNDS]

Starts the real launcher many times at once with a stand-in window that takes
the files it is sent every 0.1 s, as the real one does, and closes quickly."""
from __future__ import annotations

import os
import random
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

ROOT = Path(os.environ.get("UNICONV_ROOT") or Path(__file__).resolve().parents[1])
CHILD = r'''
import os, sys, time
sys.path.insert(0, sys.argv[2])
if len(sys.argv) > 3:
    os.environ["HANDOVER_TEST"] = sys.argv[1]
from uniconv import gui, launch, packaged
launch._pipe_name = lambda: r"\\.\pipe\uniconv-test-" + os.environ["HANDOVER_TEST"].split("|")[0]
out = os.environ["HANDOVER_TEST"].split("|")[1]
packaged.clean_temp = lambda: time.sleep(0.15)      # closing takes a moment
def window(inbox):
    end = time.time() + float(os.environ["HANDOVER_TEST"].split("|")[2])
    while time.time() < end:
        got = list(inbox); del inbox[:len(got)]
        if got:
            with open(os.path.join(out, str(os.getpid())), "a") as f: f.write("\n".join(got) + "\n")
        time.sleep(0.1)
gui.main = window
launch._restart = lambda files: __import__("subprocess").Popen([sys.executable, "-c", os.environ["HANDOVER_CHILD"], os.environ["HANDOVER_TEST"], sys.argv[2], *files])
launch.main(sys.argv[3:])
'''


def one_round(n: int, life: float, gap: float) -> str:
    with tempfile.TemporaryDirectory(prefix="uniconv_", ignore_cleanup_errors=True) as tmp:
        key = f"{os.getpid()}-{time.time_ns()}|{tmp}|{life}"
        env = {**os.environ, "HANDOVER_CHILD": CHILD}
        want = [rf"C:\file{i}.png" for i in range(n)]
        procs = []
        for f in want:
            procs.append(subprocess.Popen([sys.executable, "-c", CHILD, key, str(ROOT), f], env=env))
            time.sleep(random.random() * gap)
        for p in procs:
            p.wait(60)
        time.sleep(life + 2)  # a restarted window is not our child
        got = Counter(x for f in Path(tmp).iterdir() for x in f.read_text().split("\n") if x)
        lost, twice = [f for f in want if not got[f]], [f for f, c in got.items() if c > 1]
        return (f"lost {lost} " if lost else "") + (f"twice {twice}" if twice else "")


if __name__ == "__main__":
    rounds, bad = int(sys.argv[1]) if len(sys.argv) > 1 else 10, 0
    for r in range(rounds):
        problem = one_round(12, random.choice((0.4, 0.8, 1.5)), random.choice((0.1, 0.3, 0.5)))
        bad += bool(problem)
        print(f"round {r + 1}: {problem or 'ok'}", flush=True)
    print(f"{rounds - bad}/{rounds} hand-over rounds passed")
    sys.exit(bool(bad))
