"""What differs when the app runs as a Microsoft Store (MSIX) package."""
from __future__ import annotations

import ctypes
import os
import sys
import tempfile
from pathlib import Path


def family_name() -> str | None:
    """The package family name, or None when not running from a package."""
    if sys.platform != "win32":
        return None
    try:
        fn = ctypes.windll.kernel32.GetCurrentPackageFamilyName
    except AttributeError:
        return None
    size = ctypes.c_uint32(0)
    if fn(ctypes.byref(size), None) != 122:  # ERROR_INSUFFICIENT_BUFFER = we have a package
        return None
    buf = ctypes.create_unicode_buffer(size.value)
    return buf.value if fn(ctypes.byref(size), buf) == 0 else None


def use_shared_temp() -> None:
    """Windows redirects a packaged app's AppData writes to a private copy that
    other programs cannot see. Microsoft Office runs outside the package, so
    work files must live in the package's own TempState folder, which is a real
    path for everyone (and is deleted when the app is uninstalled)."""
    fam = family_name()
    base = os.environ.get("LOCALAPPDATA")
    if not fam or not base:
        return
    tmp = Path(base) / "Packages" / fam / "TempState"
    try:
        tmp.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    os.environ["TEMP"] = os.environ["TMP"] = str(tmp)
    tempfile.tempdir = str(tmp)


def clean_temp() -> None:
    """Delete work files that were still locked when a conversion ended (by Word,
    for example). Only ever touches the package's private TempState folder."""
    fam = family_name()
    tmp = Path(tempfile.gettempdir())
    if not fam or tmp.name != "TempState" or tmp.parent.name != fam:
        return
    import shutil
    for p in tmp.iterdir():
        if p.name == "gen_py":  # pywin32's cache, in use
            continue
        try:
            if p.is_dir() and not p.is_symlink():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink()
        except OSError:
            pass  # still in use: next time


def documents_folder() -> Path:
    """The real Documents folder (it may be in OneDrive or have another name)."""
    try:
        class GUID(ctypes.Structure):
            _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16),
                        ("d", ctypes.c_ubyte * 8)]
        # FOLDERID_Documents {FDD39AD0-238F-46AF-ADB4-6C85480369C7}
        fid = GUID(0xFDD39AD0, 0x238F, 0x46AF,
                   (ctypes.c_ubyte * 8)(0xAD, 0xB4, 0x6C, 0x85, 0x48, 0x03, 0x69, 0xC7))
        out = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(fid), 0, None, ctypes.byref(out)) == 0:
            path = out.value
            ctypes.windll.ole32.CoTaskMemFree(out)
            if path:
                return Path(path)
    except Exception:  # noqa: BLE001
        pass
    return Path.home() / "Documents"
