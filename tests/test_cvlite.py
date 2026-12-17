"""uniconv/cvlite.py must find exactly the same outlines as the real OpenCV.

    python tests/test_cvlite.py        (needs opencv, which pdf2docx installs)"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cv2  # noqa: E402
import numpy as np  # noqa: E402
from uniconv import cvlite  # noqa: E402

rng = np.random.default_rng(3)


def picture(kind, h, w):
    a = np.zeros((h, w), np.uint8)
    if kind == 0:
        return (rng.random((h, w)) < rng.choice([.1, .4, .5, .6, .9])).astype(np.uint8) * 255
    for _ in range(8):
        x, y, r = int(rng.integers(0, w)), int(rng.integers(0, h)), int(rng.integers(1, 25))
        if kind == 1:
            cv2.rectangle(a, (x, y), (x + r, y + int(rng.integers(0, 30))), 255, int(rng.integers(1, 3)))
        else:
            cv2.circle(a, (x, y), r, int(rng.choice([0, 255])), int(rng.choice([-1, 1, 2])))
    return a


def nesting(boxes, tree):
    """Every outline with the outlines around it: independent of their order."""
    if tree is None:
        return []
    up = tree[0, :, 3]

    def path(i):
        return () if i < 0 else (boxes[i],) + path(up[i])
    return sorted(path(i) for i in range(len(boxes)))


bad = 0
for n in range(3000):
    a = picture(n % 3, *rng.integers(1, 60, 2))
    c, h = cv2.findContours(a, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
    bad += nesting([tuple(map(int, cv2.boundingRect(x))) for x in c], h) != nesting(*cvlite.findContours(a, 3, 2))
img = rng.integers(0, 256, (300, 400, 3), np.uint8)
bad += not (cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) == cvlite.cvtColor(img, 6)).all()
print("cvlite:", "identical to OpenCV" if not bad else f"{bad} differences")
sys.exit(bool(bad))
