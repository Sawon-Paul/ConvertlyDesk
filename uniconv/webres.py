"""Internet resources referenced by Markdown/HTML (images, stylesheets).

Converters fetch these themselves and some wait a long time for servers that
do not answer (Pandoc ~20 s per item, Word even longer), which looks like a
hang when you are offline. Here they are fetched once, in parallel, with a short
timeout; the document is rewritten to point at the local copies, unreachable
items are dropped (images keep their alt text), and scripts are removed: no
output format runs them.
"""
from __future__ import annotations

import concurrent.futures as cf
import html as htmllib
import re
import urllib.request
from pathlib import Path

TIMEOUT = 5          # seconds per item
DEADLINE = 10        # seconds for everything
MAX_BYTES = 30 << 20

# Environment for tools that must never touch the network themselves.
NO_NETWORK_ENV = {k: "http://127.0.0.1:9" for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")}
NO_NETWORK_ENV.update(NO_PROXY="", no_proxy="")

_URL = r"https?://[^\s\"'<>()]+"
_HTML_RES = re.compile(r"""(?is)(<(?:img|source|video|audio|embed|input|iframe)\b[^>]*?\s(?:src|poster|srcset)\s*=\s*)(["']?)(%s)\2""" % _URL)
_HTML_LINK = re.compile(r"""(?is)<link\b[^>]*\bhref\s*=\s*(["']?)(%s)\1[^>]*>""" % _URL)
_CSS_URL = re.compile(r"""(?i)(url\(\s*)(["']?)(%s)\2(\s*\))""" % _URL)
_CSS_IMPORT = re.compile(r"""(?i)@import\s+(["'])(%s)\1\s*;?""" % _URL)
_SCRIPT = re.compile(r"(?is)<script\b.*?</script\s*>|<script\b[^>]*/>")
_MD_IMG = re.compile(r"""!\[([^\]]*)\]\(\s*<?(%s)>?(?:\s+(?:"[^"]*"|'[^']*'))?\s*\)""" % _URL)
_MD_REF = re.compile(r"""(?m)^[ ]{0,3}\[([^\]]+)\]:\s*<?(%s)>?""" % _URL)


def _fetch(url: str, dest: Path) -> bool:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (UniversalConverter)"})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:  # noqa: S310 (http/https only)
            data = r.read(MAX_BYTES + 1)
        if not data or len(data) > MAX_BYTES:
            return False
        dest.write_bytes(data)
        return True
    except Exception:  # noqa: BLE001
        return False


def _download(urls: set[str], tmp: Path) -> dict[str, Path]:
    if not urls:
        return {}
    tmp.mkdir(parents=True, exist_ok=True)
    jobs = {}
    pool = cf.ThreadPoolExecutor(max_workers=8, thread_name_prefix="fetch")
    for i, u in enumerate(sorted(urls)):
        ext = re.sub(r"[^A-Za-z0-9]", "", Path(u.split("?")[0].split("#")[0]).suffix)[:5]
        dest = tmp / f"web_{i}{'.' + ext if ext else ''}"
        jobs[pool.submit(_fetch, u, dest)] = (u, dest)
    got = {}
    try:
        for fut in cf.as_completed(jobs, timeout=DEADLINE):
            u, dest = jobs[fut]
            if fut.result():
                got[u] = dest
    except cf.TimeoutError:
        pass  # whatever has not arrived by now is treated as unreachable
    pool.shutdown(wait=False, cancel_futures=True)
    return got


def localize_html(text: str, base_dir: Path, tmp: Path, absolute_local: bool = False) -> str:
    """Rewrite remote resources in HTML to local copies. With absolute_local,
    relative paths are made absolute too (for a copy that lives elsewhere)."""
    text = _SCRIPT.sub("", text)
    urls = {m.group(3) for m in _HTML_RES.finditer(text)}
    urls |= {m.group(2) for m in _HTML_LINK.finditer(text)}
    urls |= {m.group(3) for m in _CSS_URL.finditer(text)}
    urls |= {m.group(2) for m in _CSS_IMPORT.finditer(text)}
    got = _download(urls, tmp)

    def uri(u):
        return got[u].resolve().as_uri()

    def res(m):
        u = m.group(3)
        return f"{m.group(1)}{m.group(2)}{uri(u) if u in got else ''}{m.group(2)}"

    text = _HTML_RES.sub(res, text)
    text = _HTML_LINK.sub(lambda m: m.group(0).replace(m.group(2), uri(m.group(2))) if m.group(2) in got else "", text)
    text = _CSS_URL.sub(lambda m: f"{m.group(1)}{m.group(2)}{uri(m.group(3)) if m.group(3) in got else ''}{m.group(2)}{m.group(4)}", text)
    text = _CSS_IMPORT.sub(lambda m: m.group(0).replace(m.group(2), uri(m.group(2))) if m.group(2) in got else "", text)
    if absolute_local:
        text = _TAG.sub(lambda m: _fix_local(m, base_dir), text)
    return text


_TAG = re.compile(r"(?is)<(img|source|video|audio|embed|link)\b[^>]*>")
_ATTR = re.compile(r"""(?is)\s(src|href|poster)\s*=\s*(?:(["'])(.*?)\2|([^\s>]+))""")
_ALT = re.compile(r"""(?is)\salt\s*=\s*(?:(["'])(.*?)\1|([^\s>]+))""")


def _fix_local(m, base_dir: Path) -> str:
    """For a copy that lives elsewhere: make local resource paths absolute, and
    drop references to files that do not exist (e.g. unrendered template tags
    like {% static 'x.png' %}). Word shows an invisible "file not found" dialog
    for those when saving, and waits for ever. A dropped image keeps its alt."""
    import urllib.parse
    import urllib.request
    tag = m.group(0)
    a = _ATTR.search(tag)
    if not a:
        return tag
    raw = a.group(3) if a.group(3) is not None else a.group(4)
    v = htmllib.unescape(raw).strip()
    if not v or re.match(r"(?i)^(?:data:|#|https?:|mailto:|javascript:)", v):
        return tag
    if v.lower().startswith("file:"):
        path = Path(urllib.request.url2pathname(urllib.parse.urlparse(v).path))
    elif v.startswith("//"):
        return tag
    else:
        clean = urllib.parse.unquote(v.split("?")[0].split("#")[0])
        path = base_dir / clean if not re.match(r"^[A-Za-z]:[\\/]", clean) else Path(clean)
    try:
        ok = path.is_file()
    except (OSError, ValueError):
        ok = False
    if ok:
        q = a.group(2) or '"'
        new = f' {a.group(1)}={q}{path.resolve().as_uri()}{q}'
        return tag[:a.start()] + new + tag[a.end():]
    if m.group(1).lower() == "img":
        alt = _ALT.search(tag)
        return htmllib.escape(htmllib.unescape((alt.group(2) or alt.group(3) or "") if alt else ""))
    return ""


def localize_markdown(text: str, tmp: Path) -> str:
    """Rewrite remote images in Markdown (and any HTML inside it) to local copies."""
    urls = {m.group(2) for m in _MD_IMG.finditer(text)}
    refs = {m.group(1).lower(): m.group(2) for m in _MD_REF.finditer(text)}
    used_refs = {r.lower() for r in re.findall(r"!\[[^\]]*\]\[([^\]]*)\]", text)}
    urls |= {u for k, u in refs.items() if k in used_refs}
    urls |= {m.group(3) for m in _HTML_RES.finditer(text)}
    got = _download(urls, tmp)

    def img(m):
        u = m.group(2)
        if u in got:
            return f"![{m.group(1)}](<{got[u].resolve().as_posix()}>)"
        return m.group(1)  # unreachable: keep the alt text
    text = _MD_IMG.sub(img, text)

    def ref(m):
        u = m.group(2)
        if m.group(1).lower() in used_refs:
            return m.group(0).replace(u, f"<{got[u].resolve().as_posix()}>" if u in got else "#")
        return m.group(0)
    text = _MD_REF.sub(ref, text)
    text = _SCRIPT.sub("", text)
    return _HTML_RES.sub(lambda m: f"{m.group(1)}{m.group(2)}{got[m.group(3)].resolve().as_uri() if m.group(3) in got else ''}{m.group(2)}", text)
