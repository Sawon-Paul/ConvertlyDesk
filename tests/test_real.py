"""Convert real-world files and check that the results are faithful to the source:
not just "opens", but same orientation/aspect for images, same duration and
display orientation for video, and the same words for documents.

    python tests/test_real.py LIST.txt OUT_DIR [--targets all|default] [--video-targets mp4,mp3,...]

LIST.txt holds one file path per line. Sources are only read; everything is
written under OUT_DIR.
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__import__("os").environ.get("UNICONV_ROOT") or Path(__file__).resolve().parents[1])
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]

import uniconv  # noqa: E402
from uniconv import Job, run_batch, targets_for, ext_of, group_of  # noqa: E402
from test_matrix import validate, ffprobe, IMAGES, AUDIO, VIDEO  # noqa: E402

WORD = re.compile(r"[^\W\d_]{3,}", re.UNICODE)


# ---------------------------------------------------------------- source facts
def image_size(p: Path):
    from PIL import Image, ImageOps
    uniconv.images.has_pillow()
    if ext_of(p) == "svg":
        return None
    with Image.open(p) as im:
        return ImageOps.exif_transpose(im).size


def video_display(p: Path):
    """(width, height, duration) as a player shows it, rotation applied."""
    info = ffprobe(p)
    v = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    dur = float(info["format"].get("duration") or 0)
    if not v:
        return None, None, dur
    w, h = v.get("width"), v.get("height")
    rot = 0
    for sd in v.get("side_data_list", []):
        if "rotation" in sd:
            rot = int(float(sd["rotation"]))
    if abs(rot) % 180 == 90:
        w, h = h, w
    return w, h, dur


def words_of(p: Path) -> Counter:
    e = ext_of(p)
    text = ""
    if e == "pdf":
        import fitz
        with fitz.open(p) as d:
            text = " ".join(pg.get_text() for pg in d)
    elif e == "docx":
        import zipfile  # all w:t runs: body, tables, text boxes, headers
        with zipfile.ZipFile(p) as z:
            xml = " ".join(z.read(n).decode("utf-8", "replace") for n in z.namelist()
                           if n.startswith("word/") and n.endswith(".xml"))
        text = " ".join(re.findall(r"<w:t(?:\s[^>]*)?>([^<]*)</w:t>", xml))
    elif e in ("txt", "md", "html", "htm", "rtf"):
        text = p.read_bytes().decode("utf-8-sig", errors="replace")
        if e in ("html", "htm"):
            text = re.sub(r"(?is)<(script|style|template)\b.*?</\1\s*>", " ", text)
            text = re.sub(r"<[^>]+>", " ", text)
    else:
        return Counter()
    return Counter(w.lower() for w in WORD.findall(text))


def recall(src_words: Counter, out_words: Counter) -> float:
    """Share of distinct source words that survive in the output."""
    keys = [w for w in src_words if len(w) >= 4]
    if len(keys) < 15:
        return 1.0
    return sum(1 for w in keys if w in out_words) / len(keys)


# ---------------------------------------------------------------- checks
def check(job: Job, facts: dict) -> str:
    src, notes = job.src, []
    for o in job.outputs:
        notes.append(validate(o, Path("x.none")))  # generic validity
    o = job.outputs[0]
    te, se = ext_of(o), ext_of(src)
    g = group_of(se)

    if g == "image" and te in IMAGES and te != "ico" and facts.get("size"):
        from PIL import Image
        with Image.open(o) as im:
            ow, oh = im.size
        sw, sh = facts["size"]
        assert (ow >= oh) == (sw >= sh) or abs(ow - oh) < 3, f"orientation flipped {sw}x{sh} -> {ow}x{oh}"
        assert abs(ow / oh - sw / sh) < 0.02, f"aspect changed {sw}x{sh} -> {ow}x{oh}"

    if g == "video" and (te in VIDEO or te == "gif"):
        sw, sh, sd = facts["video"]
        ow, oh, od = video_display(o)
        assert ow and oh, "no video"
        assert (ow >= oh) == (sw >= sh), f"orientation wrong: source {sw}x{sh}, output {ow}x{oh}"
        if te != "gif":
            assert abs(od - sd) < max(1.0, sd * 0.02), f"duration {sd:.1f}s -> {od:.1f}s"
        notes[0] += f" disp {ow}x{oh}"
    if (g == "video" or g == "audio") and te in AUDIO:
        sd = facts["video"][2] if g == "video" else facts.get("dur", 0)
        od = float(ffprobe(o)["format"].get("duration") or 0)
        if sd:
            assert abs(od - sd) < max(1.0, sd * 0.02), f"duration {sd:.1f}s -> {od:.1f}s"

    sw = facts.get("words")
    if sw and te in ("pdf", "docx", "txt", "md", "html"):
        r = recall(sw, words_of(o))
        need = 0.80 if (se == "pdf" and te != "pdf") else 0.90
        assert r >= need, f"only {r:.0%} of the source words are in the output"
        notes[0] += f" words {r:.0%}"
    return "; ".join(notes[:1]) + (f" (+{len(notes) - 1} files)" if len(notes) > 1 else "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("list")
    ap.add_argument("out")
    ap.add_argument("--quality", default="best")
    ap.add_argument("--video-targets", default="mp4,mkv,mov,webm,avi,wmv,gif,mp3,m4a,wav")
    args = ap.parse_args()
    files = [Path(l.strip()) for l in Path(args.list).read_text("utf-8").splitlines() if l.strip()]
    vt = args.video_targets.split(",")

    facts: dict[Path, dict] = {}
    jobs: list[Job] = []
    for f in files:
        e = ext_of(f)
        g = group_of(e)
        if not g:
            print(f"skip (unsupported) {f}")
            continue
        fa = facts[f] = {}
        try:
            if g == "image":
                fa["size"] = image_size(f)
            elif g == "video":
                fa["video"] = video_display(f)
            elif g == "audio":
                fa["dur"] = float(ffprobe(f)["format"].get("duration") or 0)
            fa["words"] = words_of(f)
        except Exception as ex:  # noqa: BLE001
            print(f"note: cannot read facts of {f.name}: {ex}")
        targets = [t for t in targets_for(e) if g != "video" or t in vt]
        for t in targets:
            jobs.append(Job(f, t, id=len(jobs)))
    print(f"{len(files)} files, {len(jobs)} conversions", flush=True)

    out_root = Path(args.out)
    t0 = time.time()
    by_group: dict[str, list[Job]] = {}
    for j in jobs:
        by_group.setdefault(group_of(ext_of(j.src)), []).append(j)
    for g, gj in by_group.items():
        tg = time.time()
        run_batch(gj, out_root / g, args.quality)
        print(f"-- {g}: {len(gj)} jobs in {time.time() - tg:.0f}s", flush=True)

    fails = 0
    slow = sorted(jobs, key=lambda j: -j.seconds)[:8]
    for j in jobs:
        label = f"{j.src.name[:34]:34} -> {j.target:5}"
        if j.status != "done":
            fails += 1
            print(f"FAIL {label} {j.status}: {j.error}")
            continue
        try:
            print(f"ok   {label} {check(j, facts[j.src])}  [{j.seconds:.1f}s]")
        except Exception as e:  # noqa: BLE001
            fails += 1
            print(f"BAD  {label} {j.outputs[0].name}: {e}  [{j.seconds:.1f}s]")
    print("\nslowest:")
    for j in slow:
        print(f"  {j.seconds:7.1f}s  {j.src.name} -> {j.target}")
    print(f"\n{len(jobs) - fails}/{len(jobs)} passed in {time.time() - t0:.0f}s")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
