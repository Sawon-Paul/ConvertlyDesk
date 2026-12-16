"""Create one realistic sample file for every supported input format.

    python tests/make_samples.py [folder]      (default: tests/_samples)

Samples contain the tricky details a converter must handle: EXIF rotation,
transparency, animation, Japanese text, leading zeros in CSV, multi-sheet
workbooks, subtitles in video, 24-bit audio.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__import__("os").environ.get("UNICONV_ROOT") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(ROOT))

from uniconv.core import Tools, NOWIN  # noqa: E402
from uniconv import office  # noqa: E402

TEXT_EN = "Hello Universal Converter"
TEXT_JA = "こんにちは世界"


def ff(*args):
    subprocess.run([Tools.ffmpeg(), "-v", "error", "-y", *map(str, args)], check=True,
                   creationflags=NOWIN)


def make_images(d: Path):
    from PIL import Image, ImageDraw
    from pillow_heif import register_heif_opener
    register_heif_opener()
    base = Image.new("RGBA", (640, 480), (0, 0, 0, 0))
    dr = ImageDraw.Draw(base)
    for x in range(640):
        dr.line([(x, 0), (x, 300)], fill=(x * 255 // 640, 80, 255 - x * 255 // 640, 255))
    dr.ellipse((200, 250, 440, 470), fill=(255, 200, 0, 255))   # bottom part transparent
    dr.text((20, 20), TEXT_EN, fill=(255, 255, 255, 255))
    base.save(d / "sample.png")
    rgb = base.convert("RGB")
    # landscape pixels + EXIF "rotate 90 CW" -> a correct converter outputs 480x640
    exif = Image.Exif()
    exif[0x0112] = 6
    exif[0x010F] = "TestCam"
    rgb.save(d / "sample.jpg", quality=95, exif=exif.tobytes())
    shutil.copy(d / "sample.jpg", d / "sample.jpeg")
    shutil.copy(d / "sample.jpg", d / "sample.jfif")
    base.save(d / "sample.webp", quality=90)
    frames = [Image.new("RGB", (200, 150), c) for c in ("red", "green", "blue")]
    frames[0].save(d / "sample.gif", save_all=True, append_images=frames[1:], duration=300, loop=0)
    rgb.save(d / "sample.bmp")
    rgb.save(d / "sample.tiff", compression="tiff_lzw")
    shutil.copy(d / "sample.tiff", d / "sample.tif")
    base.save(d / "sample.ico", sizes=[(16, 16), (32, 32), (256, 256)])
    rgb.save(d / "sample.heic", quality=90)
    shutil.copy(d / "sample.heic", d / "sample.heif")
    rgb.save(d / "sample.avif", quality=80)
    rgb.save(d / "sample.tga")
    rgb.save(d / "sample.jp2")
    base.save(d / "sample.dds")
    rgb.save(d / "sample.ppm")
    rgb.convert("L").save(d / "sample.pgm")
    rgb.convert("1").save(d / "sample.pbm")
    rgb.save(d / "sample.pcx")
    # PSD: Pillow cannot write PSD, so build a minimal valid one by hand (RGB, raw)
    _write_psd(rgb.resize((64, 48)), d / "sample.psd")
    (d / "sample.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="200">'
        '<rect width="300" height="200" fill="#2a6"/><circle cx="150" cy="100" r="60" fill="#fc0"/>'
        f'<text x="20" y="40" font-size="24" fill="white">{TEXT_EN}</text></svg>', encoding="utf-8")


def _write_psd(img, path: Path):
    import struct
    w, h = img.size
    out = bytearray(b"8BPS" + struct.pack(">H6sHIIHH", 1, b"\0" * 6, 3, h, w, 8, 3))
    out += struct.pack(">I", 0) * 3  # color mode, resources, layers
    out += struct.pack(">H", 0)       # raw image data
    for band in img.split():
        out += band.tobytes()
    path.write_bytes(bytes(out))


def make_audio(d: Path):
    src = d / "_tone.wav"
    ff("-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-f", "lavfi", "-i",
       "sine=frequency=660:duration=3", "-filter_complex", "[0][1]amerge=inputs=2", "-ar", "44100",
       "-metadata", "title=Test Tone", src)
    plan = {"mp3": ["-c:a", "libmp3lame"], "wav": ["-c:a", "pcm_s16le"],
            "flac": ["-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24"],
            "aac": ["-c:a", "aac"], "m4a": ["-c:a", "aac"], "ogg": ["-c:a", "libvorbis"],
            "oga": ["-c:a", "libvorbis", "-f", "ogg"], "opus": ["-c:a", "libopus"],
            "wma": ["-c:a", "wmav2"], "aiff": ["-c:a", "pcm_s16be"], "aif": ["-c:a", "pcm_s16be", "-f", "aiff"],
            "amr": ["-c:a", "libopencore_amrnb", "-ar", "8000", "-ac", "1"],
            "ac3": ["-c:a", "ac3"], "mka": ["-c:a", "libopus"], "caf": ["-c:a", "alac"]}
    for ext, args in plan.items():
        ff("-i", src, *args, d / f"sample.{ext}")
    src.unlink()


def make_video(d: Path):
    srt = d / "_subs.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,500\nHello subtitles\n", encoding="utf-8")
    lav = ["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=2",
           "-f", "lavfi", "-i", "sine=frequency=440:duration=2"]
    plan = {
        "mp4": ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"],
        "m4v": ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-f", "mp4"],
        "mov": ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"],
        "avi": ["-c:v", "mpeg4", "-c:a", "libmp3lame"],
        "webm": ["-c:v", "libvpx-vp9", "-c:a", "libopus"],
        "flv": ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"],
        "wmv": ["-c:v", "wmv2", "-c:a", "wmav2"],
        "mpg": ["-c:v", "mpeg2video", "-c:a", "mp2"],
        "mpeg": ["-c:v", "mpeg1video", "-c:a", "mp2", "-f", "mpeg"],
        "3gp": ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "16000"],
        "ts": ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"],
        "mts": ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "ac3", "-f", "mpegts"],
        "m2ts": ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "ac3", "-f", "mpegts"],
        "vob": ["-c:v", "mpeg2video", "-c:a", "ac3", "-f", "vob"],
        "ogv": ["-c:v", "libtheora", "-c:a", "libvorbis"],
    }
    for ext, args in plan.items():
        ff(*lav, *args, "-shortest", d / f"sample.{ext}")
    # MKV with H.264 + AAC + a subtitle track -> tests smart remux & subtitle handling
    ff(*lav, "-i", srt, "-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264", "-pix_fmt",
       "yuv420p", "-c:a", "aac", "-c:s", "srt", "-shortest", d / "sample.mkv")
    srt.unlink()


def make_documents(d: Path):
    import docx
    from docx.shared import Inches
    doc = docx.Document()
    doc.add_heading("Test Document", 1)
    doc.add_paragraph(f"{TEXT_EN}. {TEXT_JA}.")
    t = doc.add_table(rows=3, cols=2)
    t.style = "Table Grid"
    for r, (a, b) in enumerate([("Name", "Value"), ("alpha", "1"), ("beta", "2")]):
        t.cell(r, 0).text, t.cell(r, 1).text = a, b
    doc.add_picture(str(d / "sample.png"), width=Inches(2))
    doc.add_page_break()
    doc.add_heading("Second page", 2)
    doc.add_paragraph("More text on page two.")
    doc.save(d / "sample.docx")
    for fmt, code in (("doc", 0), ("odt", 23), ("rtf", 6), ("docm", 13), ("dotx", 14),
                      ("pdf", 17), ("xps", 18)):
        office.call(_word_save, str(d / "sample.docx"), str(d / f"sample.{fmt}"), code)

    (d / "sample.txt").write_text(f"{TEXT_EN}\n\nSecond paragraph: {TEXT_JA}\nline two\n",
                                  encoding="utf-8")
    md = (f"# Test Markdown\n\n{TEXT_EN}. **Bold** and *italic*. {TEXT_JA}\n\n"
          "| Name | Value |\n|---|---|\n| alpha | 1 |\n| beta | 2 |\n\n"
          "![picture](sample.png)\n\n- item one\n- item two\n")
    (d / "sample.md").write_text(md, encoding="utf-8")
    (d / "sample.markdown").write_text(md, encoding="utf-8")
    html = (f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>Test</title></head><body>"
            f"<h1>Test HTML</h1><p>{TEXT_EN}. {TEXT_JA}</p><img src='sample.png' width='200'>"
            "<table border='1'><tr><th>Name</th><th>Value</th></tr><tr><td>alpha</td><td>1</td></tr></table>"
            "</body></html>")
    (d / "sample.html").write_text(html, encoding="utf-8")
    (d / "sample.htm").write_text(html, encoding="utf-8")
    subprocess.run([Tools.pandoc(), str(d / "sample.md"), "-o", str(d / "sample.epub"),
                    "--metadata=title:Sample", f"--resource-path={d}"], check=True,
                   creationflags=NOWIN)
    # comic book: zip of images; FictionBook: small XML
    with zipfile.ZipFile(d / "sample.cbz", "w") as z:
        z.write(d / "sample.png", "001.png")
        z.write(d / "sample.jpg", "002.jpg")
    (d / "sample.fb2").write_text(
        '<?xml version="1.0" encoding="utf-8"?><FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">'
        f'<body><section><title><p>Chapter 1</p></title><p>{TEXT_EN}</p></section></body></FictionBook>',
        encoding="utf-8")


def _word_save(w, src, dst, code):
    app = w.app("Word")
    doc = app.Documents.Open(src, ReadOnly=True, AddToRecentFiles=False, Visible=False)
    try:
        if code == 17:
            doc.ExportAsFixedFormat(dst, 17)
        else:
            doc.SaveAs2(dst, FileFormat=code)
    finally:
        doc.Close(SaveChanges=0)


def _ppt_make(w, folder):
    app = w.app("PowerPoint")
    pres = app.Presentations.Add(WithWindow=False)
    try:
        for i, title in enumerate(("Test Presentation", "Second slide"), 1):
            s = pres.Slides.Add(i, 2)  # ppLayoutText
            s.Shapes(1).TextFrame.TextRange.Text = title
            s.Shapes(2).TextFrame.TextRange.Text = f"{TEXT_EN}\r{TEXT_JA}"
        for ext, code in (("pptx", 24), ("ppt", 1), ("odp", 35), ("ppsx", 28), ("pps", 7), ("pptm", 25)):
            pres.SaveCopyAs(str(Path(folder) / f"sample.{ext}"), code)
    finally:
        pres.Close()


def _excel_save(w, src, dst, code):
    app = w.app("Excel")
    wb = app.Workbooks.Open(src, ReadOnly=True)
    try:
        wb.SaveAs(dst, code)
    finally:
        wb.Close(SaveChanges=False)


def make_data(d: Path):
    import pandas as pd
    rows = [["zip", "name", "amount", "date"],
            ["00123", "Ünïcödé café", "12.5", "2026-01-05"],
            ["04567", TEXT_JA, "7", "2026-02-10"],
            ["98765", 'comma, "quoted"', "1000", "2026-03-15"]]
    with open(d / "sample.csv", "w", encoding="utf-8", newline="") as f:
        import csv
        csv.writer(f).writerows(rows)
    with open(d / "sample.tsv", "w", encoding="utf-8", newline="") as f:
        import csv
        csv.writer(f, delimiter="\t").writerows(rows)
    df1 = pd.DataFrame(rows[1:], columns=rows[0])
    df1["amount"] = df1["amount"].astype(float)
    df2 = pd.DataFrame({"product": ["pen", "book"], "qty": [3, 5]})
    with pd.ExcelWriter(d / "sample.xlsx") as xw:
        df1.to_excel(xw, sheet_name="Orders", index=False)
        df2.to_excel(xw, sheet_name="Stock", index=False)
    with pd.ExcelWriter(d / "sample.ods", engine="odf") as xw:
        df1.to_excel(xw, sheet_name="Orders", index=False)
        df2.to_excel(xw, sheet_name="Stock", index=False)
    office.call(_excel_save, str(d / "sample.xlsx"), str(d / "sample.xls"), 56)
    office.call(_excel_save, str(d / "sample.xlsx"), str(d / "sample.xlsm"), 52)
    (d / "sample.json").write_text(json.dumps(
        [{"id": 1, "name": "alpha", "info": {"city": "Tokyo", "tags": 2}},
         {"id": 2, "name": TEXT_JA, "info": {"city": "Osaka", "tags": 5}}],
        ensure_ascii=False, indent=2), encoding="utf-8")
    (d / "sample.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?><items><item><id>1</id><name>alpha</name></item>'
        f'<item><id>2</id><name>{TEXT_JA}</name></item></items>', encoding="utf-8")


def main(folder: Path) -> Path:
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    for step in (make_images, make_audio, make_video, make_documents, make_data):
        print("making", step.__name__[5:], flush=True)
        step(folder)
    print("making presentations", flush=True)
    office.call(_ppt_make, str(folder))
    office.shutdown()
    print(f"{len(list(folder.iterdir()))} samples in {folder}")
    return folder


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "tests" / "_samples")
