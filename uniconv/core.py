"""Core of the converter: format groups, the route registry, tool discovery,
output naming and a cancellable subprocess runner shared by every engine."""
from __future__ import annotations

import glob
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

NOWIN = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW: no console flashes

QUALITIES = ("best", "balanced", "small")


class Cancelled(Exception):
    """The user pressed Cancel."""


class ConversionError(Exception):
    """A conversion failed in every engine that was tried."""


# --------------------------------------------------------------------------
# Format groups (by input extension). Order of outputs below is the order the
# user sees them in the format pickers.
# --------------------------------------------------------------------------
GROUPS: dict[str, tuple[str, set[str]]] = {
    "image": ("Images", {
        "jpg", "jpeg", "jfif", "png", "webp", "gif", "bmp", "tif", "tiff", "ico",
        "heic", "heif", "avif", "psd", "tga", "jp2", "dds", "ppm", "pgm", "pbm",
        "pcx", "svg",
    }),
    "audio": ("Audio", {
        "mp3", "wav", "flac", "aac", "m4a", "ogg", "oga", "opus", "wma", "aiff",
        "aif", "amr", "ac3", "mka", "caf",
    }),
    "video": ("Video", {
        "mp4", "mkv", "avi", "mov", "webm", "flv", "wmv", "m4v", "mpg", "mpeg",
        "3gp", "ts", "mts", "m2ts", "vob", "ogv",
    }),
    "document": ("Documents", {
        "docx", "doc", "docm", "dotx", "odt", "rtf", "txt", "md", "markdown",
        "html", "htm", "epub",
    }),
    "presentation": ("Presentations", {"pptx", "ppt", "pps", "ppsx", "pptm", "odp"}),
    "data": ("Spreadsheets & data", {
        "csv", "tsv", "xlsx", "xlsm", "xls", "ods", "json", "xml",
    }),
    "pdf": ("PDF & e-books", {"pdf", "xps", "oxps", "cbz", "fb2"}),
}

OUTPUT_ORDER = [
    # documents first because they're the most common ask, then images, etc.
    "pdf", "docx", "doc", "odt", "rtf", "txt", "md", "html", "epub",
    "pptx", "ppt", "odp",
    "xlsx", "xls", "ods", "csv", "tsv", "json", "xml",
    "jpg", "png", "webp", "gif", "bmp", "tiff", "ico", "heic", "avif",
    "mp4", "mkv", "mov", "webm", "avi", "wmv",
    "mp3", "wav", "flac", "m4a", "aac", "ogg", "opus", "wma", "aiff",
]


def ext_of(path: Path | str) -> str:
    return Path(path).suffix.lower().lstrip(".")


def group_of(ext: str) -> Optional[str]:
    for key, (_, exts) in GROUPS.items():
        if ext in exts:
            return key
    return None


def group_label(key: str) -> str:
    return GROUPS[key][0] if key in GROUPS else "Other"


def all_input_exts() -> set[str]:
    out: set[str] = set()
    for _, exts in GROUPS.values():
        out |= exts
    return out


# --------------------------------------------------------------------------
# External tools
# --------------------------------------------------------------------------
def _bundled(name: str) -> Optional[str]:
    """A tool shipped with the app (the Microsoft Store package has app\\tools)."""
    p = Path(__file__).resolve().parents[1] / "tools" / f"{name}.exe"
    return str(p) if p.is_file() else None


def _find_edge() -> Optional[str]:
    """Microsoft Edge (part of Windows): prints web pages to PDF."""
    for var in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(var)
        if base:
            p = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if p.is_file():
                return str(p)
    return None


def _find_ffmpeg_tool(name: str) -> Optional[str]:
    p = _bundled(name) or shutil.which(name)
    if p:
        return p
    base = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Packages")
    for pattern in ("Gyan.FFmpeg*", "BtbN.FFmpeg*", "*FFmpeg*"):
        hits = glob.glob(os.path.join(base, pattern, "**", f"{name}.exe"), recursive=True)
        if hits:
            return hits[0]
    for root in (r"C:\ffmpeg\bin", r"C:\Program Files\ffmpeg\bin"):
        cand = os.path.join(root, f"{name}.exe")
        if os.path.exists(cand):
            return cand
    return None


class Tools:
    """Lazily discovered external tools / optional libraries."""

    _cache: dict[str, object] = {}
    _lock = threading.Lock()

    @classmethod
    def _get(cls, key: str, finder: Callable[[], object]):
        with cls._lock:
            if key not in cls._cache:
                try:
                    cls._cache[key] = finder()
                except Exception:
                    cls._cache[key] = None
            return cls._cache[key]

    @classmethod
    def ffmpeg(cls) -> Optional[str]:
        return cls._get("ffmpeg", lambda: _find_ffmpeg_tool("ffmpeg"))

    @classmethod
    def ffprobe(cls) -> Optional[str]:
        """Only the tests use it, to check results with an independent reader."""
        return cls._get("ffprobe", lambda: _find_ffmpeg_tool("ffprobe"))

    @classmethod
    def pandoc(cls) -> Optional[str]:
        def find():
            p = _bundled("pandoc") or shutil.which("pandoc")
            if p:
                return p
            import pypandoc  # pypandoc_binary ships its own pandoc.exe
            return pypandoc.get_pandoc_path()
        return cls._get("pandoc", find)

    @classmethod
    def edge(cls) -> Optional[str]:
        return cls._get("edge", _find_edge)

    @classmethod
    def office(cls, app: str) -> bool:
        """app: 'Word', 'PowerPoint' or 'Excel'."""
        def find():
            if os.name != "nt" or os.environ.get("UNICONV_NO_OFFICE"):  # (tests)
                return False
            import winreg
            import win32com.client  # noqa: F401  (pywin32 must be importable)
            winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, f"{app}.Application"))
            return True
        return bool(cls._get(f"office:{app}", find))

    @classmethod
    def module(cls, name: str) -> bool:
        def find():
            if name == "pdf2docx":
                from . import cvlite
                cvlite.install()  # stands in for OpenCV, which pdf2docx imports
            __import__(name)
            return True
        return bool(cls._get(f"mod:{name}", find))

    @classmethod
    def summary(cls) -> list[tuple[str, bool, str]]:
        """(name, available, what it is used for) for the About/status dialog."""
        return [
            ("FFmpeg", bool(cls.ffmpeg()), "audio, video, GIF"),
            ("Pillow", cls.module("PIL"), "images"),
            ("HEIC support", cls.module("pillow_heif"), "HEIC/HEIF photos"),
            ("PyMuPDF", cls.module("fitz"), "PDF, SVG, e-books"),
            ("pdf2docx", cls.module("pdf2docx"), "PDF to Word"),
            ("pandas", cls.module("pandas"), "spreadsheets & data"),
            ("Pandoc", bool(cls.pandoc()), "Markdown, HTML, EPUB, documents"),
            ("Microsoft Edge", bool(cls.edge()), "web pages and documents to PDF"),
            ("Microsoft Word", cls.office("Word"), "optional: exact Word layout, old .doc files"),
            ("Microsoft PowerPoint", cls.office("PowerPoint"), "optional: exact slides, old .ppt files"),
            ("Microsoft Excel", cls.office("Excel"), "optional: spreadsheet formatting, .xls output"),
        ]


# --------------------------------------------------------------------------
# Per-file conversion context
# --------------------------------------------------------------------------
@dataclass
class Ctx:
    quality: str = "best"
    cancel: threading.Event = field(default_factory=threading.Event)
    on_progress: Optional[Callable[[float], None]] = None

    def check(self) -> None:
        if self.cancel.is_set():
            raise Cancelled()

    def progress(self, frac: float) -> None:
        if self.on_progress:
            try:
                self.on_progress(max(0.0, min(1.0, frac)))
            except Exception:
                pass

    def pick(self, best, balanced, small):
        return {"best": best, "balanced": balanced, "small": small}[self.quality]


# --------------------------------------------------------------------------
# Output naming. Names are reserved under a lock so parallel jobs never
# write to the same file (e.g. photo.heic and photo.png both -> photo.jpg).
# --------------------------------------------------------------------------
_reserved: set[str] = set()
_reserve_lock = threading.Lock()


def reserve_path(out_dir: Path, stem: str, ext: str) -> Path:
    with _reserve_lock:
        dst = out_dir / f"{stem}.{ext}"
        n = 1
        while dst.exists() or str(dst).lower() in _reserved:
            dst = out_dir / f"{stem} ({n}).{ext}"
            n += 1
        _reserved.add(str(dst).lower())
        return dst


def release_paths(paths) -> None:
    with _reserve_lock:
        for p in paths:
            _reserved.discard(str(p).lower())


def safe_unlink(path: Path) -> None:
    try:
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        elif path.exists():
            path.unlink()
    except OSError:
        pass


# --------------------------------------------------------------------------
# Cancellable subprocess runner
# --------------------------------------------------------------------------
def run(cmd: list[str], ctx: Ctx, on_stdout_line: Optional[Callable[[str], None]] = None,
        cwd: Optional[str] = None, timeout: Optional[float] = None,
        env: Optional[dict] = None, describe: bool = False) -> str:
    """Run cmd, killing it if the user cancels. Returns stdout text.
    describe=True returns the messages (stderr) instead, whatever the exit code.
    Raises RuntimeError with the tail of stderr on a non-zero exit."""
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
        cwd=cwd, env=env, creationflags=NOWIN,
        text=True, encoding="utf-8", errors="replace",
    )
    out_chunks: list[str] = []
    err_chunks: list[str] = []

    def pump_out():
        for line in proc.stdout:
            out_chunks.append(line)
            if on_stdout_line:
                on_stdout_line(line.rstrip("\r\n"))

    def pump_err():
        for line in proc.stderr:
            err_chunks.append(line)
            if len(err_chunks) > 200 and not describe:
                del err_chunks[:100]

    threads = [threading.Thread(target=pump_out, daemon=True),
               threading.Thread(target=pump_err, daemon=True)]
    for t in threads:
        t.start()
    waited = 0.0
    while True:
        try:
            proc.wait(timeout=0.2)
            break
        except subprocess.TimeoutExpired:
            waited += 0.2
            if ctx.cancel.is_set() or (timeout and waited > timeout):
                proc.kill()
                proc.wait()
                for t in threads:
                    t.join(1)
                if ctx.cancel.is_set():
                    raise Cancelled()
                raise RuntimeError(f"{Path(cmd[0]).name} timed out")
    for t in threads:
        t.join(2)
    if describe:
        return "".join(err_chunks)
    if proc.returncode != 0:
        tail = "".join(err_chunks).strip().splitlines()[-3:]
        raise RuntimeError(" ".join(tail)[-400:] or f"{Path(cmd[0]).name} exited with {proc.returncode}")
    return "".join(out_chunks)


# --------------------------------------------------------------------------
# Route registry
# --------------------------------------------------------------------------
Handler = Callable[[Path, str, Path, Ctx], list[Path]]


@dataclass
class Route:
    engine: str                      # shown in errors, e.g. "Word", "ffmpeg"
    inputs: frozenset[str]
    outputs: frozenset[str]
    handler: Handler
    available: Callable[[], bool]
    priority: int = 50               # lower is tried first
    same_format: bool = True         # allow e.g. png -> png (re-encode/compress)
    via: Optional[str] = None        # chained route: src -> via -> target


ROUTES: list[Route] = []


def route(engine: str, inputs, outputs, available: Callable[[], bool], priority: int = 50,
          same_format: bool = True):
    def deco(fn: Handler) -> Handler:
        ROUTES.append(Route(engine, frozenset(inputs), frozenset(outputs), fn,
                            available, priority, same_format))
        return fn
    return deco


def chain(inputs, via: str, outputs, priority: int = 60) -> None:
    """Register src -> via -> target, built from the direct (non-chained) routes.
    Available only when both steps are possible for at least one input."""
    inputs, outputs = frozenset(inputs), frozenset(outputs)

    def handler(src: Path, fmt: str, dst: Path, ctx: Ctx) -> list[Path]:
        import tempfile
        with tempfile.TemporaryDirectory(prefix="uniconv_") as tmp:
            mid = Path(tmp) / f"{src.stem}.{via}"
            step1 = Ctx(ctx.quality, ctx.cancel, lambda f: ctx.progress(f * 0.5))
            made = convert_to_path(src, via, mid, step1, allow_chain=False)
            if len(made) != 1:
                raise RuntimeError(f"intermediate {via.upper()} step produced {len(made)} files")
            step2 = Ctx(ctx.quality, ctx.cancel, lambda f: ctx.progress(0.5 + f * 0.5))
            return convert_to_path(made[0], fmt, dst, step2, allow_chain=False)

    # availability is decided per input/output pair in routes_for()
    ROUTES.append(Route(f"via {via.upper()}", inputs, outputs, handler, lambda: True,
                        priority, True, via))


def _ansi_codepage() -> str:
    try:
        import ctypes
        return f"cp{ctypes.windll.kernel32.GetACP()}"
    except Exception:  # noqa: BLE001
        return "cp1252"


# Legacy encodings worth trying when a file is not UTF-8, most likely first.
_LEGACY = ("cp1252", "cp932", "gb18030", "cp949", "big5", "cp1251", "cp1250", "euc_jp",
           "cp1253", "cp1254", "cp1255", "cp1256", "cp874", "cp1258")


def _is_cjk(o: int) -> bool:
    return (0x3040 <= o <= 0x30FF or 0x3400 <= o <= 0x9FFF or 0xAC00 <= o <= 0xD7AF
            or 0xF900 <= o <= 0xFAFF)


def _badness(text: str) -> float:
    """How much a decoding looks like mojibake: 0 = natural text, 1 = garbage."""
    import unicodedata
    bad = nonascii = 0.0
    run = 0
    n = len(text)

    def letter(j: int) -> bool:
        return 0 <= j < n and text[j].isalpha()

    def ascii_letter(j: int) -> bool:
        return 0 <= j < n and text[j].isascii() and text[j].isalpha()

    for i, ch in enumerate(text):
        o = ord(ch)
        if o < 128:
            run = 0
            continue
        nonascii += 1
        cat = unicodedata.category(ch)
        if (cat in ("Cc", "Co", "Cn", "Cs", "Cf") or o > 0xFFFF or 0xFF61 <= o <= 0xFF9F
                or 0xFB50 <= o <= 0xFEFE or 0x2500 <= o <= 0x259F or 0xE000 <= o <= 0xF8FF):
            bad += 1
        elif ch == "ƒ":
            bad += 0.5          # florin sign: rare in text, common in cp1252 mojibake
        if 0xC0 <= o <= 0x24F and cat.startswith("L"):
            run += 1
            if run >= 3:        # "Ã©Ã¨" style runs of accented letters
                bad += 1
        else:
            run = 0
        if _is_cjk(o):
            if ascii_letter(i - 1) and ascii_letter(i + 1):
                bad += 1        # a lone ideograph glued inside a Latin word
        elif 0x370 <= o <= 0x0E7F and (cat.startswith("L") or cat == "Mn") and (
                ascii_letter(i - 1) or ascii_letter(i + 1)):
            bad += 1            # Greek/Cyrillic/Hebrew/Arabic/Thai inside a Latin word
        elif 0x3130 <= o <= 0x318F:
            bad += 1            # stray Korean jamo: typical of a wrong CJK decoding
        elif ch in "ÝýÞþÐð":
            bad += 0.5          # Icelandic-only letters: usually Turkish text misread
        elif (not cat.startswith("L") and ch not in "\u2019\u2018\u2013\u2014\u2026\u00b7"
              and not (0x3000 <= o <= 0x303F or 0xFF00 <= o <= 0xFFEF)):
            if letter(i - 1) and letter(i + 1):
                bad += 1        # a symbol inside a word, e.g. "Za¿ó"
            elif ch in "¹²³¼½¾¤¦¨¬¯´¸" and (letter(i - 1) or letter(i + 1)):
                bad += 1        # superscripts/fractions glued to letters
    return bad / nonascii if nonascii else 0.0


def decode_text(raw: bytes) -> tuple[str, str]:
    """Decode bytes of unknown encoding. Returns (text, encoding).
    UTF-8/UTF-16 are recognised exactly; legacy code pages (Western, Japanese
    Shift-JIS, Chinese, Korean, Cyrillic...) are chosen by which decoding reads
    most like natural text, with charset_normalizer as the tie-breaker."""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", errors="replace"), "utf-8-sig"
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace"), "utf-16"
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    ansi = _ansi_codepage()
    order = [ansi] + [e for e in _LEGACY if e != ansi]
    scored = []
    for rank, enc in enumerate(order):
        try:
            text = raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
        scored.append((_badness(text), rank, enc, text))
    if not scored:
        return raw.decode("latin-1"), "latin-1"
    best = min(s[0] for s in scored)
    tied = [s for s in scored if s[0] <= best + 1e-9]
    if len(tied) > 1 and not any(s[2] == ansi for s in tied):
        try:
            from charset_normalizer import from_bytes
            guess = from_bytes(raw).best()
            if guess is not None:
                gtext = str(guess)
                for s in tied:
                    if s[3] == gtext:
                        return s[3], s[2]
        except Exception:  # noqa: BLE001
            pass
    s = min(tied, key=lambda s: s[1])
    return s[3], s[2]


def read_text_any(path: Path) -> str:
    """Read a text file whatever its encoding (see decode_text)."""
    return decode_text(Path(path).read_bytes())[0]


def utf8_copy(src: Path, tmp_dir: str, bom: bool = False) -> Path:
    """src itself if it is already UTF-8, else a UTF-8 copy of it in tmp_dir
    (same name, so titles and relative links keep working via resource paths)."""
    raw = Path(src).read_bytes()
    text, enc = decode_text(raw)
    if enc in ("utf-8", "utf-8-sig") and not bom:
        return Path(src)
    out = Path(tmp_dir) / Path(src).name
    out.write_text(text, encoding="utf-8-sig" if bom else "utf-8")
    return out


def _canon(ext: str) -> str:
    return {"jpeg": "jpg", "jfif": "jpg", "tif": "tiff", "htm": "html",
            "markdown": "md", "aif": "aiff"}.get(ext, ext)


def routes_for(src_ext: str, target: str, allow_chain: bool = True) -> list[Route]:
    found = []
    for r in ROUTES:
        if src_ext in r.inputs and target in r.outputs:
            if not r.same_format and _canon(src_ext) == target:
                continue
            if r.via:
                if not allow_chain or _canon(src_ext) == r.via or target == r.via:
                    continue
                if not (routes_for(src_ext, r.via, False) and routes_for(r.via, target, False)):
                    continue
                found.append(r)
            elif r.available():
                found.append(r)
    return sorted(found, key=lambda r: r.priority)


def targets_for(src_ext: str) -> list[str]:
    outs = {o for r in ROUTES if src_ext in r.inputs for o in r.outputs
            if routes_for(src_ext, o)}
    return [o for o in OUTPUT_ORDER if o in outs] + sorted(outs - set(OUTPUT_ORDER))


def needs_office(src_ext: str) -> Optional[str]:
    """The Office app that would make this file type convertible, if that is
    the only thing missing (old .doc/.ppt files and .odp)."""
    if targets_for(src_ext):
        return None
    for r in ROUTES:
        if src_ext in r.inputs and r.engine.startswith("Microsoft ") and not r.available():
            return r.engine
    return None


DEFAULT_TARGET = {
    "heic": "jpg", "heif": "jpg", "avif": "jpg", "webp": "png", "png": "jpg",
    "jpg": "png", "jpeg": "png", "jfif": "jpg", "svg": "png", "psd": "png",
    "mp3": "wav", "wav": "mp3", "mp4": "mp3", "gif": "mp4",
    "pdf": "docx", "docx": "pdf", "md": "docx", "html": "pdf",
    "csv": "xlsx", "tsv": "xlsx", "xlsx": "csv", "xls": "xlsx", "json": "xlsx",
    "pptx": "pdf",
}
GROUP_DEFAULT = {"image": "png", "audio": "mp3", "video": "mp4", "document": "pdf",
                 "presentation": "pdf", "data": "xlsx", "pdf": "pdf"}


def default_target(src_ext: str) -> Optional[str]:
    options = targets_for(src_ext)
    if not options:
        return None
    for cand in (DEFAULT_TARGET.get(src_ext), GROUP_DEFAULT.get(group_of(src_ext) or "")):
        if cand in options and cand != _canon(src_ext):
            return cand
    return next((o for o in options if o != _canon(src_ext)), options[0])


def check_output(path: Path) -> None:
    if not path.exists():
        raise RuntimeError(f"no output file was written ({path.name})")
    if path.is_file() and path.stat().st_size == 0:
        raise RuntimeError(f"output file is empty ({path.name})")


def wait_until_readable(src: Path, ctx: Ctx, seconds: float = 6.0) -> None:
    """Excel, OneDrive or a virus scanner can lock a file for a moment."""
    end = time.monotonic() + seconds
    while True:
        try:
            with open(src, "rb") as f:
                f.read(1)
            return
        except PermissionError:
            ctx.check()
            if time.monotonic() > end:
                raise ConversionError("the file is locked by another program, or you may not read it") from None
            time.sleep(0.3)


def convert_to_path(src: Path, target: str, dst: Path, ctx: Ctx,
                    allow_chain: bool = True) -> list[Path]:
    """Write src as `target` to dst, trying each engine in priority order."""
    src_ext = ext_of(src)
    candidates = routes_for(src_ext, target, allow_chain)
    if not candidates:
        raise ConversionError(f"cannot convert .{src_ext} to .{target}")
    errors = []
    for r in candidates:
        ctx.check()
        made: list[Path] = []
        try:
            try:
                made = r.handler(src, target, dst, ctx) or [dst]
            except PermissionError:  # locked just now: once more when it is free
                wait_until_readable(src, ctx)
                made = r.handler(src, target, dst, ctx) or [dst]
            for p in made:
                check_output(p)
            ctx.progress(1.0)
            return made
        except Cancelled:
            for p in set(made) | {dst}:
                safe_unlink(p)
            raise
        except Exception as e:  # try the next engine
            for p in set(made) | {dst}:
                safe_unlink(p)
            msg = " ".join(str(e).split()) or e.__class__.__name__
            if "decompression bomb" in msg:
                msg = "the picture is too large (over 1000 megapixels)"
            errors.append(f"{r.engine}: {msg}")
    raise ConversionError(" | ".join(errors))


def convert_file(src: Path, target: str, out_dir: Path, ctx: Ctx) -> list[Path]:
    """Convert one file into out_dir (never overwriting anything).
    Returns the list of files written."""
    src = Path(src)
    if not src.is_file():
        raise ConversionError(f"file not found: {src}")
    if src.stat().st_size == 0:
        raise ConversionError("the file is empty (0 bytes)")
    wait_until_readable(src, ctx)
    target = _canon(target.lower().lstrip("."))
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    dst = reserve_path(out_dir, src.stem, target)
    try:
        return convert_to_path(src, target, dst, ctx)
    finally:
        release_paths([dst])
