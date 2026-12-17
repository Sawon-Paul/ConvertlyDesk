"""Edge cases: bad input must fail with a clear message, unusual input must work.

    python tests/test_edge.py SAMPLES_DIR WORK_DIR
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__import__("os").environ.get("UNICONV_ROOT") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(ROOT))

from uniconv import Job, run_batch, convert_file, Ctx  # noqa: E402
from uniconv.core import Tools, NOWIN, ConversionError  # noqa: E402

samples, work = Path(sys.argv[1]), Path(sys.argv[2])
shutil.rmtree(work, ignore_errors=True)
work.mkdir(parents=True)
out = work / "out"
results: list[tuple[bool, str]] = []


def check(name, cond, detail=""):
    results.append((bool(cond), f"{name}: {detail}"))
    print(("PASS " if cond else "FAIL ") + name + (f"  ({detail})" if detail else ""), flush=True)


def expect_error(name, src, target, must_contain):
    try:
        convert_file(src, target, out, Ctx())
        check(name, False, "no error raised")
    except ConversionError as e:
        check(name, must_contain.lower() in str(e).lower(), str(e)[:150])
    leftovers = list(out.glob(f"{src.stem}*.{target}")) if out.exists() else []
    if leftovers:
        check(name + " leaves no partial file", False, str(leftovers))


# 1. password-protected PDF
import fitz  # noqa: E402
locked = work / "locked.pdf"
with fitz.open(samples / "sample.pdf") as d:
    d.save(locked, encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="o", user_pw="secret")
expect_error("password PDF -> PNG", locked, "png", "password")
expect_error("password PDF -> DOCX", locked, "docx", "password")

# 2. corrupt and empty files
bad = work / "broken.jpg"
bad.write_bytes(b"this is not really a jpeg" * 50)
expect_error("corrupt JPG -> PNG", bad, "png", "")
empty = work / "empty.mp3"
empty.write_bytes(b"")
expect_error("empty MP3 -> WAV", empty, "wav", "")
bad_docx = work / "broken.docx"
bad_docx.write_bytes(b"PK\x03\x04 garbage")
t0 = time.time()
expect_error("corrupt DOCX -> PDF", bad_docx, "pdf", "")
check("corrupt DOCX fails fast", time.time() - t0 < 120, f"{time.time() - t0:.1f}s")

# 3. video without sound -> audio
silent = work / "silent.mp4"
subprocess.run([Tools.ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=duration=1",
                "-pix_fmt", "yuv420p", str(silent)], check=True, creationflags=NOWIN)
expect_error("silent video -> MP3", silent, "mp3", "no audio")

# 4. Japanese name with spaces, in a Japanese folder
jdir = work / "写真 フォルダ"
jdir.mkdir()
jfile = jdir / "旅行 写真 #1.heic"
shutil.copy(samples / "sample.heic", jfile)
res = convert_file(jfile, "jpg", jdir / "出力", Ctx())
check("Japanese path HEIC -> JPG", res and res[0].exists(), res[0].name if res else "")
jdoc = jdir / "報告書 2026.docx"
shutil.copy(samples / "sample.docx", jdoc)
res = convert_file(jdoc, "pdf", jdir / "出力", Ctx())
check("Japanese path DOCX -> PDF (Word)", res and res[0].exists(), res[0].name if res else "")

# 5. merge: image + PDF + Word document -> one PDF with bookmarks
jobs = [Job(samples / "sample.jpg", "pdf", id=1), Job(samples / "sample.pdf", "pdf", id=2),
        Job(samples / "sample.pptx", "pdf", id=3)]
merged = run_batch(jobs, out / "merge", merge_pdf=True)
with fitz.open(merged) as d:
    toc = [t[1] for t in d.get_toc()]
    check("merge 3 files", merged and d.page_count == 1 + 2 + 2, f"{d.page_count} pages, toc={toc}")
check("merge leaves only one file", [p.name for p in (out / "merge").iterdir()] == [merged.name],
      str([p.name for p in (out / "merge").iterdir()]))

# 6. CSV with ; delimiter and Windows-1252 encoding (European Excel export)
euro = work / "euro.csv"
euro.write_bytes("Name;Stadt;Betrag\nMüller;Köln;12,50\nJosé;Málaga;7\n".encode("cp1252"))
res = convert_file(euro, "json", out, Ctx())
txt = res[0].read_text(encoding="utf-8")
check("semicolon cp1252 CSV -> JSON", "Müller" in txt and "Köln" in txt and '"Stadt"' in txt, txt[:80].replace("\n", " "))

# 7. PDF compress: 'small' must shrink a PDF with a big photo
from PIL import Image  # noqa: E402
big = work / "big_photo.png"
import numpy as np  # noqa: E402
Image.fromarray((np.random.default_rng(1).random((3000, 4000, 3)) * 255).astype("uint8")).save(big)
photo_pdf = convert_file(big, "pdf", out / "c", Ctx("best"))[0]
small_pdf = convert_file(photo_pdf, "pdf", out / "c2", Ctx("small"))[0]
a, b = photo_pdf.stat().st_size, small_pdf.stat().st_size
check("PDF 'small' compression", b < a * 0.5, f"{a // 1024} KB -> {b // 1024} KB")

# 8. a 24-megapixel photo is converted quickly
t0 = time.time()
res = convert_file(big, "jpg", out / "big", Ctx("best"))
check("24 MP PNG -> JPG", res[0].exists() and time.time() - t0 < 30, f"{time.time() - t0:.1f}s")

# 9. CLI: folder input, unknown target, unsupported file
cli = [sys.executable, "-m", "uniconv"]
r = subprocess.run(cli + [str(jdir), "-t", "png", "-o", str(out / "cli")], capture_output=True,
                   text=True, encoding="utf-8", errors="replace", cwd=ROOT)
check("CLI folder (recursive)", "converted" in r.stdout and (out / "cli").exists(), r.stdout.strip().splitlines()[-1])
r = subprocess.run(cli + [str(samples / "sample.mp3"), "-t", "docx"], capture_output=True, text=True,
                   encoding="utf-8", errors="replace", cwd=ROOT)
check("CLI impossible target is refused", "SKIP" in r.stdout and r.returncode != 0, r.stdout.strip())

# 10. web pages and Markdown to PDF: wide content is scaled to fit, never cut off
import fitz  # noqa: E402
cells = "".join(f"<td>cell{i:02d}</td>" for i in range(24))
pages = {
    "wide.html": f"<body><div style='max-width:400px;margin:auto;overflow-x:auto'><table style='white-space:nowrap'><tr>{cells}</table></div>",
    "long.html": "<table style='white-space:nowrap'>" + f"<tr>{cells}</tr>" * 3000 + "</table>",
    "wide.md": "|" + "|".join(f"cell{i:02d}" for i in range(24)) + "|\n|" + "---|" * 24 + "\n",
}
for name, text in pages.items():
    (work / name).write_text(text, encoding="utf-8")
    t0 = time.time()
    with fitz.open(convert_file(work / name, "pdf", out / name.replace(".", "_"), Ctx("best"))[0]) as d:
        seen = [w for w in d[0].get_text("words") if w[4] in ("cell00", "cell23")]
        fits = {w[4] for w in seen} == {"cell00", "cell23"} and all(w[0] >= 0 and w[2] <= d[0].rect.width for w in seen)
        check(f"{name} -> PDF is not cut off", fits, f"{len(d)} pages, {time.time() - t0:.1f}s")
lines = "".join(f"<p>line{i:03d}</p>" for i in range(200))
(work / "scroll.html").write_text(
    "<body style='margin:0'><div style='height:100vh;overflow:hidden;display:flex;flex-direction:column'>"
    f"<div style='flex:1;min-height:0;overflow:auto'>{lines}</div><p>AFTER</p></div>", encoding="utf-8")
with fitz.open(convert_file(work / "scroll.html", "pdf", out / "scroll", Ctx("best"))[0]) as d:
    got = [w[4] for p in d for w in p.get_text("words")]
    check("scrolling box -> PDF has every line, in order", got == [f"line{i:03d}" for i in range(200)] + ["AFTER"],
          f"{len(got)} words, {len(d)} pages")
(work / "menu.html").write_text("<body><nav><a>Home</a> <a>Messages</a></nav><main><p>Hello</p></main>", encoding="utf-8")
txt = convert_file(work / "menu.html", "txt", out / "menu", Ctx("best"))[0].read_text(encoding="utf-8-sig")
check("web page menu -> TXT", {"Home", "Messages", "Hello"} <= set(txt.split()), " ".join(txt.split()))

# 11. a file that another program has locked: wait for it, then give up clearly
import threading  # noqa: E402
import win32con, win32file  # noqa: E402,E401
locked_csv = work / "locked.csv"
locked_csv.write_text("a,b\n1,2\n", encoding="utf-8")


def lock():
    return win32file.CreateFile(str(locked_csv), win32con.GENERIC_READ, 0, None, win32con.OPEN_EXISTING, 0, None)


held = lock()
threading.Timer(2, held.Close).start()
res = convert_file(locked_csv, "json", out / "lock", Ctx("best"))
check("file locked for 2 seconds", res[0].exists())
held = lock()
try:
    convert_file(locked_csv, "json", out / "lock", Ctx("best"))
    check("file that stays locked", False, "converted?")
except ConversionError as e:
    check("file that stays locked", "locked" in str(e), str(e))
held.Close()

ok = sum(r[0] for r in results)
print(f"\n{ok}/{len(results)} edge cases passed")
sys.exit(0 if ok == len(results) else 1)
