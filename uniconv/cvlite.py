"""The few OpenCV functions pdf2docx needs, in NumPy and Pillow.

OpenCV is 90 MB; pdf2docx uses it to find nested boxes on a page (tables and
drawings) and to turn pictures on rotated pages. `install()` registers this
module under the name cv2 before pdf2docx is imported.
"""
from __future__ import annotations

import io
import math
import sys

import numpy as np
from PIL import Image

COLOR_BGR2GRAY, IMREAD_COLOR, THRESH_BINARY_INV = 6, 1, 1
RETR_TREE, CHAIN_APPROX_SIMPLE = 3, 2


def install() -> None:
    sys.modules.setdefault("cv2", sys.modules[__name__])


def imdecode(data, flags=IMREAD_COLOR):
    with Image.open(io.BytesIO(np.asarray(data, np.uint8).tobytes())) as im:
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGBA")  # transparency is dropped, as OpenCV does
        return np.asarray(im.convert("RGB"))[:, :, ::-1].copy()


def imencode(ext, img):
    out = io.BytesIO()
    Image.fromarray(np.ascontiguousarray(img[:, :, ::-1])).save(out, "PNG")
    return True, np.frombuffer(out.getvalue(), np.uint8)


def cvtColor(img, code):
    b, g, r = (img[:, :, i].astype(np.uint32) for i in range(3))
    return ((b * 3735 + g * 19235 + r * 9798 + 16384) >> 15).astype(np.uint8)


def threshold(img, limit, value, kind):  # THRESH_BINARY_INV
    return limit, np.where(img > limit, 0, value).astype(np.uint8)


def getRotationMatrix2D(center, angle, scale):
    a, b = scale * math.cos(math.radians(angle)), scale * math.sin(math.radians(angle))
    x, y = center
    return np.array([[a, b, (1 - a) * x - b * y], [-b, a, b * x + (1 - a) * y]])


def warpAffine(img, matrix, size):
    angle = math.degrees(math.atan2(matrix[0, 1], matrix[0, 0]))
    turns = round(angle / 90)
    if abs(angle - turns * 90) < 1e-6:  # page rotation: exact, no pixel is lost or blurred
        return np.ascontiguousarray(np.rot90(img, turns))
    inv = np.linalg.inv(np.vstack([matrix, [0, 0, 1]]))
    inv[:2, 2] += 0.5 - inv[:2, :2] @ (0.5, 0.5)  # Pillow counts from pixel corners
    return np.asarray(Image.fromarray(img).transform(size, Image.Transform.AFFINE, tuple(inv[:2].ravel()),
                                                     Image.Resampling.BILINEAR))


# --------------------------------------------------------------------------
def _regions(mask, diagonal: bool):
    """Connected regions of a boolean image. Returns (runs, region of each run,
    first run of each row); a run is (row, start, end) and runs are sorted."""
    h, w = mask.shape
    edge = np.zeros((h, w + 1), np.int8)
    edge[:, 0] = mask[:, 0]
    edge[:, w] = -mask[:, -1].astype(np.int8)
    edge[:, 1:w] = mask[:, 1:].astype(np.int8) - mask[:, :-1].astype(np.int8)
    rows, starts = np.nonzero(edge == 1)
    _, ends = np.nonzero(edge == -1)
    first = np.searchsorted(rows, np.arange(h + 1)).tolist()
    s, e = starts.tolist(), ends.tolist()
    parent = list(range(len(s)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    reach = 1 if diagonal else 0
    for y in range(1, h):
        i, i_end, j, j_end = first[y - 1], first[y], first[y], first[y + 1]
        while i < i_end and j < j_end:
            if s[i] < e[j] + reach and s[j] < e[i] + reach:
                a, b = find(i), find(j)
                if a != b:
                    parent[max(a, b)] = min(a, b)
            if e[i] < e[j]:
                i += 1
            else:
                j += 1
    return rows, starts, ends, np.array([find(i) for i in range(len(s))], int), first


def findContours(img, mode, method):
    """Outlines as bounding boxes (all pdf2docx looks at) and their nesting:
    a region's parent is the hole it lies in, a hole's parent is its region."""
    ys, xs = np.flatnonzero(img.any(axis=1)), np.flatnonzero(img.any(axis=0))
    if not len(ys):
        return (), None
    y0, x0 = int(ys[0]), int(xs[0])
    ink = np.pad(img[y0:ys[-1] + 1, x0:xs[-1] + 1] != 0, 1)
    inked, blank = _regions(ink, True), _regions(~ink, False)

    def region_at(regions, y, x):
        _, starts, _, root, first = regions
        return int(root[first[y] + np.searchsorted(starts[first[y]:first[y + 1]], x, "right") - 1])

    boxes, parents, number = [], [], {}
    for kind, regions in (("ink", inked), ("hole", blank)):
        rows, starts, ends, root, _ = regions
        tops, index = np.unique(root, return_inverse=True)  # a region is named after its first run
        left, right = np.full(len(tops), 1 << 30), np.zeros(len(tops), int)
        bottom = np.zeros(len(tops), int)
        np.minimum.at(left, index, starts)
        np.maximum.at(right, index, ends)
        np.maximum.at(bottom, index, rows)
        grow = 1 if kind == "hole" else 0  # a hole's outline runs on the ink around it
        for k, t in enumerate(tops.tolist()):
            if kind == "hole" and t == 0:
                continue  # the outside
            x, y = int(left[k]) - grow, int(rows[t]) - grow
            number[kind, t] = len(boxes)
            boxes.append((x - 1 + x0, y - 1 + y0, int(right[k]) + grow - x, int(bottom[k]) + 1 + grow - y))
            # whatever is directly above the first run surrounds the region
            around = region_at(blank if kind == "ink" else inked, int(rows[t]) - 1, int(starts[t]))
            parents.append(("hole" if kind == "ink" else "ink", around))
    tree = np.full((1, len(boxes), 4), -1, int)
    tree[0, :, 3] = [number.get(p, -1) for p in parents]
    return tuple(boxes), tree


def boundingRect(contour):
    return contour
