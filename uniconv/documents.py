"""Documents and presentations.

Engine order (best fidelity first):
  1. Microsoft Word / PowerPoint (exact layout, fonts, images)
  2. Pandoc (clean HTML / Markdown / EPUB, and Word/ODT/RTF when Office is missing)
  3. Microsoft Edge (part of Windows) prints HTML to PDF when Office is missing
  4. PyMuPDF HTML renderer (last-resort PDF fallback)
Chains fill the gaps, e.g. Markdown -> HTML -> PDF, PowerPoint -> PDF -> PNG.
"""
from __future__ import annotations

import html as htmllib
import os
import re
import shutil
import tempfile
from pathlib import Path

from . import office, webres
from .core import Ctx, Tools, chain, check_output, convert_to_path, ext_of, read_text_any, route, run, utf8_copy, GROUPS

WORD_IN = {"docx", "doc", "docm", "dotx", "odt", "rtf", "txt", "html", "htm"}
WORD_OUT = ("pdf", "docx", "doc", "odt", "rtf", "txt")
SLIDES_X = {"pptx", "ppsx", "pptm"}          # zipped PowerPoint files Pandoc can read
PANDOC_IN = {"docx", "docm", "dotx", "odt", "rtf", "md", "markdown", "html", "htm", "epub",
             "txt"} | SLIDES_X
PANDOC_READER = {"docx": "docx", "docm": "docx", "dotx": "docx",
                 "pptx": "pptx", "ppsx": "pptx", "pptm": "pptx", "odt": "odt", "rtf": "rtf", "md": "markdown",
                 "markdown": "markdown", "html": "html", "htm": "html", "epub": "epub",
                 "txt": "html"}  # txt is wrapped into HTML first, see _txt_as_html
PANDOC_WRITER = {"docx": "docx", "odt": "odt", "rtf": "rtf", "md": "gfm", "html": "html5",
                 "epub": "epub3", "txt": "plain"}
PRES_IN = GROUPS["presentation"][1]
DOC_IN = GROUPS["document"][1]

HTML_CSS = """
body { font-family: "Segoe UI", Calibri, Arial, sans-serif; font-size: 11pt; line-height: 1.5;
       color: #1b1b1b; max-width: 50em; margin: 2em auto; padding: 0 1em; }
h1, h2, h3 { font-family: "Segoe UI Semibold", "Segoe UI", Calibri, Arial, sans-serif; line-height: 1.25; }
table { border-collapse: collapse; margin: 1em 0; }
th, td { border: 1px solid #bbb; padding: 2px 8px; text-align: left; line-height: 1.25; }
th { background: #f0f0f0; }
img { max-width: 100%; height: auto; }
code, pre { font-family: Consolas, "Courier New", monospace; font-size: 0.95em; }
pre { background: #f6f6f6; padding: 0.6em; overflow-x: auto; }
blockquote { border-left: 3px solid #ccc; margin-left: 0; padding-left: 1em; color: #555; }
"""

# A4 unless the page sets its own size; keep headings with the text below them
PRINT_CSS = ("<style>@page{size:A4;margin:15mm}h1,h2,h3,h4{break-after:avoid}"
             "tr,img{break-inside:avoid}"
             "pre{white-space:pre-wrap!important;overflow-wrap:anywhere}</style>")

# Paper cannot scroll sideways: a wide table would be cut off at the page edge.
# Find the widest visible content and scale the whole page down to fit it.
# 680 = printable width of A4 in CSS pixels. Off-screen menus are ignored.
FIT_SCRIPT = """<script>addEventListener("load", function () {
  var root = document.documentElement, page = 680, width = page;
  // open scrolling boxes, or everything outside their visible part is lost
  root.style.width = page + "px";
  document.querySelectorAll("body, body *").forEach(function (e) {
    var wide = e.scrollWidth > e.clientWidth, tall = e.scrollHeight > e.clientHeight;
    if (!wide && !tall || e.tagName == "TEXTAREA" || e.tagName == "SELECT") return;
    var s = getComputedStyle(e);
    if (!/auto|scroll/.test(s.overflowX + s.overflowY)) return;
    e.style.setProperty("overflow", "visible", "important");
    // the box may sit in a window of fixed height: let that grow too
    for (var n = e; tall && n; n = n.parentElement) {
      n.style.setProperty("height", "auto", "important");
      n.style.setProperty("max-height", "none", "important");
      n.style.setProperty("overflow", "visible", "important");
    }
  });
  function widest() {
    root.style.width = width + "px";
    var left = root.getBoundingClientRect().left, most = 0;
    document.querySelectorAll("body *").forEach(function (e) {
      var right = e.getBoundingClientRect().right - left;
      if (right <= Math.max(most, width) || !e.getClientRects().length) return;
      for (var n = e; n && n != document.body; n = n.parentElement) {
        var s = getComputedStyle(n);
        if (s.visibility == "hidden" || s.position == "fixed" || s.position == "absolute") return;
        if (e.tagName != "TABLE" && n != e && s.overflowX != "visible") return;
      }
      most = right;
    });
    return most;
  }
  // a centred column moves right as the page gets wider, so measure again
  for (var i = 0; i < 12; i++) {
    var need = widest();
    if (need <= width + 2) break;
    document.body.style.maxWidth = "none";
    width = Math.min(need + 12, page * 4);
  }
  root.style.width = "";
  if (width > page) root.style.zoom = page / width;
});</script>"""


# --------------------------------------------------------------------------
@route("Microsoft Word", WORD_IN, WORD_OUT, lambda: office.available("Word"), priority=10,
       same_format=False)
def via_word(src: Path, fmt: str, dst: Path, ctx: Ctx) -> list[Path]:
    e = ext_of(src)
    if e not in ("txt", "html", "htm"):
        office.word(src, dst, fmt, ctx.quality, ctx.cancel)
        return [dst]
    with tempfile.TemporaryDirectory(prefix="uniconv_") as tmp:
        if e == "txt":
            # Word guesses the encoding of plain text from the system code page,
            # which garbles e.g. Japanese Shift-JIS: hand it UTF-8 with a BOM.
            inp = utf8_copy(src, tmp, bom=True)
        else:
            # Word waits minutes for web images it cannot reach: give it a copy
            # whose internet resources are already local (or dropped).
            text = webres.localize_html(read_text_any(src), src.parent, Path(tmp) / "res",
                                        absolute_local=True)
            text = re.sub(r"(?is)<meta[^>]+charset[^>]*>", "", text)
            text = re.sub(r"(?is)<head\b[^>]*>", lambda m: m.group(0) + '<meta charset="utf-8">', text, count=1)
            inp = Path(tmp) / src.name
            inp.write_text(text if "charset" in text else '<meta charset="utf-8">' + text, encoding="utf-8-sig")
        ctx.check()
        office.word(inp, dst, fmt, ctx.quality, ctx.cancel)
    return [dst]



@route("Microsoft PowerPoint", PRES_IN, office.PPT_FORMATS.keys(),
       lambda: office.available("PowerPoint"), priority=10, same_format=False)
def via_powerpoint(src: Path, fmt: str, dst: Path, ctx: Ctx) -> list[Path]:
    office.powerpoint(src, dst, fmt, ctx.quality, ctx.cancel)
    return [dst]


# --------------------------------------------------------------------------
def _txt_as_html(src: Path) -> str:
    text = read_text_any(src).replace("\r\n", "\n").replace("\r", "\n")
    paras = re.split(r"\n\s*\n", text.strip())
    body = "\n".join("<p>" + htmllib.escape(p).replace("\n", "<br>\n") + "</p>" for p in paras)
    return (f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{htmllib.escape(src.stem)}"
            f"</title></head><body>\n{body}\n</body></html>")


def pandoc(src: Path, fmt: str, dst: Path, ctx: Ctx) -> list[Path]:
    exe = Tools.pandoc()
    src_ext = ext_of(src)
    with tempfile.TemporaryDirectory(prefix="uniconv_") as tmp:
        inp = src
        if src_ext == "txt":
            inp = Path(tmp) / "input.html"
            inp.write_text(_txt_as_html(src), encoding="utf-8")
        elif src_ext in ("md", "markdown", "html", "htm"):
            # UTF-8 copy (Pandoc reads nothing else) with web resources made local
            text = read_text_any(src)
            if src_ext in ("html", "htm"):
                text = webres.localize_html(text, src.parent, Path(tmp) / "res")
                # Pandoc reads ONLY the <main> element when one exists, silently
                # dropping menus, sidebars and footers: make it a plain container
                text = re.sub(r"<(/?)main\b", r"<\1div", text, flags=re.I)
            else:
                text = webres.localize_markdown(text, Path(tmp) / "res")
            inp = Path(tmp) / src.name
            inp.write_text(text, encoding="utf-8")
        cmd = [exe, str(inp), "-f", PANDOC_READER[src_ext], "-t", PANDOC_WRITER[fmt],
               "-o", str(dst), f"--resource-path={src.parent}", "--standalone"]
        if fmt == "html":
            css = Path(tmp) / "style.css"
            css.write_text(HTML_CSS, encoding="utf-8")
            cmd += ["--embed-resources", f"--metadata=pagetitle:{src.stem}", f"--css={css}"]
        elif fmt == "epub":
            cmd += [f"--metadata=title:{src.stem}"]
        elif fmt == "md":
            cmd += ["--wrap=none", f"--extract-media={dst.stem}_files"]  # relative to cwd below
        elif fmt == "txt":
            cmd += ["--wrap=none"]
        ctx.check()
        # cwd = output folder, so extracted media links are relative ("x_files/..");
        # the source's own relative resources are found through --resource-path
        run(cmd, ctx, cwd=str(dst.parent), timeout=600, env={**os.environ, **webres.NO_NETWORK_ENV})
    return [dst]


def has_pandoc() -> bool:
    return bool(Tools.pandoc())


# Pandoc is the best tool for clean HTML / Markdown / EPUB...
@route("Pandoc", PANDOC_IN, ("html", "md", "epub"), has_pandoc, priority=5, same_format=False)
def pandoc_clean(src, fmt, dst, ctx):
    return pandoc(src, fmt, dst, ctx)


# ...also for the text of a web page (Word runs menu words together)...
@route("Pandoc", {"html", "htm"}, ("txt",), has_pandoc, priority=5)
def pandoc_web_text(src, fmt, dst, ctx):
    return pandoc(src, fmt, dst, ctx)


# ...and the fallback for Word/ODT/RTF/TXT when Microsoft Word is not installed.
@route("Pandoc", PANDOC_IN, ("docx", "odt", "rtf", "txt"), has_pandoc, priority=20,
       same_format=False)
def pandoc_office(src, fmt, dst, ctx):
    return pandoc(src, fmt, dst, ctx)


# --------------------------------------------------------------------------
# Web pages: before Word, which drops icons and buttons and runs menu words together
@route("Microsoft Edge", {"html", "htm"}, ("pdf",), lambda: bool(Tools.edge()), priority=5)
@route("Microsoft Edge", {"txt"}, ("pdf",), lambda: bool(Tools.edge()), priority=30)
def html_to_pdf_edge(src: Path, fmt: str, dst: Path, ctx: Ctx) -> list[Path]:
    """Print to PDF with the Edge that is part of Windows. Scripts are removed and
    the network is switched off: only the already downloaded images are used."""
    with tempfile.TemporaryDirectory(prefix="uniconv_", ignore_cleanup_errors=True) as tmp:
        if ext_of(src) == "txt":
            text = _txt_as_html(src).replace("</head>", f"<style>{HTML_CSS}</style></head>")
        else:
            text = webres.localize_html(read_text_any(src), src.parent, Path(tmp) / "res",
                                        absolute_local=True)
            text = re.sub(r"(?is)<meta[^>]+(charset|content-security-policy)[^>]*>", "", text)
        extra = PRINT_CSS + FIT_SCRIPT
        if re.search(r"(?i)<head\b", text):
            text = re.sub(r"(?i)<head\b[^>]*>", lambda m: m.group(0) + extra, text, count=1)
        else:
            text = f"<!DOCTYPE html><html><head>{extra}</head>{text}"
        page = Path(tmp) / "page.html"
        page.write_text(text, encoding="utf-8-sig")  # the BOM settles the encoding
        out = Path(tmp) / "page.pdf"
        ctx.check()
        run([Tools.edge(), "--headless=new", "--disable-gpu", "--no-first-run",
             "--no-default-browser-check", "--disable-extensions", "--disable-sync",
             "--disable-background-networking", "--disable-component-update",
             "--proxy-server=http://127.0.0.1:9", "--proxy-bypass-list=<-loopback>",
             f"--user-data-dir={Path(tmp) / 'profile'}", "--window-size=700,1000",
             "--no-pdf-header-footer",
             f"--print-to-pdf={out}", page.as_uri()], ctx, timeout=300)
        check_output(out)
        shutil.move(str(out), str(dst))
    return [dst]


@route("PyMuPDF HTML renderer", {"html", "htm", "txt"}, ("pdf",), lambda: Tools.module("fitz"),
       priority=40)
def html_to_pdf_basic(src: Path, fmt: str, dst: Path, ctx: Ctx) -> list[Path]:
    from .pdfs import html_to_pdf
    html_text = _txt_as_html(src) if ext_of(src) == "txt" else read_text_any(src)
    html_text = re.sub(r"(?is)<(script|style)\b.*?</\1>", "", html_text)
    html_to_pdf(html_text, dst, ctx, base_dir=src.parent)
    return [dst]


@route("Pandoc to PDF", PANDOC_IN - {"html", "htm", "txt"}, ("pdf",), has_pandoc, priority=50)
def document_to_pdf(src: Path, fmt: str, dst: Path, ctx: Ctx) -> list[Path]:
    """PDF without Microsoft Office: the document's text, tables and pictures
    (slides become a readable handout, not a copy of the slide design)."""
    with tempfile.TemporaryDirectory(prefix="uniconv_") as tmp:
        page = Path(tmp) / f"{src.stem}.html"
        pandoc(src, "html", page, ctx)
        return convert_to_path(page, "pdf", dst, ctx, allow_chain=False)


# Chains (each step uses the best engine available for it)
chain({"md", "markdown"}, "html", ("pdf",), priority=30)          # Markdown -> HTML -> PDF
chain({"md", "markdown", "epub"}, "docx", ("doc",), priority=30)  # -> Word 97-2003
chain({"doc", "docm", "dotx"}, "docx", ("md", "html", "epub"), priority=30)  # old Word -> Pandoc
chain(DOC_IN | PRES_IN, "pdf", ("png", "jpg", "webp", "tiff"), priority=30)  # page images
