"""Microsoft Office (Word / PowerPoint / Excel) automation.

Office COM objects must be used from the thread that created them, so every
call goes through one dedicated worker thread. Office is started as a
separate hidden instance (DispatchEx) so documents the user has open are
never touched, and macros are force-disabled for safety.
"""
from __future__ import annotations

import atexit
import csv
import io
import queue
import subprocess
import threading
from concurrent.futures import Future, TimeoutError as FutureTimeout
from pathlib import Path

from .core import NOWIN, Tools

MSO_FORCE_DISABLE_MACROS = 3
EXE = {"Word": "WINWORD.EXE", "PowerPoint": "POWERPNT.EXE", "Excel": "EXCEL.EXE"}
TIMEOUT = 300  # seconds for one document


def _pids(exe: str) -> set[int]:
    try:
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {exe}", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, creationflags=NOWIN, timeout=20).stdout
        return {int(row[1]) for row in csv.reader(io.StringIO(out)) if len(row) > 1 and row[1].isdigit()}
    except Exception:
        return set()


def _kill(pid: int) -> None:
    subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, creationflags=NOWIN)


def _pid_of(app, name: str) -> int | None:
    """Process id of this exact Office instance, via its own main window:
    Excel exposes the window handle; Word/PowerPoint get a unique caption that
    is then looked up. Never confused by other Office processes starting."""
    try:
        import uuid
        import win32gui
        import win32process
        if name == "Excel":
            hwnd = app.Hwnd
        else:
            tag = f"uniconv-{uuid.uuid4().hex}"
            app.Caption = tag
            hwnd = win32gui.FindWindow(None, tag)
        return win32process.GetWindowThreadProcessId(hwnd)[1] if hwnd else None
    except Exception:  # noqa: BLE001
        return None


def _dismiss_dialogs(pid: int | None) -> int:
    """Answer "No" to message boxes of our own hidden instance; returns how many.

    After a Word file was opened with another program ("Open with"), Word asks at
    its next start whether to become the default program again, even when it is
    automated. While that box is open, .doc files cannot be opened or saved."""
    if not pid:
        return 0
    import win32gui
    import win32process
    found: list[int] = []

    def look(hwnd, _):
        try:
            if (win32gui.IsWindowVisible(hwnd) and win32gui.GetClassName(hwnd) == "#32770"
                    and win32process.GetWindowThreadProcessId(hwnd)[1] == pid):
                found.append(hwnd)
        except Exception:  # noqa: BLE001  (the window has just closed)
            pass

    try:
        win32gui.EnumWindows(look, None)
        for hwnd in found:
            win32gui.PostMessage(hwnd, 0x0111, 7, 0)      # WM_COMMAND IDNO: plain message box
            win32gui.PostMessage(hwnd, 0x0400 + 102, 7, 0)  # TDM_CLICK_BUTTON: task dialog
            win32gui.PostMessage(hwnd, 0x0010, 0, 0)      # WM_CLOSE: anything else
    except Exception:  # noqa: BLE001
        pass
    return len(found)


class _OfficeWorker:
    def __init__(self):
        self.q: "queue.Queue" = queue.Queue()
        self.apps: dict = {}
        self.pids: dict[str, int] = {}   # our hidden instances only, never the user's
        self.busy_app: str | None = None
        self.stuck = False
        self.dismissed = 0               # message boxes closed so far
        self.thread = threading.Thread(target=self._loop, name="office-com", daemon=True)
        self.thread.start()

    def _loop(self):
        import pythoncom
        pythoncom.CoInitialize()
        try:
            while True:
                item = self.q.get()
                if item is None:
                    break
                fn, args, fut = item
                if not fut.set_running_or_notify_cancel():
                    continue
                try:
                    fut.set_result(fn(self, *args))
                except BaseException as e:  # noqa: BLE001 - hand every error to the caller
                    fut.set_exception(e)
        finally:
            self._quit_all()
            pythoncom.CoUninitialize()

    def call(self, fn, *args, timeout: float = TIMEOUT, cancel=None):
        import time
        fut: Future = Future()
        self.q.put((fn, args, fut))
        deadline = time.monotonic() + timeout
        while True:
            try:
                return fut.result(timeout=0.5)
            except FutureTimeout:
                if cancel is not None and cancel.is_set():
                    self._abort(fut)
                    from .core import Cancelled
                    raise Cancelled() from None
                if time.monotonic() > deadline:
                    name = self._abort(fut)
                    raise RuntimeError(f"Microsoft {name or 'Office'} stopped responding "
                                       f"(gave up after {int(timeout)}s)") from None

    def clear_dialogs(self, name: str, wait: float = 0.0) -> bool:
        """Close message boxes of our instance. With `wait`, give one that is
        about to appear that many seconds to do so."""
        import time
        import pythoncom
        end, seen = time.monotonic() + wait, False
        while True:
            n = _dismiss_dialogs(self.pids.get(name))
            if n:
                seen = True
                self.dismissed += n
                end = max(end, time.monotonic() + 0.3)  # until it is really gone
            elif time.monotonic() >= end:
                return seen
            pythoncom.PumpWaitingMessages()
            time.sleep(0.05)

    def _abort(self, fut: Future) -> str | None:
        """Office is stuck (usually an invisible dialog) or the user cancelled.
        Kill only the hidden instance we started; the COM call then fails and
        the worker carries on with a fresh instance next time."""
        fut.cancel()
        name = self.busy_app
        pid = self.pids.pop(name, None) if name else None
        if pid:
            _kill(pid)
            self.apps.pop(name, None)
            try:
                fut.result(timeout=30)
            except BaseException:  # noqa: BLE001
                pass
        if not fut.done():
            self.stuck = True  # caller replaces this worker
        return name

    def app(self, name: str):
        import win32com.client
        self.busy_app = name
        app = self.apps.get(name)
        if app is not None:
            try:
                _ = app.Name  # still alive?
                self.clear_dialogs(name)
                return app
            except Exception:
                self.apps.pop(name, None)
                self.pids.pop(name, None)
        before = _pids(EXE[name])
        app = win32com.client.DispatchEx(f"{name}.Application")
        pid = _pid_of(app, name)
        if not pid:  # fallback: the one new process (ambiguous if others start too)
            new = _pids(EXE[name]) - before
            pid = new.pop() if len(new) == 1 else None
        if pid:
            self.pids[name] = pid
        try:
            app.AutomationSecurity = MSO_FORCE_DISABLE_MACROS
        except Exception:
            pass
        if name == "Word":
            app.Visible = False
            app.DisplayAlerts = 0
        elif name == "Excel":
            app.Visible = False
            app.DisplayAlerts = False
            app.AskToUpdateLinks = False
            app.ScreenUpdating = False
        elif name == "PowerPoint":
            app.DisplayAlerts = 1  # ppAlertsNone
        self.apps[name] = app
        self.clear_dialogs(name, wait=0.6)
        return app

    def _quit_all(self):
        for app in list(self.apps.values()):
            try:
                app.Quit()
            except Exception:
                pass
        self.apps.clear()
        for pid in self.pids.values():  # in case Quit() left a process behind
            if pid in _pids("WINWORD.EXE") | _pids("POWERPNT.EXE") | _pids("EXCEL.EXE"):
                _kill(pid)
        self.pids.clear()


_worker: _OfficeWorker | None = None
_worker_lock = threading.Lock()


def _get_worker() -> _OfficeWorker:
    global _worker
    with _worker_lock:
        if _worker is None or not _worker.thread.is_alive():
            _worker = _OfficeWorker()
        return _worker


_call_lock = threading.Lock()


def _with_retry(w: _OfficeWorker, fn, *args):
    """Run fn once more if it failed while a message box was blocking Office."""
    before = w.dismissed
    try:
        return fn(w, *args)
    except Exception:  # noqa: BLE001
        if w.busy_app:
            w.clear_dialogs(w.busy_app, wait=0.3)
        if w.dismissed == before:
            raise
    return fn(w, *args)


def _close(document, *args, **kw) -> None:
    """Close a document; a failure here must not hide the error that caused it."""
    try:
        document.Close(*args, **kw)
    except Exception:  # noqa: BLE001
        pass


def call(fn, *args, timeout: float = TIMEOUT, cancel=None):
    """Run fn(worker, *args) on the Office thread, one document at a time (so a
    timeout always refers to the document that is actually being processed)."""
    global _worker
    with _call_lock:
        w = _get_worker()
        try:
            return w.call(_with_retry, fn, *args, timeout=timeout, cancel=cancel)
        finally:
            if w.stuck or not w.thread.is_alive():
                with _worker_lock:
                    if _worker is w:
                        _worker = None


def shutdown() -> None:
    """Close the hidden Office instances (called when a batch finishes)."""
    global _worker
    with _worker_lock:
        w, _worker = _worker, None
    if w and w.thread.is_alive():
        w.q.put(None)
        w.thread.join(timeout=30)


atexit.register(shutdown)


def available(app: str) -> bool:
    return Tools.office(app)


# --------------------------------------------------------------------------
WORD_FORMATS = {"docx": 16, "doc": 0, "odt": 23, "rtf": 6, "txt": 2}
PPT_FORMATS = {"pdf": 32, "pptx": 24, "ppt": 1, "odp": 35}
EXCEL_FORMATS = {"xlsx": 51, "xls": 56, "ods": 60}


def _embed_linked_pictures(doc) -> None:
    """Pictures that are links to outside files (typical for web pages) make
    Word show an invisible 'update links?' prompt on save, which hangs it.
    Store them inside the document and cut the links."""
    for collection in (doc.InlineShapes, doc.Shapes):
        try:
            count = collection.Count
        except Exception:
            continue
        for i in range(count, 0, -1):
            try:
                link = collection.Item(i).LinkFormat
                if link is not None:
                    link.SavePictureWithDocument = True
                    link.BreakLink()
            except Exception:
                pass  # not a linked picture


def _word(w: _OfficeWorker, src: str, dst: str, fmt: str, quality: str):
    app = w.app("Word")
    doc = app.Documents.Open(FileName=src, ConfirmConversions=False, ReadOnly=True,
                             AddToRecentFiles=False, Visible=False, NoEncodingDialog=True)
    try:
        _embed_linked_pictures(doc)
        if fmt == "pdf":
            doc.ExportAsFixedFormat(OutputFileName=dst, ExportFormat=17, OpenAfterExport=False,
                                    OptimizeFor=1 if quality == "small" else 0,
                                    CreateBookmarks=1, DocStructureTags=True)
        elif fmt == "txt":
            # 7 = encoded text, 65001 = UTF-8. Positional on purpose: passed by
            # name, Encoding is silently ignored and Word writes the ANSI code page.
            doc.SaveAs2(dst, 7, False, "", False, "", False, False, False, False, False, 65001)
        else:
            doc.SaveAs2(FileName=dst, FileFormat=WORD_FORMATS[fmt], AddToRecentFiles=False)
    finally:
        _close(doc, SaveChanges=0)


def _powerpoint(w: _OfficeWorker, src: str, dst: str, fmt: str, quality: str):
    app = w.app("PowerPoint")
    pres = app.Presentations.Open(src, ReadOnly=True, Untitled=False, WithWindow=False)
    try:
        pres.SaveAs(dst, PPT_FORMATS[fmt])
    finally:
        _close(pres)


def _excel(w: _OfficeWorker, src: str, dst: str, fmt: str, quality: str):
    app = w.app("Excel")
    wb = app.Workbooks.Open(src, UpdateLinks=0, ReadOnly=True,
                            IgnoreReadOnlyRecommended=True, AddToMru=False)
    try:
        if fmt == "pdf":
            wb.ExportAsFixedFormat(Type=0, Filename=dst, Quality=1 if quality == "small" else 0,
                                   IncludeDocProperties=True, IgnorePrintAreas=False,
                                   OpenAfterPublish=False)
        else:
            try:
                wb.CheckCompatibility = False
            except Exception:
                pass
            wb.SaveAs(dst, EXCEL_FORMATS[fmt])
    finally:
        _close(wb, SaveChanges=False)


def _run_into(dst: Path, job) -> None:
    """Let Office write into a private temp folder, then move the finished file
    into place: if Office is killed (hang, cancel) its half-written output and
    its own ~mso*.tmp scratch files never appear in the user's folder."""
    import shutil
    import tempfile
    with tempfile.TemporaryDirectory(prefix="uniconv_office_") as tmp:
        tmp_dst = Path(tmp) / dst.name
        job(str(tmp_dst))
        if not tmp_dst.exists():
            raise RuntimeError("Office did not write the output file")
        shutil.move(str(tmp_dst), str(dst))


def _timeout_for(src: Path) -> float:
    """Give big documents time to finish: 5 minutes plus 2 minutes per MB, at
    most 1 hour. A hang (an invisible Office dialog) is still caught."""
    try:
        mb = src.stat().st_size / 1e6
    except OSError:
        mb = 0
    return min(3600.0, TIMEOUT + 120.0 * mb)


def word(src: Path, dst: Path, fmt: str, quality: str, cancel=None) -> None:
    _run_into(dst, lambda tmp_dst: call(_word, str(src.resolve()), tmp_dst, fmt, quality,
                                        timeout=_timeout_for(src), cancel=cancel))


def powerpoint(src: Path, dst: Path, fmt: str, quality: str, cancel=None) -> None:
    _run_into(dst, lambda tmp_dst: call(_powerpoint, str(src.resolve()), tmp_dst, fmt, quality,
                                        timeout=_timeout_for(src), cancel=cancel))


def excel(src: Path, dst: Path, fmt: str, quality: str, cancel=None) -> None:
    _run_into(dst, lambda tmp_dst: call(_excel, str(src.resolve()), tmp_dst, fmt, quality,
                                        timeout=_timeout_for(src), cancel=cancel))
