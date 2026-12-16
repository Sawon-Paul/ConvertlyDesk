"""Convert every sample to every format it offers, then open each result with an
independent reader to prove it is a real, valid file with the right content.

    python tests/test_matrix.py SAMPLES_DIR OUT_DIR [--only GROUP] [--quality best]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT = Path(__import__("os").environ.get("UNICONV_ROOT") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(ROOT))

import uniconv  # noqa: E402
from uniconv import Job, run_batch, targets_for, ext_of, group_of  # noqa: E402
from uniconv.core import Tools, NOWIN  # noqa: E402

AUDIO = {"mp3", "wav", "flac", "m4a", "aac", "ogg", "opus", "wma", "aiff"}
VIDEO = {"mp4", "mkv", "mov", "webm", "avi", "wmv"}
IMAGES = {"jpg", "png", "webp", "gif", "bmp", "tiff", "ico", "heic", "avif"}
ZIPS = {"docx", "pptx", "xlsx", "ods", "odt", "odp", "epub"}
OLE = {"doc", "ppt", "xls"}


def ffprobe(p: Path) -> dict:
    out = subprocess.run([Tools.ffprobe(), "-v", "error", "-print_format", "json", "-show_streams",
                          "-show_format", str(p)], capture_output=True, text=True,
                         creationflags=NOWIN)
    if out.returncode:
        raise AssertionError("ffprobe cannot read it: " + out.stderr.strip()[-200:])
    return json.loads(out.stdout)


def validate(p: Path, src: Path) -> str:
    """Raise AssertionError if p is not a valid file of its type. Returns a short note."""
    ext = ext_of(p)
    data = p.read_bytes()
    assert len(data) > 0, "empty file"
    if ext in IMAGES:
        from PIL import Image
        uniconv.images.has_pillow()
        with Image.open(p) as im:
            im.load()
            size = im.size
        if ext_of(src) == "jpg" or ext_of(src) in ("jpeg", "jfif"):
            # sample is 640x480 with EXIF "rotate 90": must come out portrait
            if ext != "ico":
                assert size[1] > size[0], f"EXIF rotation not applied ({size})"
        return f"{size[0]}x{size[1]}"
    if ext in AUDIO | VIDEO or (ext == "gif" and group_of(ext_of(src)) == "video"):
        info = ffprobe(p)
        kinds = [s["codec_type"] for s in info["streams"]]
        dur = float(info["format"].get("duration") or 0)
        if ext in AUDIO:
            assert kinds == ["audio"] or set(kinds) == {"audio"}, f"streams {kinds}"
        else:
            assert "video" in kinds, f"no video stream: {kinds}"
        assert dur > 0.5, f"duration {dur}"
        codecs = ",".join(s["codec_name"] for s in info["streams"])
        return f"{dur:.1f}s {codecs}"
    if ext == "pdf":
        import fitz
        with fitz.open(p) as d:
            assert d.page_count > 0, "no pages"
            text = "".join(pg.get_text() for pg in d)
            return f"{d.page_count}p, {len(text)} chars"
    if ext in ZIPS:
        with zipfile.ZipFile(p) as z:
            bad = z.testzip()
            assert bad is None, f"corrupt zip member {bad}"
            names = z.namelist()
        if ext == "docx":
            import docx
            d = docx.Document(str(p))
            text = "\n".join(par.text for par in d.paragraphs)
            text += "".join(c.text for t in d.tables for r in t.rows for c in r.cells)
            return f"{len(text)} chars"
        if ext == "xlsx":
            import openpyxl
            wb = openpyxl.load_workbook(p)
            return f"sheets={wb.sheetnames}"
        return f"{len(names)} parts"
    if ext in OLE:
        assert data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "not an OLE2 (Office 97) file"
        return "ole2"
    if ext == "rtf":
        assert data.startswith(b"{\\rtf"), "not RTF"
        return f"{len(data)} bytes"
    text = data.decode("utf-8-sig")
    assert text.strip(), "no text"
    if ext == "json":
        json.loads(text)
    elif ext == "xml":
        ET.fromstring(data)
    elif ext == "html":
        assert "<" in text and ">" in text
    return f"{len(text)} chars"


CONTENT_CHECKS = {
    # (source ext, target ext): text that must appear in the output
    ("docx", "txt"): "Hello Universal Converter",
    ("docx", "md"): "Hello Universal Converter",
    ("docx", "html"): "こんにちは世界",
    ("pdf", "txt"): "Hello Universal Converter",
    ("md", "html"): "<table",
    ("csv", "json"): "00123",
    ("xlsx", "json"): "00123",
    ("csv", "xml"): "00123",
    ("tsv", "csv"): "00123",
    ("txt", "html"): "こんにちは世界",
    ("json", "csv"): "info.city",
    ("pptx", "pdf"): "Second slide",
    ("docx", "pdf"): "こんにちは世界",
    ("md", "pdf"): "Test Markdown",
    ("html", "pdf"): "Test HTML",
}


def content_ok(src: Path, out: Path) -> None:
    need = CONTENT_CHECKS.get((ext_of(src), ext_of(out)))
    if not need:
        return
    if ext_of(out) == "pdf":
        import fitz
        with fitz.open(out) as d:
            text = "".join(pg.get_text() for pg in d)
    else:
        text = out.read_bytes().decode("utf-8-sig", errors="replace")
    assert need in text, f"expected {need!r} in output"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("samples")
    ap.add_argument("out")
    ap.add_argument("--only", help="group: image, audio, video, document, presentation, data, pdf")
    ap.add_argument("--quality", default="best")
    args = ap.parse_args()
    samples = sorted(p for p in Path(args.samples).iterdir() if p.is_file())
    out_root = Path(args.out)

    jobs: list[Job] = []
    for src in samples:
        g = group_of(ext_of(src))
        if args.only and g != args.only:
            continue
        for t in targets_for(ext_of(src)):
            jobs.append(Job(src, t, id=len(jobs)))
    print(f"{len(jobs)} conversions", flush=True)

    t0 = time.time()
    by_group: dict[str, list[Job]] = {}
    for j in jobs:
        by_group.setdefault(group_of(ext_of(j.src)), []).append(j)
    for g, gj in by_group.items():
        dest = out_root / g
        print(f"-- {g}: {len(gj)} jobs", flush=True)
        run_batch(gj, dest, args.quality)

    fails = 0
    for j in jobs:
        label = f"{j.src.name:18} -> {j.target:5}"
        if j.status != "done":
            fails += 1
            print(f"FAIL {label} {j.status}: {j.error}")
            continue
        try:
            notes = []
            for o in j.outputs:
                notes.append(validate(o, j.src))
                content_ok(j.src, o)
            print(f"ok   {label} {len(j.outputs)} file(s) {notes[0]}  [{j.seconds:.1f}s]")
        except Exception as e:  # noqa: BLE001
            fails += 1
            print(f"BAD  {label} {j.outputs[0].name if j.outputs else ''}: {e}")
    print(f"\n{len(jobs) - fails}/{len(jobs)} passed in {time.time() - t0:.0f}s")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
