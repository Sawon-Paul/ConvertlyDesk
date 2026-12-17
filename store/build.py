"""Builds the Microsoft Store package.

    python store/build.py            stage everything and write the .msix
    python store/build.py --no-pack  only the package folder (quicker)

The package holds the signed Python runtime, only the libraries the app needs,
FFmpeg, Pandoc and the app itself, so customers install nothing else. Names and
IDs come from store/identity.json."""
from __future__ import annotations

import argparse
import compileall
import importlib.metadata as md
import json
import os
import py_compile
import re
import shutil
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
# a local folder: the build is about 1 GB and must not be synced to OneDrive
OUT = Path(os.environ.get("UNICONV_BUILD") or Path(os.environ["LOCALAPPDATA"]) / "UniversalConverterBuild")
EXE = "UniversalConverter.exe"
WANTED = ("Pillow pillow-heif pymupdf pdf2docx lxml pandas openpyxl xlrd odfpy charset-normalizer "
          "tabulate pywin32 tkinterdnd2 sv-ttk").split()

# parts of libraries the app never uses
DROP = re.compile(r"""(?xi)
    (^|/)__pycache__/ | \.(pyi|pyx|pxd|h|lib|chm|exp|pdb|c|cpp)$ | ^\.\./ | \.exe$
  | ^pandas/tests/ | ^numpy/.*/tests/ | ^numpy/tests/ | ^numpy/f2py/ | ^numpy/_core/include/
  | ^pymupdf/mupdf-devel/ | ^fontTools/.*/testdata/
  | ^pythonwin/ | ^adodbapi/ | ^isapi/ | ^win32comext/(?!shell/|__init__) | ^win32/(Demos|test|scripts)/
  | ^win32com/(demos|test|HTML|makegw|servers)/ | ^win32/(pythonservice|dde|win32ui|mfc|perfmon)
  | ^docx/templates/default-docx-template/ | ^PyWin32\.chm
""")


def closure(names) -> dict[str, md.Distribution]:
    from packaging.requirements import Requirement
    found: dict[str, md.Distribution] = {}

    def add(name):
        key = re.sub(r"[-_.]+", "-", name).lower()
        if key not in found:
            found[key] = md.distribution(name)
            for r in map(Requirement, found[key].requires or []):
                if r.marker is None or r.marker.evaluate({"extra": ""}):
                    add(r.name)
    for n in names:
        add(n)
    found.pop("opencv-python-headless", None)  # 90 MB for a few functions: uniconv/cvlite.py has them
    found.pop("opencv-python", None)
    return dict(sorted(found.items()))


def copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)


def stage_runtime(pkg: Path) -> None:
    base = Path(sys.base_prefix)
    copy(base / "pythonw.exe", pkg / EXE)
    for n in ("python310.dll", "python3.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
        copy(base / n, pkg / n)
    for f in (base / "DLLs").iterdir():
        if f.suffix in (".pyd", ".dll") and "test" not in f.name:
            copy(f, pkg / "DLLs" / f.name)
    skip = {"test", "tests", "idlelib", "lib2to3", "ensurepip", "turtledemo", "venv", "site-packages",
            "__pycache__", "msilib", "pydoc_data"}
    shutil.copytree(base / "Lib", pkg / "Lib", ignore=lambda d, names: [
        n for n in names if n in skip or n == "turtle.py"])
    for n in ("tcl8", "tcl8.6", "tk8.6", "dde1.4", "reg1.3"):
        shutil.copytree(base / "tcl" / n, pkg / "tcl" / n,
                        ignore=shutil.ignore_patterns("demos", "*.lib", "*.sh"))
    # isolated: ignores PYTHONPATH, the registry and libraries installed on the PC
    (pkg / "python310._pth").write_text(
        "Lib\nDLLs\napp\npackages\npackages\\win32\npackages\\win32\\lib\n", encoding="ascii")


def stage_libraries(pkg: Path) -> dict[str, md.Distribution]:
    dists = closure(WANTED)
    for d in dists.values():
        for f in d.files or []:
            rel = f.as_posix()
            src = Path(d.locate_file(f))
            if DROP.search(rel) or not src.is_file():
                continue
            if rel.startswith("pywin32_system32/"):
                copy(src, pkg / src.name)       # pythoncom/pywintypes: next to the exe
            else:
                copy(src, pkg / "packages" / rel)
    # PyMuPDF needs the Visual C++ runtime, which a clean PC may not have
    vc = next((pkg / "packages" / "numpy.libs").glob("msvcp140-*.dll"))
    copy(vc, pkg / "msvcp140.dll")
    return dists


def stage_app(pkg: Path, ident: dict) -> None:
    for f in (ROOT / "uniconv").glob("*.py"):
        copy(f, pkg / "app" / "uniconv" / f.name)
    brand = {"name": ident["app_name"], "version": ident["version"], "publisher": ident["publisher_name"],
             "support": ident.get("support_contact", ""), "source": ident.get("source_url", "")}
    (pkg / "app" / "uniconv" / "brand.json").write_text(
        json.dumps(brand, ensure_ascii=False, indent=2), encoding="utf-8")
    for name, path in (("ffmpeg", ffmpeg_exe()), ("pandoc", pandoc_exe())):
        copy(Path(path), pkg / "app" / "tools" / f"{name}.exe")


def ffmpeg_exe() -> Path:
    """The "essentials" build from https://www.gyan.dev/ffmpeg/builds/ if it is unpacked in
    %LOCALAPPDATA%\\UniversalConverterTools: half the size of the full build, and
    it has every format the app offers. Otherwise the FFmpeg installed on this PC."""
    from uniconv.core import Tools
    small = sorted((Path(os.environ["LOCALAPPDATA"]) / "UniversalConverterTools").glob(
        "**/ffmpeg-*essentials*/bin/ffmpeg.exe"))
    return small[-1] if small else Path(Tools.ffmpeg())


def pandoc_exe() -> Path:
    import pypandoc
    p = Path(pypandoc.get_pandoc_path())
    return p if p.suffix else p.with_suffix(".exe")


def stage_docs(pkg: Path, ident: dict, dists) -> None:
    ff = ffmpeg_exe().resolve().parents[1]
    git_gpl2 = Path(r"C:\Program Files\Git\LICENSE.txt")
    rule = "=" * 78
    out = [f"{ident['app_name']} {ident['version']}",
           "Copyright (C) 2026 " + ident["publisher_name"], "",
           "This program is free software under the GNU Affero General Public License,",
           "version 3 or later. It comes with ABSOLUTELY NO WARRANTY. Its full source code",
           "is included in this package (folder app\\uniconv)"
           + (f" and at {ident['source_url']}." if ident.get("source_url") else "."), "",
           "INCLUDED SOFTWARE", ""]
    readme = (ff / "README.txt").read_text(encoding="utf-8", errors="replace")
    ffsrc = re.search(r"Source Code:\s*(\S+)", readme).group(1)
    ffver = re.search(r"Version:\s*(\S+)", readme).group(1)
    pver = subprocess.run([str(pandoc_exe()), "--version"], capture_output=True, text=True).stdout.split()[1]
    out += [f"FFmpeg {ffver}: GPL v3.  Source: {ffsrc}",
            "   (build scripts and the libraries in it: https://www.gyan.dev/ffmpeg/builds/)",
            f"Pandoc {pver}: GPL v2 or later.  Source: https://github.com/jgm/pandoc/tree/{pver}",
            f"Python {sys.version.split()[0]} with Tcl/Tk: PSF License.  Source: https://www.python.org"]
    extra = {"odfpy": "Apache-2.0 or GPL-2.0+", "tkinterdnd2": "MIT",
             "pymupdf": "AGPL v3", "pdf2docx": "GPL v3", "numpy": "BSD-3-Clause", "pandas": "BSD-3-Clause"}
    for k, d in dists.items():
        lic = extra.get(k) or d.metadata.get("License-Expression") or (d.metadata.get("License") or "").split("\n")[0]
        out.append(f"{d.metadata['Name']} {d.version}: {lic}.  Source: https://pypi.org/project/{k}/{d.version}/")
    texts = [("GNU AFFERO GENERAL PUBLIC LICENSE v3 (this app, PyMuPDF)", ROOT / "LICENSE"),
             ("GNU GENERAL PUBLIC LICENSE v3 (FFmpeg, pdf2docx)", ff / "LICENSE"),
             ("GNU GENERAL PUBLIC LICENSE v2 (Pandoc)", git_gpl2),
             ("Python and Tcl/Tk", Path(sys.base_prefix) / "LICENSE.txt")]
    for k, d in dists.items():
        if k in ("pymupdf", "pdf2docx"):
            continue
        for f in d.files or []:
            if "dist-info" in str(f) and re.search(r"(?i)licen[sc]e|copying|notice", f.name):
                texts.append((f"{d.metadata['Name']} ({f.name})", Path(d.locate_file(f))))
    for title, path in texts:
        out += ["", rule, title, rule, "", path.read_text(encoding="utf-8", errors="replace").strip()]
    docs = pkg / "app" / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    (docs / "LICENCES.txt").write_text("\n".join(out), encoding="utf-8")
    privacy = (HERE / "privacy-policy.md").read_text(encoding="utf-8")
    for a, b in (("{APP}", ident["app_name"]), ("{PUBLISHER}", ident["publisher_name"]),
                 ("{CONTACT}", ident.get("support_contact") or "the contact on the Microsoft Store page")):
        privacy = privacy.replace(a, b)
    (docs / "PRIVACY.txt").write_text(re.sub(r"(?m)^#+ |\*\*", "", privacy), encoding="utf-8")
    (OUT / "privacy-policy.html").write_text(md_page(privacy, ident["app_name"]), encoding="utf-8")


def md_page(text: str, app: str) -> str:
    body = subprocess.run([str(pandoc_exe()), "-f", "markdown", "-t", "html5"], input=text,
                          capture_output=True, text=True, encoding="utf-8", check=True).stdout
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width"><title>Privacy policy · {escape(app)}</title><style>body{{font:16px/1.6 '
            f'"Segoe UI",system-ui,sans-serif;max-width:44rem;margin:3rem auto;padding:0 1rem}}</style></head>'
            f"<body>{body}</body></html>")


def stage_assets(pkg: Path) -> None:
    from PIL import Image
    from uniconv.gui import draw_icon
    a = pkg / "Assets"
    a.mkdir(parents=True)

    def tile(name, w, h, share):
        for scale in (100, 125, 150, 200, 400):
            W, H = round(w * scale / 100), round(h * scale / 100)
            im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            n = round(min(W, H) * share)
            im.alpha_composite(draw_icon(n), ((W - n) // 2, (H - n) // 2))
            im.save(a / f"{name}.scale-{scale}.png", optimize=True)
    tile("Square44x44Logo", 44, 44, 1.0)
    tile("Square71x71Logo", 71, 71, 0.7)
    tile("Square150x150Logo", 150, 150, 0.6)
    tile("Wide310x150Logo", 310, 150, 0.6)
    tile("Square310x310Logo", 310, 310, 0.5)
    tile("StoreLogo", 50, 50, 1.0)
    for n in (16, 20, 24, 30, 32, 36, 40, 48, 60, 64, 72, 80, 96, 256):
        for form in ("", "_altform-unplated", "_altform-lightunplated"):
            draw_icon(n).save(a / f"Square44x44Logo.targetsize-{n}{form}.png", optimize=True)


def write_manifest(pkg: Path, ident: dict) -> None:
    from uniconv.core import all_input_exts
    types = "\n".join(f"              <uap:FileType>.{e}</uap:FileType>" for e in sorted(all_input_exts()))
    values = {"IDENTITY": ident["identity_name"], "PUBLISHER_ID": ident["publisher_id"],
              "PUBLISHER_NAME": ident["publisher_name"], "APP": ident["app_name"],
              "VERSION": ident["version"] + ".0", "EXE": EXE}
    text = (HERE / "AppxManifest.template.xml").read_text(encoding="utf-8")
    for k, v in values.items():
        text = text.replace("{" + k + "}", escape(v, {'"': "&quot;"}))
    (pkg / "AppxManifest.xml").write_text(text.replace("{FILE_TYPES}", types), encoding="utf-8")


def sdk(tool: str) -> str:
    hits = sorted(Path(r"C:\Program Files (x86)\Windows Kits\10\bin").glob(f"10.*/x64/{tool}.exe"))
    if not hits:
        sys.exit(f"{tool}.exe not found: install the Windows SDK (winget install Microsoft.WindowsSDK.10.0.26100)")
    return str(hits[-1])


def tool(*cmd) -> None:
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, errors="replace")
    if r.returncode:
        sys.exit(f"{Path(str(cmd[0])).name} failed:\n" + (r.stdout + r.stderr)[-3000:])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-pack", action="store_true")
    args = ap.parse_args()
    ident = json.loads((HERE / "identity.json").read_text(encoding="utf-8"))
    if not re.fullmatch(r"[1-9]\d*\.\d+\.\d+", ident["version"]):
        sys.exit("version must look like 1.2.3 (the Store needs the fourth number to be 0)")
    out, pkg = OUT, OUT / "package"
    if pkg.exists():
        shutil.rmtree(pkg)
    pkg.mkdir(parents=True)
    print(f"building in {OUT}\nruntime…"); stage_runtime(pkg)
    print("libraries…"); dists = stage_libraries(pkg)
    print("app and tools…"); stage_app(pkg, ident)
    stage_docs(pkg, ident, dists)
    print("logos, manifest…"); stage_assets(pkg)
    write_manifest(pkg, ident)
    # the installed folder is read-only: compile now, or every start would be slow
    for d in ("Lib", "app", "packages"):
        compileall.compile_dir(pkg / d, quiet=2, workers=0, stripdir=str(pkg), force=True,
                               invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
    cfg = out / "priconfig.xml"
    tool(sdk("makepri"), "createconfig", "/cf", cfg, "/dq", "en-US", "/o")
    # index only the logos: the libraries hold thousands of unrelated files
    pri_src = out / "pri"
    shutil.rmtree(pri_src, ignore_errors=True)
    shutil.copytree(pkg / "Assets", pri_src / "Assets")
    tool(sdk("makepri"), "new", "/pr", pri_src, "/cf", cfg, "/mn", pkg / "AppxManifest.xml",
         "/of", pkg / "resources.pri", "/o")
    shutil.rmtree(pri_src)
    cfg.unlink()
    size = sum(f.stat().st_size for f in pkg.rglob("*") if f.is_file())
    print(f"package folder: {size / 1e6:.0f} MB")
    if not args.no_pack:
        name = re.sub(r"\W+", "", ident["app_name"]) or "App"
        msix = out / f"{name}_{ident['version']}.0_x64.msix"
        tool(sdk("makeappx"), "pack", "/o", "/h", "SHA256", "/d", pkg, "/p", msix)
        print(f"{msix}  {msix.stat().st_size / 1e6:.0f} MB")
    if "PLACEHOLDER" in ident["identity_name"]:
        print("NOTE: identity.json still has placeholder values: good for testing, the Store will refuse it.")


if __name__ == "__main__":
    main()
