"""Images via Pillow (+ pillow-heif for HEIC, PyMuPDF for SVG).

Highlights
* Applies the camera's EXIF rotation so photos are never sideways.
* Keeps EXIF and colour (ICC) profiles.
* Transparent images become JPG/BMP on white, not black.
* Animated GIF/WebP stay animated when the target supports it.
* ICO files contain every standard icon size.
"""
from __future__ import annotations

import io
from pathlib import Path

from .core import GROUPS, Ctx, Tools, ext_of, route

IMAGE_IN = GROUPS["image"][1]
IMAGE_OUT = ("jpg", "png", "webp", "gif", "bmp", "tiff", "ico", "heic", "avif")

_heif_ready = False


def has_pillow() -> bool:
    global _heif_ready
    if not Tools.module("PIL"):
        return False
    from PIL import Image
    if Image.MAX_IMAGE_PIXELS and Image.MAX_IMAGE_PIXELS < 500_000_000:
        # Pillow refuses pictures over ~179 MP as "decompression bombs"; real
        # panoramas and scans get that big. Allow up to 1000 MP (Pillow's hard
        # stop is 2x this value), still refusing absurd/malicious sizes.
        import warnings
        Image.MAX_IMAGE_PIXELS = 500_000_000
        warnings.simplefilter("ignore", Image.DecompressionBombWarning)
    if not _heif_ready and Tools.module("pillow_heif"):
        from pillow_heif import register_heif_opener
        register_heif_opener()
        _heif_ready = True
    return True


def _pil_formats() -> set[str]:
    from PIL import Image, features
    Image.init()
    outs = {"jpg", "png", "webp", "gif", "bmp", "tiff", "ico"}
    if _heif_ready:
        outs.add("heic")
    try:
        if features.check("avif"):
            outs.add("avif")
    except Exception:
        pass
    return outs


def _svg_to_image(src: Path, ctx: Ctx):
    import fitz
    from PIL import Image
    zoom = ctx.pick(4, 2, 1)
    with fitz.open(src) as doc:
        pix = doc[0].get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=True)
        return Image.frombytes("RGBA", (pix.width, pix.height), pix.samples)


def load_image(src: Path, ctx: Ctx):
    """Open any supported image as a Pillow image (first frame, upright)."""
    from PIL import Image, ImageOps
    if ext_of(src) == "svg":
        if not Tools.module("fitz"):
            raise RuntimeError("SVG needs PyMuPDF")
        return _svg_to_image(src, ctx)
    img = Image.open(src)
    try:
        img.seek(0)
    except EOFError:
        pass
    try:
        img = ImageOps.exif_transpose(img)
    except Exception:
        img.load()
    return img


def _normalise_depth(img):
    """16/32-bit greyscale and float images -> 8-bit, which every format can hold."""
    if img.mode in ("I", "I;16", "I;16L", "I;16B", "I;16N", "F"):
        from PIL import Image
        import numpy as np
        a = np.asarray(img, dtype="float64")
        hi = a.max() if a.size else 0
        scale = 255.0 / (65535.0 if hi > 255 else 255.0) if img.mode != "F" else (255.0 / hi if hi else 1)
        img = Image.fromarray((a * scale).clip(0, 255).astype("uint8"), "L")
    return img


def _has_alpha(img) -> bool:
    return img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info)


def flatten(img, background=(255, 255, 255)):
    """Composite transparency onto white and return an RGB image."""
    from PIL import Image
    img = _normalise_depth(img)
    if _has_alpha(img):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, background)
        bg.paste(rgba, mask=rgba.getchannel("A"))
        return bg
    if img.mode == "CMYK":
        return _cmyk_to_rgb(img)
    return img.convert("RGB") if img.mode != "RGB" else img


def _cmyk_to_rgb(img):
    icc = img.info.get("icc_profile")
    if icc:
        try:
            from PIL import ImageCms
            src = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            dst = ImageCms.createProfile("sRGB")
            return ImageCms.profileToProfile(img, src, dst, outputMode="RGB")
        except Exception:
            pass
    return img.convert("RGB")


def _keep_mode(img, allowed: tuple[str, ...], with_alpha: str = "RGBA"):
    img = _normalise_depth(img)
    if img.mode in allowed:
        return img
    if img.mode == "CMYK":
        return _cmyk_to_rgb(img)
    return img.convert(with_alpha if _has_alpha(img) else "RGB")


def _meta(img, original) -> dict:
    kw = {}
    icc = original.info.get("icc_profile") or img.info.get("icc_profile")
    if icc and img.mode in ("RGB", "RGBA"):
        kw["icc_profile"] = icc
    try:
        exif = img.getexif()
        if exif:
            exif[0x0112] = 1  # orientation already applied
            kw["exif"] = exif.tobytes()
    except Exception:
        pass
    return kw


def _is_animated(img) -> bool:
    return getattr(img, "is_animated", False) and getattr(img, "n_frames", 1) > 1


def _fit(img, limit: int):
    """Shrink (never enlarge) so neither side exceeds limit, keeping the shape."""
    from PIL import Image
    if max(img.size) <= limit:
        return img
    out = img.copy()
    out.thumbnail((limit, limit), Image.Resampling.LANCZOS)
    return out


def save_image(img, fmt: str, dst: Path, ctx: Ctx, original=None) -> None:
    from PIL import Image
    original = original or img
    q = ctx.pick
    meta = _meta(img, original)
    if fmt == "jpg":
        out = flatten(img)
        # optimize+progressive needs the whole image in one buffer; Pillow's
        # default is too small for big photos ("Suspension not allowed here")
        from PIL import ImageFile
        ImageFile.MAXBLOCK = max(ImageFile.MAXBLOCK, out.width * out.height * 4)
        out.save(dst, "JPEG", quality=q(100, 90, 78), subsampling=q(0, 0, 2),
                 optimize=True, progressive=True, **meta)
    elif fmt == "png":
        out = _keep_mode(img, ("1", "L", "LA", "P", "RGB", "RGBA"))
        out.save(dst, "PNG", optimize=True, **meta)
    elif fmt == "webp":
        out = _fit(_keep_mode(img, ("RGB", "RGBA")), 16383)  # WebP's hard limit
        out.save(dst, "WEBP", quality=q(95, 85, 72), method=6, **meta)
    elif fmt == "gif":
        out = _keep_mode(img, ("P", "L", "RGB", "RGBA"))
        if out.mode in ("P", "L") and isinstance(out.info.get("transparency"), bytes):
            out = out.convert("RGBA")  # per-colour alpha: GIF has one transparent colour only
        if out.mode in ("RGB", "RGBA"):
            if out.mode == "RGBA":
                alpha = out.getchannel("A")
                p = out.convert("RGB").quantize(255, dither=Image.Dither.FLOYDSTEINBERG)
                p.paste(255, mask=alpha.point(lambda a: 255 if a < 128 else 0))
                out = p
                out.info["transparency"] = 255
            else:
                out = out.quantize(256, dither=Image.Dither.FLOYDSTEINBERG)
        out.save(dst, "GIF", optimize=True)
    elif fmt == "bmp":
        flatten(img).save(dst, "BMP")
    elif fmt == "tiff":
        out = _keep_mode(img, ("1", "L", "LA", "RGB", "RGBA", "CMYK"))
        # Camera EXIF carries layout tags (sizes, YCbCr, sub-IFD offsets) that
        # break libtiff ("Error setting from dictionary"): keep descriptive tags only.
        if "exif" in meta:
            from PIL import Image as _I
            src_exif, clean = img.getexif(), _I.Exif()
            for tag in (270, 271, 272, 305, 306, 315, 33432):
                if tag in src_exif:
                    clean[tag] = src_exif[tag]
            meta["exif"] = clean.tobytes()
        out.save(dst, "TIFF", compression="tiff_lzw", **meta)
    elif fmt == "ico":
        out = _fit(img.convert("RGBA"), 256)  # shrink first: never build a huge canvas
        side = max(out.size)
        square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        square.paste(out, ((side - out.width) // 2, (side - out.height) // 2))
        sizes = [(s, s) for s in (16, 24, 32, 48, 64, 128, 256) if s <= square.width] or [square.size]
        square.save(dst, "ICO", sizes=sizes)
    elif fmt == "heic":
        out = _keep_mode(img, ("RGB", "RGBA", "L"))
        try:
            out.save(dst, "HEIF", quality=q(95, 85, 70), **meta)
        except (RuntimeError, ValueError, OSError):
            # the HEVC encoder rejects some extreme shapes (very long, very thin
            # panoramas); a smaller copy of the same picture is accepted
            out = _fit(out, 4096)
            out.save(dst, "HEIF", quality=q(95, 85, 70), **meta)
    elif fmt == "avif":
        out = _keep_mode(img, ("RGB", "RGBA"))
        out.save(dst, "AVIF", quality=q(95, 80, 62), **meta)
    else:
        raise ValueError(fmt)


def _save_animated(img, fmt: str, dst: Path, ctx: Ctx) -> None:
    """Animated GIF/WebP -> GIF/WebP keeping every frame and its timing."""
    from PIL import ImageSequence
    frames, durations = [], []
    for frame in ImageSequence.Iterator(img):
        ctx.check()
        durations.append(frame.info.get("duration", img.info.get("duration", 100)) or 100)
        frames.append(frame.convert("RGBA"))
    first, rest = frames[0], frames[1:]
    if fmt == "gif":
        first.save(dst, "GIF", save_all=True, append_images=rest, duration=durations,
                   loop=img.info.get("loop", 0), disposal=2, optimize=False)
    else:
        first.save(dst, "WEBP", save_all=True, append_images=rest, duration=durations,
                   loop=img.info.get("loop", 0), quality=ctx.pick(95, 85, 72), method=6)


def _available_outputs():
    return has_pillow()


@route("Pillow", IMAGE_IN, IMAGE_OUT, _available_outputs, priority=5)
def convert_image(src: Path, fmt: str, dst: Path, ctx: Ctx) -> list[Path]:
    if fmt not in _pil_formats():
        raise RuntimeError(f"this computer's Pillow cannot write {fmt.upper()}")
    if ext_of(src) != "svg":
        from PIL import Image
        with Image.open(src) as probe:
            if _is_animated(probe) and fmt in ("gif", "webp"):
                _save_animated(probe, fmt, dst, ctx)
                return [dst]
    img = load_image(src, ctx)
    ctx.check()
    save_image(img, fmt, dst, ctx)
    return [dst]
