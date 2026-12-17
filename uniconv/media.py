"""Audio & video via FFmpeg.

Highlights
* Smart remux: when the source streams already fit the target container
  (e.g. MKV with H.264/AAC -> MP4) streams are copied: lossless and instant.
* Every audio track is kept; compatible subtitles are kept or converted.
* Real progress from ffmpeg's -progress output.
* High-quality GIFs with a generated palette.
"""
from __future__ import annotations

import re
import threading
from pathlib import Path

from .core import GROUPS, Ctx, Tools, route, run, ext_of

AUDIO_IN = GROUPS["audio"][1]
VIDEO_IN = GROUPS["video"][1]
AUDIO_OUT = ("mp3", "wav", "flac", "m4a", "aac", "ogg", "opus", "wma", "aiff")
VIDEO_OUT = ("mp4", "mkv", "mov", "webm", "avi", "wmv", "gif")

# x264/vp9 encodes already use every core, so run one ffmpeg job at a time.
_ffmpeg_slot = threading.Semaphore(1)


def has_ffmpeg() -> bool:
    return bool(Tools.ffmpeg())


# --------------------------------------------------------------------------
_STREAM = re.compile(r"^\s*Stream #0:(\d+)(?:\[0x[0-9a-f]+\])?(?:\([^)]*\))?: "
                     r"(Video|Audio|Subtitle|Data|Attachment): (\w+)(.*)$")
_LAYOUTS = {"mono": 1, "stereo": 2, "downmix": 2, "binaural": 2, "quad": 4, "hexagonal": 6,
            "octagonal": 8, "cube": 8, "hexadecagonal": 16}


def _channels(text: str) -> int:
    """Channel count in FFmpeg's description: "stereo", "5.1(side)", "4 channels"."""
    for part in text.split(", "):
        name = part.strip().split("(")[0].split(" (")[0].strip()
        if name in _LAYOUTS:
            return _LAYOUTS[name]
        if m := re.fullmatch(r"(\d+) channels?", name):
            return int(m[1])
        if re.fullmatch(r"\d+\.\d(\.\d)?", name):  # 2.1, 5.1, 7.1.4
            return sum(map(int, name.split(".")))
    return 0


def _bits(codec: str, text: str) -> int:
    if m := re.search(r"\((\d+) bit\)", text):
        return int(m[1])
    if m := re.match(r"pcm_[a-z]+(\d+)", codec):
        return int(m[1])
    return 32 if codec in ("flac", "alac", "wavpack", "tta") and re.search(r", s32p?\b", text) else 0


def probe(src: Path, ctx: Ctx) -> dict:
    """What is in the file, read from FFmpeg's own description of it. (ffprobe
    would say the same, but it is a second 230 MB program.)"""
    text = run([Tools.ffmpeg(), "-hide_banner", "-nostdin", "-i", str(src)], ctx, timeout=60, describe=True)
    if "Input #0" not in text:
        lines = [x for x in text.strip().splitlines() if not x.startswith("At least one output")]
        raise RuntimeError(" ".join(lines[-3:])[-400:] or "FFmpeg cannot read this file")
    info: dict = {"streams": [], "format": {}}
    if m := re.search(r"^  Duration: (\d+):(\d+):(\d+\.\d+)", text, re.M):
        info["format"]["duration"] = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
    for line in text.splitlines():
        if not (m := _STREAM.match(line)):
            continue
        kind, codec, rest = m[2].lower(), m[3], m[4]
        s = {"index": int(m[1]), "codec_type": kind, "codec_name": codec,
             "disposition": {"attached_pic": int("(attached pic)" in rest)}}
        if kind == "audio":
            rate = re.search(r", (\d+) Hz", rest)
            s.update(sample_rate=int(rate[1]) if rate else 0, channels=_channels(rest),
                     bits_per_raw_sample=_bits(codec, rest))
        info["streams"].append(s)
    return info


def _duration(info: dict) -> float:
    try:
        return float(info.get("format", {}).get("duration") or 0)
    except ValueError:
        return 0.0


# codecs each container accepts as-is (for stream copy)
CONTAINER_VIDEO = {
    "mp4": {"h264", "hevc", "av1", "mpeg4", "vp9"},
    "mov": {"h264", "hevc", "prores", "mjpeg", "mpeg4"},
    "mkv": {"h264", "hevc", "av1", "vp8", "vp9", "mpeg4", "mpeg2video", "vc1",
            "prores", "theora", "msmpeg4v3", "mjpeg"},
    "webm": {"vp8", "vp9", "av1"},
    "avi": {"mpeg4", "msmpeg4v3", "mjpeg"},  # not h264: needs bitstream rewriting and plays poorly in AVI
    "wmv": {"wmv1", "wmv2", "wmv3", "vc1"},
}
CONTAINER_AUDIO = {
    "mp4": {"aac", "mp3", "ac3", "eac3", "alac", "opus", "flac"},
    "mov": {"aac", "alac", "mp3", "ac3", "pcm_s16le", "pcm_s24le", "pcm_s16be"},
    "mkv": {"aac", "mp3", "ac3", "eac3", "dts", "truehd", "flac", "opus", "vorbis",
            "alac", "pcm_s16le", "pcm_s24le", "mp2"},
    "webm": {"opus", "vorbis"},
    "avi": {"mp3", "ac3", "pcm_s16le", "mp2"},
    "wmv": {"wmav1", "wmav2", "wmapro"},
}
# audio-only target -> codecs that can be copied straight in
AUDIO_COPY = {"mp3": {"mp3"}, "m4a": {"aac", "alac"}, "aac": {"aac"},
              "ogg": {"vorbis", "opus"}, "opus": {"opus"}, "flac": {"flac"},
              "wma": {"wmav2"}}
TEXT_SUBS = {"subrip", "ass", "ssa", "mov_text", "webvtt", "text"}


def _hi_bit(stream: dict) -> bool:
    """True for 24/32-bit sources, so 'best' keeps that depth in WAV/AIFF."""
    try:
        bits = int(stream.get("bits_per_raw_sample") or stream.get("bits_per_sample") or 0)
    except ValueError:
        bits = 0
    return bits > 16


def _audio_encoder(fmt: str, ctx: Ctx, stream: dict) -> list[str]:
    """Encoder + settings for fmt, plus a downmix/resample where the format
    cannot hold the source (WMA: max stereo 48 kHz; raw AAC: max 5.1)."""
    enc = _audio_codec(fmt, ctx, stream)
    try:
        ch = int(stream.get("channels") or 0)
        sr = int(stream.get("sample_rate") or 0)
    except ValueError:
        ch = sr = 0
    if fmt in ("wma", "wmv"):
        if ch > 2:
            enc += ["-ac", "2"]
        if sr > 48000:
            enc += ["-ar", "48000"]
    elif fmt == "aac" and ch > 6:
        enc += ["-ac", "6"]
    return enc


def _audio_codec(fmt: str, ctx: Ctx, stream: dict) -> list[str]:
    q = ctx.pick
    if fmt == "mp3":
        return ["libmp3lame", "-q:a", q("0", "2", "5")]
    if fmt == "wav":
        return ["pcm_s24le" if ctx.quality == "best" and _hi_bit(stream) else "pcm_s16le"]
    if fmt == "aiff":
        return ["pcm_s24be" if ctx.quality == "best" and _hi_bit(stream) else "pcm_s16be"]
    if fmt == "flac":
        return ["flac", "-compression_level", "8"]
    if fmt in ("m4a", "aac", "mp4", "mov", "mkv"):
        return ["aac", "-b:a", q("320k", "192k", "128k")]
    if fmt == "ogg":
        return ["libvorbis", "-q:a", q("8", "6", "3")]
    if fmt in ("opus", "webm"):
        return ["libopus", "-b:a", q("192k", "128k", "64k")]
    if fmt in ("wma", "wmv"):
        return ["wmav2", "-b:a", q("256k", "192k", "96k")]
    if fmt == "avi":
        return ["libmp3lame", "-q:a", q("0", "2", "5")]
    raise ValueError(fmt)


def _video_encoder(fmt: str, ctx: Ctx) -> list[str]:
    q = ctx.pick
    even = ["-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2"]  # yuv420p needs even sizes
    if fmt in ("mp4", "mov", "mkv"):
        return ["libx264", "-crf", q("18", "23", "28"), "-preset", q("slow", "medium", "medium"),
                "-pix_fmt", "yuv420p"] + even
    if fmt == "webm":
        return ["libvpx-vp9", "-crf", q("24", "31", "37"), "-b:v", "0", "-row-mt", "1",
                "-deadline", "good", "-cpu-used", q("2", "4", "5"), "-pix_fmt", "yuv420p"] + even
    if fmt == "avi":
        return ["mpeg4", "-vtag", "xvid", "-q:v", q("2", "4", "7")] + even
    if fmt == "wmv":
        return ["wmv2", "-q:v", q("2", "4", "7")] + even
    raise ValueError(fmt)


def _progress_cb(ctx: Ctx, duration: float):
    def on_line(line: str):
        if duration > 0 and line.startswith("out_time_us="):
            try:
                ctx.progress(int(line.split("=", 1)[1]) / 1e6 / duration)
            except ValueError:
                pass
    return on_line


def _ffmpeg(args: list[str], ctx: Ctx, duration: float) -> None:
    cmd = [Tools.ffmpeg(), "-hide_banner", "-v", "error", "-y", "-nostdin",
           "-progress", "pipe:1", "-nostats"] + args
    with _ffmpeg_slot:
        ctx.check()
        run(cmd, ctx, on_stdout_line=_progress_cb(ctx, duration))


# --------------------------------------------------------------------------
@route("FFmpeg", AUDIO_IN | VIDEO_IN, AUDIO_OUT, has_ffmpeg, priority=10)
def to_audio(src: Path, fmt: str, dst: Path, ctx: Ctx) -> list[Path]:
    info = probe(src, ctx)
    audio = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    if not audio:
        raise RuntimeError("this file has no audio track")
    a = audio[0]
    same_ext = ext_of(src) == fmt
    can_copy = (a.get("codec_name") in AUDIO_COPY.get(fmt, set())
                and ctx.quality != "small" and not same_ext)
    codec = ["copy"] if can_copy else _audio_encoder(fmt, ctx, a)
    args = ["-i", str(src), "-map", f"0:{a['index']}", "-vn", "-sn", "-dn",
            "-map_metadata", "0", "-c:a"] + codec
    if fmt == "m4a":
        args += ["-movflags", "+faststart"]
    if fmt == "aac" and can_copy:
        args += ["-f", "adts"]
    _ffmpeg(args + [str(dst)], ctx, _duration(info))
    return [dst]


@route("FFmpeg", VIDEO_IN | {"gif"}, VIDEO_OUT, has_ffmpeg, priority=10)
def to_video(src: Path, fmt: str, dst: Path, ctx: Ctx) -> list[Path]:
    info = probe(src, ctx)
    streams = info.get("streams", [])
    vids = [s for s in streams if s.get("codec_type") == "video"
            and not s.get("disposition", {}).get("attached_pic")]
    if not vids:
        raise RuntimeError("this file has no video track")
    dur = _duration(info)
    if fmt == "gif":
        return _to_gif(src, dst, ctx, vids[0], dur)

    reencode_all = ext_of(src) == fmt or ctx.quality == "small"
    args = ["-i", str(src), "-map_metadata", "0"]
    v = vids[0]
    args += ["-map", f"0:{v['index']}"]
    if not reencode_all and v.get("codec_name") in CONTAINER_VIDEO[fmt]:
        args += ["-c:v", "copy"]
        if fmt in ("mp4", "mov") and v.get("codec_name") == "hevc":
            args += ["-tag:v", "hvc1"]  # plays in Apple/Windows players
    else:
        args += ["-c:v"] + _video_encoder(fmt, ctx)

    for i, a in enumerate(s for s in streams if s.get("codec_type") == "audio"):
        args += ["-map", f"0:{a['index']}"]
        if not reencode_all and a.get("codec_name") in CONTAINER_AUDIO[fmt]:
            args += [f"-c:a:{i}", "copy"]
        else:
            enc = _audio_encoder(fmt, ctx, a)
            args += [f"-c:a:{i}", enc[0]] + enc[1:]

    if fmt in ("mp4", "mov", "mkv"):
        n = 0
        for s in streams:
            if s.get("codec_type") != "subtitle":
                continue
            codec = s.get("codec_name")
            if fmt == "mkv" and codec in {"subrip", "ass", "ssa", "hdmv_pgs_subtitle", "dvd_subtitle", "webvtt"}:
                args += ["-map", f"0:{s['index']}", f"-c:s:{n}", "copy"]
            elif fmt == "mkv" and codec in TEXT_SUBS:
                args += ["-map", f"0:{s['index']}", f"-c:s:{n}", "srt"]
            elif fmt in ("mp4", "mov") and codec in TEXT_SUBS:
                args += ["-map", f"0:{s['index']}", f"-c:s:{n}", "mov_text"]
            else:
                continue
            n += 1
    if fmt in ("mp4", "mov"):
        args += ["-movflags", "+faststart"]
    _ffmpeg(args + [str(dst)], ctx, dur)
    return [dst]


def _to_gif(src: Path, dst: Path, ctx: Ctx, v: dict, dur: float) -> list[Path]:
    fps, width = ctx.pick((20, 960), (15, 720), (10, 480))
    vf = (f"fps={fps},scale=w='min(iw,{width})':h='min(ih,{width})':force_original_aspect_ratio=decrease:flags=lanczos,split[a][b];"
          f"[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=sierra2_4a")
    args = ["-i", str(src), "-map", f"0:{v['index']}", "-vf", vf, "-loop", "0", str(dst)]
    _ffmpeg(args, ctx, dur)
    return [dst]
