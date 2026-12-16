"""PDF and e-books via PyMuPDF (+ pdf2docx for PDF -> Word).

* PDF/XPS/EPUB/CBZ/FB2 -> PNG/JPG/WebP/TIFF (one image per page)
* PDF -> Word (editable layout), text, HTML, Markdown
* PDF -> PDF: optimise / compress
* Images, SVG, e-books -> PDF;  many files -> one merged PDF
* HTML -> PDF renderer used as a fallback by the document/data engines
"""
from __future__ import annotations

import html as htmllib
import io
import logging
import re
import subprocess
import tempfile
import threading
from pathlib import Path

from .core import GROUPS, Ctx, Tools, ext_of, reserve_path, route, run

PAGED_IN = GROUPS["pdf"][1] | {"epub"}
TEXT_IN = PAGED_IN - {"cbz"}  # comic books are pictures only
IMAGE_IN = GROUPS["image"][1]


_quiet = False


def has_fitz() -> bool:
    global _quiet
    ok = Tools.module("fitz")
    if ok and not _quiet:
        import fitz
        fitz.TOOLS.mupdf_display_errors(False)   # e.g. harmless CSS warnings in e-books
        fitz.TOOLS.mupdf_display_warnings(False)
        _quiet = True
    return ok


def _open(src: Path):
    import fitz
    doc = fitz.open(src)
    if doc.needs_pass:
        doc.close()
        raise RuntimeError("the PDF is password protected")
    if not doc.is_pdf:
        doc.layout(width=595, height=842, fontsize=11)  # A4 for reflowable e-books
    return doc


def page_names(dst: Path, n: int) -> list[Path]:
    """report.png -> report.png (1 page) or report_p01.png, report_p02.png..."""
    if n == 1:
        return [dst]
    width = max(2, len(str(n)))
    return [reserve_path(dst.parent, f"{dst.stem}_p{i:0{width}d}", dst.suffix[1:])
            for i in range(1, n + 1)]


# --------------------------------------------------------------------------
@route("PyMuPDF", PAGED_IN, ("png", "jpg", "webp", "tiff"), has_fitz, priority=10)
def pages_to_images(src: Path, fmt: str, dst: Path, ctx: Ctx) -> list[Path]:
    import fitz
    from .images import save_image, has_pillow
    from PIL import Image
    has_pillow()
    dpi = ctx.pick(300, 200, 110)
    with _open(src) as doc:
        n = doc.page_count
        if n == 0:
            raise RuntimeError("the document has no pages")
        names = page_names(dst, n)
        # Rendering stays on this thread (a PyMuPDF document is not thread-safe);
        # encoding (the slow part: PNG/WebP compression) runs on a few threads,
        # with a bounded number of pages in flight to keep memory flat.
        from concurrent.futures import ThreadPoolExecutor
        pending, done = [], 0
        try:
            with ThreadPoolExecutor(max_workers=4, thread_name_prefix="page") as pool:
                for i, page in enumerate(doc):
                    ctx.check()
                    pix = page.get_pixmap(dpi=dpi, alpha=False)  # white pages, like a viewer
                    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                    pending.append(pool.submit(save_image, img, fmt, names[i], ctx))
                    while pending and (len(pending) >= 6 or i == n - 1):
                        pending.pop(0).result()  # re-raises an encoding error
                        done += 1
                        ctx.progress(done / n)
        except BaseException:
            from .core import safe_unlink, release_paths
            for p in names:
                safe_unlink(p)
            release_paths(names)
            raise
    return names


@route("PyMuPDF", TEXT_IN, ("txt",), has_fitz, priority=10)
def pdf_to_text(src: Path, fmt: str, dst: Path, ctx: Ctx) -> list[Path]:
    parts = []
    with _open(src) as doc:
        for i, page in enumerate(doc):
            ctx.check()
            parts.append(page.get_text("text", sort=True).rstrip())
            ctx.progress((i + 1) / max(1, doc.page_count))
    text = "\n\n\f".join(parts).strip()
    if not text:
        raise RuntimeError("no text found - the pages are probably scanned images (would need OCR)")
    dst.write_text(text + "\n", encoding="utf-8")
    return [dst]


def _pdf_html(src: Path, ctx: Ctx) -> str:
    body = []
    with _open(src) as doc:
        for i, page in enumerate(doc):
            ctx.check()
            body.append(page.get_text("xhtml"))
            ctx.progress((i + 1) / max(1, doc.page_count) * 0.8)
    return ("<!DOCTYPE html>\n<html><head><meta charset='utf-8'>"
            f"<title>{htmllib.escape(src.stem)}</title>"
            "<style>body{font-family:Segoe UI,Arial,sans-serif;max-width:900px;margin:2em auto;"
            "line-height:1.5;padding:0 1em}img{max-width:100%}</style></head><body>\n"
            + "\n<hr>\n".join(body) + "\n</body></html>\n")


@route("PyMuPDF", TEXT_IN, ("html",), has_fitz, priority=10)
def pdf_to_html(src: Path, fmt: str, dst: Path, ctx: Ctx) -> list[Path]:
    dst.write_text(_pdf_html(src, ctx), encoding="utf-8")
    return [dst]


@route("PyMuPDF+Pandoc", TEXT_IN, ("md",), lambda: has_fitz() and bool(Tools.pandoc()), priority=10)
def pdf_to_md(src: Path, fmt: str, dst: Path, ctx: Ctx) -> list[Path]:
    with tempfile.TemporaryDirectory() as tmp:
        h = Path(tmp) / "in.html"
        h.write_text(_pdf_html(src, ctx), encoding="utf-8")
        # pictures go to "<name>_files" (named by content, so a picture that is
        # on every page is stored once) instead of megabytes of base64 text
        run([Tools.pandoc(), str(h), "-f", "html", "-t", "gfm-raw_html", "--wrap=none",
             f"--extract-media={dst.stem}_files", "-o", str(dst)],
            ctx, cwd=str(dst.parent))  # relative links: the folder can be moved
    return [dst]


def _translucent_images(doc) -> dict[int, float]:
    """Images that are only ever drawn semi-transparent (watermarks, faded
    backgrounds), with their opacity. Walks page and form content streams,
    following q/Q, the gs opacity (ca) and nested form XObjects."""
    import re
    tok_re = re.compile(rb"/[^\s/\[\]()<>{}%]+|[A-Za-z'\"*]+")
    lowest: dict[int, float] = {}
    highest: dict[int, float] = {}

    def get(owner, path):
        try:
            return doc.xref_get_key(owner, path)
        except Exception:  # noqa: BLE001
            return ("null", "null")

    def xref_of(v):
        return int(v[1].split()[0]) if v[0] == "xref" else None

    def gs_alpha(owner, name):
        t, v = get(owner, f"Resources/ExtGState/{name}")
        if t == "xref":
            t, v = get(xref_of((t, v)), "ca")
        else:
            t, v = get(owner, f"Resources/ExtGState/{name}/ca")
        try:
            return float(v) if t in ("real", "float", "int") else None
        except ValueError:
            return None

    def walk(owner, data: bytes, inherited: float, depth: int, seen: set):
        if depth > 10:
            return
        cur, stack, last = 1.0, [], None
        for tok in tok_re.findall(data):
            if tok.startswith(b"/"):
                last = tok[1:].decode("latin-1")
                continue
            if tok == b"q":
                stack.append(cur)
            elif tok == b"Q":
                cur = stack.pop() if stack else 1.0
            elif tok == b"gs" and last:
                a = gs_alpha(owner, last)
                if a is not None:
                    cur = a
            elif tok == b"Do" and last:
                x = xref_of(get(owner, f"Resources/XObject/{last}"))
                if x:
                    eff = inherited * cur
                    sub = get(x, "Subtype")[1]
                    if sub == "/Image":
                        lowest[x] = min(lowest.get(x, 1.0), eff)
                        highest[x] = max(highest.get(x, 0.0), eff)
                    elif sub == "/Form" and (x, round(eff, 3)) not in seen:
                        seen.add((x, round(eff, 3)))
                        walk(x, doc.xref_stream(x) or b"", eff, depth + 1, seen)
            last = None

    for page in doc:
        walk(page.xref, page.read_contents(), 1.0, 0, set())
    return {x: a for x, a in lowest.items() if highest[x] < 0.99}


def _bake_opacity(doc, ctx: Ctx) -> bool:
    """pdf2docx ignores opacity, so a faint watermark becomes a solid grey
    block in Word. Blend such images with white at their opacity instead."""
    import fitz
    from PIL import Image
    changed = False
    for xref, alpha in _translucent_images(doc).items():
        ctx.check()
        try:
            if doc.xref_get_key(xref, "SMask")[0] != "null":
                continue
            pix = fitz.Pixmap(doc, xref)
            if pix.n - pix.alpha not in (1, 3):
                pix = fitz.Pixmap(fitz.csRGB, pix)
            img = Image.frombytes("RGB" if pix.n - pix.alpha == 3 else "L", (pix.width, pix.height),
                                  fitz.Pixmap(pix, 0).samples if pix.alpha else pix.samples).convert("RGB")
            faded = Image.blend(Image.new("RGB", img.size, "white"), img, max(0.0, min(1.0, alpha)))
            buf = io.BytesIO()
            faded.save(buf, "JPEG", quality=90)
            doc[0].replace_image(xref, stream=buf.getvalue())
            changed = True
        except Exception:  # noqa: BLE001 - leave that image as it is
            continue
    return changed


_docx_mode = threading.local()


def _blend(color, alpha):
    return tuple(c * alpha + (1 - alpha) for c in color)


def _flat_drawings(page):
    """page.get_cdrawings() as pdf2docx expects it, but with what pdf2docx does
    not understand resolved first: clip paths are applied to rectangles (a
    full-page fill clipped to a table row stays a table row), and fill/stroke
    and group opacity are blended into the colours (a 40% grey stays light)."""
    out, stack = [], []  # stack: (level, kind, value)
    for d in _orig_get_cdrawings(page, extended=True):
        lvl = d.get("level", 0)
        while stack and stack[-1][0] >= lvl:
            stack.pop()
        kind = d.get("type")
        if kind == "clip":
            stack.append((lvl, "clip", d.get("scissor")))
            continue
        if kind == "group":
            stack.append((lvl, "group", d.get("opacity", 1.0) or 1.0))
            continue
        d = {k: v for k, v in d.items() if k != "level"}
        alpha, sc = 1.0, None
        for _, k, v in stack:
            if k == "group":
                alpha *= v
            elif v:
                sc = v if sc is None else (max(sc[0], v[0]), max(sc[1], v[1]), min(sc[2], v[2]), min(sc[3], v[3]))
        if d.get("fill") is not None:
            a = alpha * (d.get("fill_opacity") or 1.0)
            if a < 0.999:
                d["fill"], d["fill_opacity"] = _blend(d["fill"], a), 1.0
        if d.get("color") is not None:
            a = alpha * (d.get("stroke_opacity") or 1.0)
            if a < 0.999:
                d["color"], d["stroke_opacity"] = _blend(d["color"], a), 1.0
        r = d.get("rect")
        if sc and r:
            ix = (max(r[0], sc[0]), max(r[1], sc[1]), min(r[2], sc[2]), min(r[3], sc[3]))
            if ix[0] > ix[2] + 0.01 or ix[1] > ix[3] + 0.01:
                continue  # entirely clipped away: invisible
            inside = r[0] >= sc[0] - 0.5 and r[1] >= sc[1] - 0.5 and r[2] <= sc[2] + 0.5 and r[3] <= sc[3] + 0.5
            if not inside and all(it[0] == "re" for it in d.get("items", [])):
                items = []
                for it in d["items"]:
                    q = it[1]
                    c = (max(q[0], sc[0]), max(q[1], sc[1]), min(q[2], sc[2]), min(q[3], sc[3]))
                    if c[0] < c[2] and c[1] < c[3]:
                        items.append(("re", c) + tuple(it[2:]))
                if not items:
                    continue
                d["items"], d["rect"] = items, ix
        out.append(d)
    return out


def _patched_get_cdrawings(page, *args, **kwargs):
    if getattr(_docx_mode, "on", False) and not args and not kwargs:
        try:
            return _flat_drawings(page)
        except Exception:  # noqa: BLE001 - fall back to the raw drawings
            pass
    return _orig_get_cdrawings(page, *args, **kwargs)


_orig_get_cdrawings = None


def _install_drawing_filter() -> None:
    global _orig_get_cdrawings
    import fitz
    if _orig_get_cdrawings is None:
        _orig_get_cdrawings = fitz.Page.get_cdrawings
        fitz.Page.get_cdrawings = _patched_get_cdrawings


_STYLE_WORDS = re.compile(r"(?i)[ ,-]*(bold|italic|oblique|regular|semibold|light|medium|black|"
                          r"condensed|narrow|book|ps|mt|psmt|it|bd|bi)\b")
_installed_fonts_cache: dict[str, str] | None = None


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _installed_fonts() -> dict[str, str]:
    """Installed font families: normalised name -> real family name."""
    global _installed_fonts_cache
    if _installed_fonts_cache is None:
        fams: dict[str, str] = {}
        try:
            import winreg
            for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    k = winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts")
                except OSError:
                    continue
                for i in range(winreg.QueryInfoKey(k)[1]):
                    name = winreg.EnumValue(k, i)[0]
                    for part in re.sub(r"\s*\(.*?\)\s*$", "", name).split("&"):
                        fam = _STYLE_WORDS.sub("", part).strip()
                        if fam:
                            fams.setdefault(_norm(fam), fam)
        except Exception:  # noqa: BLE001
            pass
        _installed_fonts_cache = fams
    return _installed_fonts_cache


def _family(pdf_font: str) -> str:
    """'ABCDEF+Arial-BoldMT' -> 'Arial', 'TimesNewRomanPSMT' -> 'Times New Roman'."""
    name = pdf_font.split("+", 1)[-1]
    name = re.sub(r"(?i)(PSMT|MT|PS)$", "", name.split("-")[0].split(",")[0])
    name = _STYLE_WORDS.sub("", name)
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name).strip()  # CamelCase -> words


def _fix_docx_fonts(docx_path: Path, src_pdf) -> None:
    """Give every run a font Word actually has, so text keeps its look instead
    of falling back to Times New Roman (PDFs name fonts like 'ArialMT' or give
    them no real name at all, e.g. 'CairoFont-1-0', 'Unnamed-T3')."""
    import zipfile
    installed = _installed_fonts()
    if not installed:
        return
    # the document's main real font: used for unnamed ones
    counts: dict[str, int] = {}
    for page in src_pdf:
        for b in page.get_text("dict")["blocks"]:
            for line in b.get("lines", []):
                for sp in line["spans"]:
                    fam = _family(sp["font"])
                    if _norm(fam) in installed:
                        real = installed[_norm(fam)]
                        counts[real] = counts.get(real, 0) + len(sp["text"])
    main = max(counts, key=counts.get) if counts else "Arial"

    def pick(name: str) -> str:
        for cand in (name, _family(name)):
            if _norm(cand) in installed:
                return installed[_norm(cand)]
        low = name.lower()
        if any(w in low for w in ("serif", "times", "roman", "georgia", "garamond", "cambria")) and "sans" not in low:
            return "Times New Roman"
        if any(w in low for w in ("mono", "courier", "consol", "code")):
            return "Consolas"
        if any(w in low for w in ("sans", "helvet", "arial", "verdana", "segoe")):
            return "Arial"
        return main

    attr = re.compile(r'(w:(?:ascii|hAnsi|eastAsia|cs)=")([^"]+)(")')
    tmp = docx_path.with_suffix(".tmp")
    with zipfile.ZipFile(docx_path) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename.startswith("word/") and item.filename.endswith(".xml"):
                text = data.decode("utf-8")
                text = attr.sub(lambda m: m.group(1) + pick(m.group(2)) + m.group(3), text)
                data = text.encode("utf-8")
            zout.writestr(item, data)
    tmp.replace(docx_path)


@route("pdf2docx", {"pdf"}, ("docx",), lambda: Tools.module("pdf2docx"), priority=10)
def pdf_to_docx(src: Path, fmt: str, dst: Path, ctx: Ctx) -> list[Path]:
    from pdf2docx import Converter
    logging.getLogger().setLevel(logging.ERROR)
    with tempfile.TemporaryDirectory(prefix="uniconv_") as tmp:
        inp = src
        with _open(src) as doc:  # also fails fast on password-protected files
            if _bake_opacity(doc, ctx):
                inp = Path(tmp) / "input.pdf"
                doc.save(inp)
        ctx.check()
        _install_drawing_filter()
        cv = Converter(str(inp))
        _docx_mode.on = True
        try:
            cv.convert(str(dst), multi_processing=False)
        finally:
            _docx_mode.on = False
            cv.close()
        with _open(src) as doc:
            try:
                _fix_docx_fonts(dst, doc)
            except Exception:  # noqa: BLE001 - fonts are cosmetic; keep the document
                pass
    return [dst]


# --------------------------------------------------------------------------
def optimise_pdf(doc, dst: Path, ctx: Ctx) -> None:
    """Save with object clean-up; for 'balanced'/'small' also downsample images."""
    if ctx.quality != "best":
        _recompress_images(doc, ctx, max_side=ctx.pick(0, 2200, 1400), quality=ctx.pick(0, 85, 70))
    doc.save(dst, garbage=4, deflate=True, deflate_images=True, deflate_fonts=True,
             clean=True)


def _recompress_images(doc, ctx: Ctx, max_side: int, quality: int) -> None:
    import fitz
    from PIL import Image
    done = set()
    for page in doc:
        ctx.check()
        for info in page.get_images(full=True):
            xref, smask = info[0], info[1]
            if xref in done or smask:
                continue  # leave images with transparency masks alone
            done.add(xref)
            try:
                pix = fitz.Pixmap(doc, xref)
                if pix.width * pix.height < 200 * 200:
                    continue  # icons/logos: not worth it
                if pix.alpha:
                    pix = fitz.Pixmap(pix, 0)
                if pix.n not in (1, 3):  # CMYK, indexed, ... -> RGB
                    pix = fitz.Pixmap(fitz.csRGB, pix)
                mode = "L" if pix.n == 1 else "RGB"
                img = Image.frombytes(mode, (pix.width, pix.height), pix.samples)
                img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                img.save(buf, "JPEG", quality=quality, optimize=True)
                old = len(doc.xref_stream_raw(xref) or b"")
                if buf.tell() < old * 0.9:
                    page.replace_image(xref, stream=buf.getvalue())
            except Exception:
                continue


@route("PyMuPDF", PAGED_IN, ("pdf",), has_fitz, priority=10)
def to_pdf_paged(src: Path, fmt: str, dst: Path, ctx: Ctx) -> list[Path]:
    import fitz
    with _open(src) as doc:
        if doc.is_pdf:
            optimise_pdf(doc, dst, ctx)
        else:
            with fitz.open("pdf", doc.convert_to_pdf()) as pdf:
                pdf.set_metadata({"title": src.stem})
                optimise_pdf(pdf, dst, ctx)
    return [dst]


def _encode_for_pdf(img, ctx: Ctx) -> bytes:
    from .images import flatten
    from PIL import Image
    buf = io.BytesIO()
    if ctx.quality == "best":
        img = img if img.mode in ("RGB", "RGBA", "L", "LA", "1") else img.convert("RGBA")
        img.save(buf, "PNG", optimize=True)
    else:
        img = flatten(img)
        img.thumbnail(ctx.pick(0, (3000, 3000), (1800, 1800)), Image.Resampling.LANCZOS)
        img.save(buf, "JPEG", quality=ctx.pick(0, 90, 75), optimize=True)
    return buf.getvalue()


def _page_points(img) -> tuple[float, float]:
    """Page size for an image: its own resolution when it is a scan (>=150 dpi),
    otherwise 96 dpi like browsers and Office. Independent of compression."""
    w, h = img.size
    try:
        dx, dy = (float(v) for v in img.info.get("dpi", (0, 0)))
    except (TypeError, ValueError):
        dx = dy = 0
    if not (150 <= dx <= 2400 and 150 <= dy <= 2400):
        dx = dy = 96
    return w * 72 / dx, h * 72 / dy


def add_image_page(pdf, src: Path, ctx: Ctx) -> None:
    """Add src as page(s): every page of a multi-page TIFF, one page otherwise."""
    import fitz
    from .images import load_image, has_pillow
    from PIL import Image, ImageOps, ImageSequence
    if ext_of(src) == "svg":
        with fitz.open(src) as svg:
            with fitz.open("pdf", svg.convert_to_pdf()) as vec:
                pdf.insert_pdf(vec)
        return
    has_pillow()
    if ext_of(src) in ("tif", "tiff"):
        with Image.open(src) as im:
            if getattr(im, "n_frames", 1) > 1:
                for frame in ImageSequence.Iterator(im):
                    ctx.check()
                    fr = ImageOps.exif_transpose(frame.copy())
                    fr.info["dpi"] = frame.info.get("dpi", im.info.get("dpi"))
                    w, h = _page_points(fr)
                    pdf.new_page(width=w, height=h).insert_image(fitz.Rect(0, 0, w, h),
                                                                 stream=_encode_for_pdf(fr, ctx))
                return
    img = load_image(src, ctx)
    with Image.open(src) as raw:
        img.info.setdefault("dpi", raw.info.get("dpi"))
        # only a real JPEG can be embedded as-is (".jpg" files are sometimes WebP/PNG)
        orient = raw.getexif().get(0x0112, 1) if raw.format == "JPEG" else None
    w, h = _page_points(img)
    if ctx.quality == "best" and orient == 1 and img.mode in ("RGB", "L"):
        data = src.read_bytes()  # untouched JPEG: embed the original bytes, zero quality loss
    else:
        data = _encode_for_pdf(img, ctx)
    page = pdf.new_page(width=w, height=h)
    page.insert_image(page.rect, stream=data)


@route("PyMuPDF", IMAGE_IN, ("pdf",), has_fitz, priority=10)
def image_to_pdf(src: Path, fmt: str, dst: Path, ctx: Ctx) -> list[Path]:
    import fitz
    with fitz.open() as pdf:
        add_image_page(pdf, src, ctx)
        pdf.set_metadata({"title": src.stem})
        pdf.save(dst, garbage=3, deflate=True)
    return [dst]


def merge_pdfs(pdf_paths: list[Path], dst: Path, ctx: Ctx, titles: list[str] | None = None) -> Path:
    import fitz
    with fitz.open() as out:
        toc = []
        for i, p in enumerate(pdf_paths):
            ctx.check()
            with fitz.open(p) as part:
                toc.append([1, titles[i] if titles else Path(p).stem, out.page_count + 1])
                out.insert_pdf(part)
            ctx.progress((i + 1) / len(pdf_paths))
        out.set_toc(toc)  # bookmarks: one per merged file
        out.save(dst, garbage=4, deflate=True)
    return dst


# --------------------------------------------------------------------------
STORY_CSS = """
body { font-family: sans-serif; font-size: 11pt; line-height: 1.4; }
h1 { font-size: 20pt; } h2 { font-size: 16pt; } h3 { font-size: 13pt; }
pre, code { font-family: monospace; font-size: 9.5pt; }
table { border-collapse: collapse; } td, th { border: 1px solid #999; padding: 2px 5px; font-size: 9pt; }
th { background-color: #eee; }
"""


def html_to_pdf(html_text: str, dst: Path, ctx: Ctx, base_dir: Path | None = None) -> None:
    """Render HTML to an A4 PDF with PyMuPDF's Story layout engine (fallback renderer)."""
    import fitz
    archive = fitz.Archive(str(base_dir)) if base_dir else None
    story = fitz.Story(html=html_text, user_css=STORY_CSS, archive=archive)
    page_rect = fitz.paper_rect("a4")
    where = page_rect + (54, 54, -54, -54)  # 0.75in margins
    writer = fitz.DocumentWriter(str(dst))
    more = 1
    pages = 0
    while more:
        ctx.check()
        dev = writer.begin_page(page_rect)
        more, _ = story.place(where)
        story.draw(dev)
        writer.end_page()
        pages += 1
        if pages > 5000:
            break
    writer.close()
