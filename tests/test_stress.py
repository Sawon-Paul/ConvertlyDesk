"""Stress and odd-file tests: huge files, big batches, weird and broken inputs.

    python tests/test_stress.py WORK_DIR [--part odd|large|many|all] [--mov FILE] [--movie FILE]

Every case either has to produce a valid, faithful output, or fail quickly with
a clear message. Nothing may hang, crash, or leave half-written files behind.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__import__("os").environ.get("UNICONV_ROOT") or Path(__file__).resolve().parents[1])
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]

import uniconv  # noqa: E402
from uniconv import Job, run_batch, ext_of  # noqa: E402
from uniconv.core import Tools, NOWIN  # noqa: E402
from test_matrix import validate, ffprobe  # noqa: E402

RESULTS: list[tuple[str, str, str]] = []  # (verdict, name, detail)
JP = "日本語のテキストです。こんにちは世界、変換テスト。"


def ff(*args):
    subprocess.run([Tools.ffmpeg(), "-v", "error", "-y", *map(str, args)], check=True,
                   creationflags=NOWIN)


def convert(src: Path, target: str, out: Path, quality="best", cancel=None, timeout=None):
    j = Job(Path(src), target)
    t0 = time.time()
    ev = cancel or threading.Event()
    if timeout:
        threading.Timer(timeout, ev.set).start()
    run_batch([j], out, quality, cancel=ev)
    j.seconds = time.time() - t0
    return j


def expect_ok(name, src, target, out, check=None, quality="best", max_s=None):
    j = convert(src, target, out, quality)
    if j.status != "done":
        RESULTS.append(("FAIL", name, f"{j.status}: {j.error} [{j.seconds:.1f}s]"))
    else:
        try:
            note = validate(j.outputs[0], Path("x.none"))
            if check:
                note += " | " + (check(j.outputs) or "")
            if max_s and j.seconds > max_s:
                RESULTS.append(("SLOW", name, f"{note} [{j.seconds:.1f}s > {max_s}s]"))
            else:
                RESULTS.append(("ok", name, f"{note} [{j.seconds:.1f}s]"))
        except Exception as e:  # noqa: BLE001
            RESULTS.append(("BAD", name, f"{e} [{j.seconds:.1f}s]"))
    print(f"{RESULTS[-1][0]:4} {name}: {RESULTS[-1][2]}", flush=True)
    return j


def expect_clear_fail(name, src, target, out, max_s=20):
    """Must fail, fast, with a readable message and no output left behind."""
    before = set(Path(out).glob("*")) if Path(out).exists() else set()
    j = convert(src, target, out)
    after = set(Path(out).glob("*")) if Path(out).exists() else set()
    leftovers = after - before
    if j.status == "done":
        verdict, detail = "ok?", f"converted anyway -> {[o.name for o in j.outputs]}"
    elif leftovers:
        verdict, detail = "BAD", f"left files {[p.name for p in leftovers]}: {j.error}"
    elif j.seconds > max_s:
        verdict, detail = "SLOW", f"{j.error} [{j.seconds:.1f}s]"
    else:
        verdict, detail = "ok", f"refused: {j.error[:160]} [{j.seconds:.1f}s]"
    RESULTS.append((verdict, name, detail))
    print(f"{verdict:4} {name}: {detail}", flush=True)
    return j


def text_of(p: Path) -> str:
    if ext_of(p) == "pdf":
        import fitz
        with fitz.open(p) as d:
            return "".join(pg.get_text() for pg in d)
    if ext_of(p) == "docx":
        import docx
        return "\n".join(par.text for par in docx.Document(str(p)).paragraphs)
    return p.read_bytes().decode("utf-8-sig", errors="replace")


def has(s):
    def chk(outs):
        t = text_of(outs[0])
        assert s in t, f"{s!r} missing; got {t[:80]!r}"
        return f"contains {s[:12]!r}"
    return chk


def img_size(outs):
    from PIL import Image
    uniconv.images.has_pillow()
    with Image.open(outs[0]) as im:
        return f"{im.size[0]}x{im.size[1]} {im.mode} frames={getattr(im, 'n_frames', 1)}"


# ======================================================================= odd
def part_odd(w: Path):
    src, out = w / "odd_in", w / "odd_out"
    src.mkdir(parents=True, exist_ok=True)
    from PIL import Image, ImageDraw
    import fitz

    # ---- text encodings
    (src / "shiftjis.txt").write_bytes((JP + "\r\n\r\n二段落目。\r\n").encode("cp932"))
    (src / "shiftjis.md").write_bytes(("# 見出し\n\n" + JP + "\n\n| 列 | 値 |\n|---|---|\n| あ | 1 |\n").encode("cp932"))
    (src / "shiftjis.csv").write_bytes(("名前,点数\n山田,90\n佐藤,85\n").encode("cp932"))
    (src / "cp1252.md").write_bytes("# Café menu\n\nCrème brûlée – 5€\n".encode("cp1252"))
    (src / "utf16.txt").write_bytes(("UTF-16 text " + JP).encode("utf-16"))
    for f, t, s in [("shiftjis.txt", "pdf", "こんにちは世界"), ("shiftjis.txt", "docx", "こんにちは世界"),
                    ("shiftjis.txt", "md", "こんにちは世界"), ("shiftjis.md", "html", "見出し"),
                    ("shiftjis.md", "pdf", "見出し"), ("shiftjis.md", "docx", "見出し"),
                    ("shiftjis.csv", "json", "山田"), ("shiftjis.csv", "xlsx", None),
                    ("cp1252.md", "html", "Crème brûlée"), ("cp1252.md", "pdf", "Crème"),
                    ("utf16.txt", "pdf", "こんにちは世界"), ("utf16.txt", "docx", "こんにちは世界")]:
        expect_ok(f"encoding {f} -> {t}", src / f, t, out, has(s) if s else None)

    # ---- web content that points at unreachable servers (must not hang)
    dead = "http://10.255.255.1/missing"
    (src / "remote.md").write_text(f"# Remote image\n\n![pic]({dead}.png)\n\nBody text here.\n", "utf-8")
    (src / "remote.html").write_text(
        f"<html><head><link rel='stylesheet' href='{dead}.css'><script src='{dead}.js'></script></head>"
        f"<body><h1>Remote</h1><img src='{dead}.png'><p>Body text here.</p></body></html>", "utf-8")
    for f in ("remote.md", "remote.html"):
        for t in ("pdf", "docx", "html" if f.endswith("md") else "md"):
            expect_ok(f"offline links {f} -> {t}", src / f, t, out, has("Body text"), max_s=45)

    # ---- empty / broken / mislabelled files
    for e in ("jpg", "png", "mp4", "mp3", "pdf", "docx", "xlsx", "pptx", "csv", "json", "md", "txt", "svg", "heic"):
        (src / f"empty.{e}").write_bytes(b"")
    for e, t in [("jpg", "png"), ("png", "jpg"), ("mp4", "mp3"), ("mp3", "wav"), ("pdf", "docx"),
                 ("docx", "pdf"), ("xlsx", "csv"), ("pptx", "pdf"), ("csv", "json"), ("json", "csv"),
                 ("md", "pdf"), ("txt", "pdf"), ("svg", "png"), ("heic", "jpg")]:
        expect_clear_fail(f"empty .{e} -> {t}", src / f"empty.{e}", t, out)

    im = Image.new("RGB", (300, 200), "orange")
    im.save(src / "really_png.jpg", "PNG")
    im.save(src / "really_jpg.png", "JPEG")
    expect_ok("PNG data named .jpg -> webp", src / "really_png.jpg", "webp", out, img_size)
    expect_ok("JPEG data named .png -> jpg", src / "really_jpg.png", "jpg", out, img_size)
    d = fitz.open(); d.new_page().insert_text((72, 72), "pdf in disguise"); d.save(src / "really_pdf.txt"); d.close()
    expect_ok("PDF data named .txt -> docx (garbage in is allowed)", src / "really_pdf.txt", "docx", out)
    (src / "random.mp4").write_bytes(os.urandom(200_000))
    expect_clear_fail("random bytes .mp4 -> mp3", src / "random.mp4", "mp3", out)
    (src / "trunc.docx").write_bytes((Path(__file__).resolve().parents[1] / "README.md").read_bytes()[:500])
    expect_clear_fail("not-a-zip .docx -> pdf", src / "trunc.docx", "pdf", out, max_s=60)

    # ---- names and paths
    for name in ("UPPER.JPG", "😀 emoji photo.png", "名前 with spaces & (brackets) [1].png",
                 ("long" * 45) + ".png"):
        im.save(src / name, "JPEG" if name.endswith("JPG") else "PNG")
        expect_ok(f"name {name[:30]} -> webp", src / name, "webp", out, img_size)
    deep = src
    while len(str(deep)) < 280:
        deep = deep / "very_long_folder_name_part"
    os.makedirs("\\\\?\\" + str(deep), exist_ok=True)
    im.save("\\\\?\\" + str(deep / "deep.png"))
    expect_ok("path over 260 chars -> jpg", deep / "deep.png", "jpg", deep)
    expect_clear_fail("output to protected folder", src / "UPPER.JPG", "png", Path(r"C:\Windows\uniconv_no_access"))

    # ---- images: odd modes and sizes
    Image.new("CMYK", (400, 300), (0, 255, 255, 0)).save(src / "cmyk.jpg")
    Image.new("I;16", (400, 300), 40000).save(src / "gray16.png")
    Image.new("LA", (400, 300), (128, 100)).save(src / "graya.png")
    p = Image.new("P", (400, 300), 0); p.putpalette([255, 0, 0] * 256); p.info["transparency"] = 0
    p.save(src / "palette_transparent.png", transparency=0)
    Image.new("1", (400, 300), 1).save(src / "bilevel.tiff")
    Image.new("RGB", (1, 1), "red").save(src / "onepixel.png")
    Image.new("RGB", (30000, 20), "blue").save(src / "panorama_30000x20.png")
    frames = [Image.new("RGB", (200, 120), c) for c in ("red", "green", "blue")]
    frames[0].save(src / "multipage.tiff", save_all=True, append_images=frames[1:])
    frames[0].save(src / "animated.png", save_all=True, append_images=frames[1:], duration=200, loop=0)
    for f, ts in [("cmyk.jpg", ["png", "webp", "avif", "pdf"]), ("gray16.png", ["jpg", "webp", "heic", "avif"]),
                  ("graya.png", ["jpg", "ico", "bmp"]), ("palette_transparent.png", ["jpg", "webp", "gif", "ico"]),
                  ("bilevel.tiff", ["jpg", "png", "pdf"]), ("onepixel.png", ["ico", "jpg", "avif", "heic", "pdf"]),
                  ("panorama_30000x20.png", ["webp", "jpg", "ico", "avif", "heic", "pdf"]),
                  ("multipage.tiff", ["pdf", "png", "gif"]), ("animated.png", ["gif", "webp"])]:
        for t in ts:
            expect_ok(f"image {f} -> {t}", src / f, t, out, img_size if t not in ("pdf", "mp4") else None)
    import fitz as _f
    for t in ("pdf",):
        j = convert(src / "multipage.tiff", t, out)
        if j.status == "done":
            with _f.open(j.outputs[0]) as dd:
                n = dd.page_count
            RESULTS.append(("ok" if n == 3 else "BAD", "multipage TIFF keeps all pages in PDF", f"{n} pages"))
            print(RESULTS[-1], flush=True)

    # ---- PDFs: encrypted (owner only), rotated, mixed sizes, forms, broken xref
    d = fitz.open()
    pg = d.new_page(); pg.insert_text((72, 72), "Owner password only, opens without a password")
    d.save(src / "owner_only.pdf", encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="")
    d.close()
    d = fitz.open()
    for i, (wd, ht) in enumerate([(595, 842), (842, 595), (300, 300), (1191, 1684)]):
        pg = d.new_page(width=wd, height=ht); pg.insert_text((40, 60), f"Page {i + 1} size {wd}x{ht}")
    d[0].set_rotation(90)
    pg = d[2]
    wdg = fitz.Widget(); wdg.field_name = "name"; wdg.field_type = fitz.PDF_WIDGET_TYPE_TEXT
    wdg.rect = fitz.Rect(40, 100, 250, 130); wdg.field_value = "Filled form value"; pg.add_widget(wdg)
    d.save(src / "mixed.pdf"); d.close()
    raw = (src / "mixed.pdf").read_bytes()
    (src / "broken_xref.pdf").write_bytes(raw.replace(b"startxref", b"startxrXX"))
    for f, t, s in [("owner_only.pdf", "txt", "Owner password"), ("owner_only.pdf", "docx", "Owner password"),
                    ("mixed.pdf", "txt", "Page 4"), ("mixed.pdf", "png", None), ("mixed.pdf", "docx", "Page 2"),
                    ("mixed.pdf", "pdf", None), ("broken_xref.pdf", "txt", "Page 1"),
                    ("broken_xref.pdf", "png", None)]:
        expect_ok(f"pdf {f} -> {t}", src / f, t, out, has(s) if s else None)

    # ---- spreadsheets / data
    import openpyxl
    from openpyxl.utils import get_column_letter  # noqa: F401
    import datetime as dt
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "<Draft>"
    ws.append(["Item", "Qty", "Price", "Total", "Date"])
    for i in range(1, 6):
        ws.append([f"Item {i}", i, 9.99, f"=B{i + 1}*C{i + 1}", dt.date(2026, 12, i)])
    ws.merge_cells("A8:C8"); ws["A8"] = "Merged note"
    wb.create_sheet('say "hi" | ok').append(["x"])
    wb.save(src / "tricky.xlsx")
    for t in ("csv", "json", "pdf", "ods", "html", "md", "xml"):
        expect_ok(f"xlsx (formulas, dates, odd sheet names) -> {t}", src / "tricky.xlsx", t, out)
    (src / "quotes.csv").write_text('id,comment\n1,"line one\nline two"\n2,"she said ""hi"""\n', "utf-8")
    (src / "headeronly.csv").write_text("a,b,c\n", "utf-8")
    (src / "ragged.csv").write_text("a,b,c\n1,2\n3,4,5,6\n", "utf-8")
    (src / "onecol.csv").write_text("name\nalpha\nbeta\ngamma\n", "utf-8")
    (src / "nested.json").write_text(json.dumps([{"a": 1, "b": {"c": [1, 2], "d": None}}, {"a": 2}]), "utf-8")
    (src / "arrays.json").write_text("[[1,2,3],[4,5,6]]", "utf-8")
    (src / "scalar.json").write_text("42", "utf-8")
    (src / "emptylist.json").write_text("[]", "utf-8")
    (src / "invalid.json").write_text("{not json", "utf-8")
    expect_ok("csv with newlines and quotes -> json", src / "quotes.csv", "json", out, has("line two"))
    expect_ok("csv with newlines and quotes -> xlsx", src / "quotes.csv", "xlsx", out)
    expect_ok("csv header only -> xlsx", src / "headeronly.csv", "xlsx", out)
    expect_ok("csv ragged rows -> json", src / "ragged.csv", "json", out)
    expect_ok("csv one column -> json", src / "onecol.csv", "json", out, has("gamma"))
    expect_ok("json nested -> csv", src / "nested.json", "csv", out)
    expect_ok("json array of arrays -> xlsx", src / "arrays.json", "xlsx", out)
    expect_clear_fail("json scalar -> csv", src / "scalar.json", "csv", out)
    expect_ok("json empty list -> csv (empty table)", src / "emptylist.json", "xlsx", out)
    expect_clear_fail("json invalid -> csv", src / "invalid.json", "csv", out)

    # ---- Word documents with tracked changes, comments, footnotes (made by Word)
    try:
        import pythoncom, win32com.client  # noqa: E401
        pythoncom.CoInitialize()
        wd = win32com.client.DispatchEx("Word.Application"); wd.Visible = False
        try:
            doc = wd.Documents.Add()
            doc.Content.Text = "Original paragraph about apples."
            doc.TrackRevisions = True
            doc.Content.InsertAfter(" Inserted tracked sentence.")
            doc.Comments.Add(doc.Paragraphs(1).Range, "A reviewer comment")
            doc.Footnotes.Add(Range=doc.Paragraphs(1).Range.Characters(5), Text="Footnote text here")
            doc.SaveAs2(str(src / "tracked.docx"), 16); doc.Close(False)
        finally:
            wd.Quit()
        for t in ("pdf", "md", "html", "txt", "odt"):
            expect_ok(f"docx tracked/comments/footnotes -> {t}", src / "tracked.docx", t, out,
                      has("apples") if t != "odt" else None)
    except Exception as e:  # noqa: BLE001
        RESULTS.append(("FAIL", "make tracked.docx", str(e)))

    # ---- audio / video oddities
    ff("-f", "lavfi", "-i", "sine=f=440:d=4:sample_rate=48000", "-af", "aformat=channel_layouts=7.1",
       "-c:a", "pcm_s16le", src / "surround71.wav")
    ff("-f", "lavfi", "-i", "sine=f=440:d=4:sample_rate=96000", "-c:a", "pcm_s24le", src / "hires96k.wav")
    ff("-f", "lavfi", "-i", "sine=f=440:d=4:sample_rate=8000", "-ac", "1", src / "mono8k.wav")
    for f in ("surround71.wav", "hires96k.wav", "mono8k.wav"):
        for t in ("mp3", "wma", "opus", "aac", "ogg", "m4a", "flac"):
            expect_ok(f"audio {f} -> {t}", src / f, t, out)
    ff("-f", "lavfi", "-i", "testsrc2=s=1921x1081:d=3", "-f", "lavfi", "-i", "sine=d=3",
       "-c:v", "libx264", "-pix_fmt", "yuv444p", "-shortest", src / "odd_1921x1081_444.mp4")
    ff("-f", "lavfi", "-i", "testsrc2=s=640x360:d=3", "-c:v", "libx265", "-pix_fmt", "yuv420p10le",
       "-x265-params", "log-level=error", "-color_trc", "arib-std-b67", "-color_primaries", "bt2020",
       "-colorspace", "bt2020nc", src / "hdr10bit.mkv")
    ff("-f", "lavfi", "-i", "testsrc2=s=320x240:d=3", "-f", "lavfi", "-i", "sine=f=300:d=3",
       "-f", "lavfi", "-i", "sine=f=600:d=3", "-f", "lavfi", "-i", "sine=f=900:d=3",
       "-map", "0", "-map", "1", "-map", "2", "-map", "3", "-c:v", "libx264", "-c:a", "aac",
       src / "three_audio.mkv")
    ff("-f", "lavfi", "-i", "sine=d=3", "-c:a", "aac", src / "audio_only.mp4")
    for f, t in [("odd_1921x1081_444.mp4", "mp4"), ("odd_1921x1081_444.mp4", "avi"),
                 ("odd_1921x1081_444.mp4", "webm"), ("odd_1921x1081_444.mp4", "gif"),
                 ("hdr10bit.mkv", "mp4"), ("hdr10bit.mkv", "gif"), ("hdr10bit.mkv", "avi"),
                 ("audio_only.mp4", "mp3"), ("audio_only.mp4", "m4a")]:
        expect_ok(f"video {f} -> {t}", src / f, t, out)
    j = expect_ok("video 3 audio tracks mkv -> mp4", src / "three_audio.mkv", "mp4", out)
    if j.status == "done":
        n = sum(s["codec_type"] == "audio" for s in ffprobe(j.outputs[0])["streams"])
        RESULTS.append(("ok" if n == 3 else "BAD", "  all 3 audio tracks kept", f"{n} tracks"))
        print(RESULTS[-1], flush=True)
    expect_clear_fail("audio-only mp4 -> mkv (no video)", src / "audio_only.mp4", "mkv", out)

    # ---- the same file twice into one folder at the same time: no clobbering
    jobs = [Job(src / "cmyk.jpg", "png", id=i) for i in range(4)]
    run_batch(jobs, out / "dupes", "best")
    names = sorted(o.name for j in jobs for o in j.outputs)
    ok = len(set(names)) == 4 and all(j.status == "done" for j in jobs)
    RESULTS.append(("ok" if ok else "BAD", "same file x4 at once -> unique names", str(names)))
    print(RESULTS[-1], flush=True)


# ======================================================================= large
SECTIONS: set[str] = set()


def want(name: str) -> bool:
    return not SECTIONS or name in SECTIONS


def part_large(w: Path, mov: Path | None, movie: Path | None):
    src, out = w / "large_in", w / "large_out"
    src.mkdir(parents=True, exist_ok=True)
    import fitz
    from PIL import Image, ImageDraw

    if want("pdf"):
        # 400-page PDF with text and a picture on every page
        pdf = src / "book_400p.pdf"
        if not pdf.exists():
            pic = Image.new("RGB", (800, 500)); dr = ImageDraw.Draw(pic)
            for i in range(0, 800, 20):
                dr.line((i, 0, 800 - i, 500), fill=(i % 255, 100, 200), width=3)
            pic.save(src / "pic.jpg", quality=90)
            d = fitz.open()
            para = ("The quick brown fox jumps over the lazy dog. " * 12).strip()
            for i in range(400):
                pg = d.new_page()
                pg.insert_textbox(fitz.Rect(60, 60, 535, 400), f"Chapter {i + 1}\n\n{para}\n\n{para}", fontsize=10)
                pg.insert_image(fitz.Rect(100, 420, 495, 670), filename=src / "pic.jpg")
            d.save(pdf, deflate=True); d.close()
        expect_ok("400-page PDF -> txt", pdf, "txt", out, has("Chapter 400"), max_s=30)
        expect_ok("400-page PDF -> docx", pdf, "docx", out, has("Chapter 400"), max_s=600)
        expect_ok("400-page PDF -> md", pdf, "md", out, has("Chapter 400"), max_s=120)
        expect_ok("400-page PDF -> pdf (small)", pdf, "pdf", out, quality="small", max_s=120)
        j = expect_ok("400-page PDF -> png pages", pdf, "png", out, max_s=600)
        if j.status == "done":
            RESULTS.append(("ok" if len(j.outputs) == 400 else "BAD", "  one PNG per page", f"{len(j.outputs)} files"))

    if want("docx"):
        # 300-page Word document
        import docx
        dx = src / "report_300p.docx"
        if not dx.exists():
            doc = docx.Document()
            for i in range(300):
                doc.add_heading(f"Section {i + 1}", 1)
                for _ in range(4):
                    doc.add_paragraph("Lorem ipsum dolor sit amet, consectetur adipiscing elit, sed do eiusmod "
                                      "tempor incididunt ut labore et dolore magna aliqua. " * 3)
                t = doc.add_table(rows=4, cols=4); t.style = "Table Grid"
                for r in t.rows:
                    for c in r.cells:
                        c.text = "cell"
                doc.add_page_break()
            doc.save(dx)
        for t, mx in (("pdf", 300), ("md", 120), ("html", 120), ("txt", 120), ("odt", 300), ("doc", 300)):
            expect_ok(f"300-page DOCX -> {t}", dx, t, out, has("Section 300") if t in ("pdf", "md", "html", "txt") else None, max_s=mx)

    if want("csv"):
        # 200,000-row CSV
        csvp = src / "sales_200k.csv"
        if not csvp.exists():
            rnd = random.Random(1)
            with open(csvp, "w", encoding="utf-8", newline="") as f:
                f.write("order_id,date,customer,region,product,qty,price,total\n")
                for i in range(200_000):
                    q, p = rnd.randint(1, 9), round(rnd.uniform(1, 500), 2)
                    f.write(f"{i:07d},2026-{rnd.randint(1, 12):02d}-{rnd.randint(1, 28):02d},Customer {rnd.randint(1, 5000)},"
                            f"{rnd.choice(['North', 'South', 'East', 'West'])},Product {rnd.randint(1, 300)},{q},{p},{q * p:.2f}\n")
        for t, mx in (("xlsx", 180), ("json", 60), ("tsv", 60), ("xml", 120), ("html", 120), ("md", 120), ("ods", 600), ("xls", 300), ("pdf", 600)):
            expect_ok(f"200k-row CSV -> {t}", csvp, t, out, has("0199999") if t in ("json", "tsv", "xml", "html", "md") else None, max_s=mx)

    if want("images"):
        # very large pictures
        for name, size in (("photo_100mp.png", (12000, 8400)), ("photo_200mp.png", (16000, 12500))):
            p = src / name
            if not p.exists():
                im = Image.radial_gradient("L").resize(size).convert("RGB")
                im.save(p, compress_level=1)
                del im
            for t, mx in (("jpg", 60), ("webp", 120), ("avif", 300), ("heic", 300), ("pdf", 60), ("tiff", 60), ("ico", 60)):
                expect_ok(f"{name} -> {t}", p, t, out, img_size if t != "pdf" else None, max_s=mx)

    if want("audio"):
        # 1-hour WAV
        wav = src / "hour.wav"
        if not wav.exists():
            ff("-f", "lavfi", "-i", "sine=f=330:d=3600:sample_rate=44100", "-ac", "2", wav)
        for t, mx in (("mp3", 240), ("flac", 240), ("opus", 240), ("m4a", 240)):
            expect_ok(f"1-hour WAV ({wav.stat().st_size >> 20} MB) -> {t}", wav, t, out, max_s=mx)

    if want("pptx"):
        # 150-slide PowerPoint (made by PowerPoint)
        pp = src / "deck_150.pptx"
        if not pp.exists():
            import pythoncom, win32com.client  # noqa: E401
            pythoncom.CoInitialize()
            app = win32com.client.DispatchEx("PowerPoint.Application")
            try:
                pres = app.Presentations.Add(False)
                for i in range(150):
                    s = pres.Slides.Add(i + 1, 2)
                    s.Shapes(1).TextFrame.TextRange.Text = f"Slide {i + 1}"
                    s.Shapes(2).TextFrame.TextRange.Text = "Point one\rPoint two\rPoint three"
                pres.SaveAs(str(pp)); pres.Close()
            finally:
                app.Quit()
        expect_ok("150-slide PPTX -> pdf", pp, "pdf", out, has("Slide 150"), max_s=180)
        j = expect_ok("150-slide PPTX -> png", pp, "png", out, max_s=600)
        if j.status == "done":
            RESULTS.append(("ok" if len(j.outputs) == 150 else "BAD", "  one PNG per slide", f"{len(j.outputs)} files"))

    if want("video"):
        # real phone video and a full-length movie
        if mov and mov.exists():
            for t, mx in (("mp4", 60), ("mp3", 60), ("mkv", 60), ("gif", 900), ("mov", 3600)):
                expect_ok(f"real {mov.name} ({mov.stat().st_size >> 20} MB 4K HEVC) -> {t}", mov, t, out, max_s=mx)
        if movie and movie.exists():
            mb = movie.stat().st_size >> 20
            expect_ok(f"movie {mb} MB, 3h -> mp3", movie, "mp3", out, max_s=900)
            expect_ok(f"movie {mb} MB, 3h -> mp4 (remux)", movie, "mp4", out, max_s=900)
            # cancel a long encode: must stop quickly and leave nothing behind
            cdir = out / "cancel"; cdir.mkdir(parents=True, exist_ok=True)
            ev = threading.Event()
            j = Job(movie, "webm")
            th = threading.Thread(target=run_batch, args=([j], cdir, "best"), kwargs={"cancel": ev})
            th.start(); time.sleep(8); t0 = time.time(); ev.set(); th.join(60)
            left = list(cdir.iterdir())
            ok = j.status == "cancelled" and not left and time.time() - t0 < 5
            RESULTS.append(("ok" if ok else "BAD", "cancel 3h movie -> webm after 8s",
                            f"status={j.status} stop={time.time() - t0:.1f}s leftovers={[p.name for p in left]}"))
            print(RESULTS[-1], flush=True)


# ======================================================================= many
def part_many(w: Path):
    src, out = w / "many_in", w / "many_out"
    src.mkdir(parents=True, exist_ok=True)
    from PIL import Image
    files = sorted(src.glob("*.jpg"))
    if len(files) < 600:
        for i in range(600):
            Image.new("RGB", (1200, 900), ((i * 7) % 255, (i * 13) % 255, 120)).save(src / f"img_{i:04d}.jpg", quality=85)
        files = sorted(src.glob("*.jpg"))
    jobs = [Job(f, "webp", id=i) for i, f in enumerate(files)]
    t0 = time.time()
    run_batch(jobs, out, "balanced")
    dt = time.time() - t0
    done = sum(j.status == "done" for j in jobs)
    outs = len(list(out.glob("*.webp")))
    RESULTS.append(("ok" if done == 600 and outs == 600 else "BAD", "600 photos -> webp in one batch",
                    f"{done} done, {outs} files, {dt:.1f}s ({600 / dt:.0f}/s)"))
    print(RESULTS[-1], flush=True)
    # mixed batch with merge-to-PDF of 60 assorted files
    mix = files[:50]
    jobs = [Job(f, "pdf", id=i) for i, f in enumerate(mix)]
    t0 = time.time()
    merged = run_batch(jobs, out / "merge", "balanced", merge_pdf=True)
    import fitz
    n = fitz.open(merged).page_count if merged else 0
    RESULTS.append(("ok" if n == 50 else "BAD", "merge 50 files into one PDF", f"{n} pages in {time.time() - t0:.1f}s"))
    print(RESULTS[-1], flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("work")
    ap.add_argument("--part", default="all")
    ap.add_argument("--mov")
    ap.add_argument("--movie")
    ap.add_argument("--sections", default="", help="large part only: pdf,docx,csv,images,audio,pptx,video")
    a = ap.parse_args()
    w = Path(a.work)
    SECTIONS.update(x for x in a.sections.split(",") if x)
    t0 = time.time()
    if a.part in ("odd", "all"):
        part_odd(w)
    if a.part in ("many", "all"):
        part_many(w)
    if a.part in ("large", "all"):
        part_large(w, Path(a.mov) if a.mov else None, Path(a.movie) if a.movie else None)
    bad = [r for r in RESULTS if r[0] not in ("ok",)]
    print(f"\n==== {len(RESULTS) - len(bad)}/{len(RESULTS)} ok in {time.time() - t0:.0f}s")
    for r in bad:
        print(f"  {r[0]:4} {r[1]}: {r[2]}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
