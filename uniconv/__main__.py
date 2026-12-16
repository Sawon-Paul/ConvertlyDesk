"""Command line:

  python -m uniconv                         open the window
  python -m uniconv FILES... -t pdf         convert files (folders are searched)
  python -m uniconv --formats photo.heic    what can this file become?
  python -m uniconv --tools                 which engines are installed
"""
from __future__ import annotations

import argparse
import sys
import threading
from pathlib import Path

from . import (APP_NAME, Job, Tools, all_input_exts, default_target, ext_of, group_label,
               group_of, run_batch, targets_for)


def expand(paths: list[str]) -> list[Path]:
    exts = all_input_exts()
    out: list[Path] = []
    for p in map(Path, paths):
        if p.is_dir():
            out += sorted(f for f in p.rglob("*") if f.is_file() and ext_of(f) in exts)
        elif p.exists():
            out.append(p)
        else:
            print(f"not found: {p}", file=sys.stderr)
    return out


def make_shortcuts(folders=None) -> list[Path]:
    """Windows shortcuts that start the window without a console.
    Uses IShellLinkW directly: WScript.Shell turns non-ANSI folder names
    (e.g. ドキュメント) into '?' and produces a broken shortcut."""
    import os
    import pythoncom
    from win32com.shell import shell, shellcon
    app_dir = Path(__file__).resolve().parents[1]
    pyw = Path(sys.executable).with_name("pythonw.exe")
    if folders is None:
        folders = [shell.SHGetFolderPath(0, shellcon.CSIDL_DESKTOPDIRECTORY, None, 0),
                   shell.SHGetFolderPath(0, shellcon.CSIDL_PROGRAMS, None, 0)]
    made = []
    for folder in folders:
        lnk = Path(folder) / f"{APP_NAME}.lnk"
        link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None,
                                          pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IShellLink)
        link.SetPath(str(pyw if pyw.exists() else sys.executable))
        link.SetArguments(f'"{app_dir / "Universal Converter.pyw"}"')
        link.SetWorkingDirectory(str(app_dir))
        link.SetIconLocation(os.path.expandvars(r"%SystemRoot%\System32\imageres.dll"), 186)
        link.SetDescription("Convert images, audio, video, documents, spreadsheets and PDFs")
        link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(lnk), 0)
        made.append(lnk)
    return made


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):  # non-English file names on a Windows console
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(prog="uniconv", description=f"{APP_NAME} - convert any file.")
    ap.add_argument("files", nargs="*", help="files or folders")
    ap.add_argument("-t", "--to", help="target format, e.g. pdf, png, mp3, xlsx")
    ap.add_argument("-o", "--out", help="output folder (default: next to each file)")
    ap.add_argument("-q", "--quality", choices=("best", "balanced", "small"), default="best")
    ap.add_argument("--merge", action="store_true", help="combine all PDF results into one PDF")
    ap.add_argument("--formats", action="store_true", help="list possible targets for the files")
    ap.add_argument("--tools", action="store_true", help="show installed engines")
    ap.add_argument("--make-shortcuts", nargs="*", metavar="FOLDER",
                    help="create app shortcuts (default: Desktop and Start menu)")
    args = ap.parse_args(argv)

    if args.make_shortcuts is not None:
        for p in make_shortcuts(args.make_shortcuts or None):
            print(f"shortcut: {p}")
        return 0
    if args.tools:
        for name, ok, use in Tools.summary():
            print(f"  [{'x' if ok else ' '}] {name:22} {use}")
        return 0
    if not args.files:
        from .gui import main as gui_main
        gui_main()
        return 0

    files = expand(args.files)
    if args.formats:
        for f in files:
            e = ext_of(f)
            print(f"{f.name}  ({group_label(group_of(e) or '')}):  " + ", ".join(targets_for(e)))
        return 0

    jobs = []
    for i, f in enumerate(files):
        target = (args.to or default_target(ext_of(f)) or "").lower().lstrip(".")
        if target not in targets_for(ext_of(f)):
            print(f"SKIP {f.name}: cannot convert .{ext_of(f)} to .{target}")
            continue
        jobs.append(Job(f, target, id=i))
    if not jobs:
        return 1

    lock = threading.Lock()

    def on_update(j: Job):
        with lock:
            if j.status == "done":
                print(f"OK   {j.src.name} -> {', '.join(p.name for p in j.outputs)}  ({j.seconds:.1f}s)")
            elif j.status == "failed":
                print(f"FAIL {j.src.name}: {j.error}")

    cancel = threading.Event()
    try:
        merged = run_batch(jobs, Path(args.out) if args.out else None, args.quality,
                           args.merge, cancel, on_update)
    except KeyboardInterrupt:
        cancel.set()
        return 130
    if merged:
        print(f"Merged PDF: {merged}")
    ok = sum(j.status == "done" for j in jobs)
    print(f"\n{ok}/{len(jobs)} converted")
    return 0 if ok == len(jobs) else 2


if __name__ == "__main__":
    sys.exit(main())
