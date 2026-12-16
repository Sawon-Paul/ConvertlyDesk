"""Starts the window. Used by the Microsoft Store package and by
"Universal Converter.pyw":  python -m uniconv.launch [FILES...]

Files opened from Explorer ("Open with") go to the window that is already open:
Explorer starts the app once per selected file, and ten windows help nobody."""
from __future__ import annotations

import getpass
import json
import os
import sys
import threading
import time
import traceback

from . import packaged


def _pipe_name() -> str:
    return r"\\.\pipe\UniversalConverter-" + "".join(c for c in getpass.getuser() if c.isalnum())


class _Inbox(list):
    """Files waiting to be picked up by the window."""
    def __init__(self, files):
        super().__init__(files)
        self.closed = False  # the window is gone: accept nothing more
        self.lock = threading.Lock()

    def offer(self, files: list[str]) -> bool:
        with self.lock:
            if not self.closed:
                self.extend(files)
            return not self.closed

    def close(self) -> list[str]:
        with self.lock:
            self.closed = True
            return list(self)


def _hand_over(files: list[str]) -> bool:
    """Give the files to the window that is already open. False if there is
    none, or if it is just closing."""
    from multiprocessing.connection import Client
    try:
        with Client(_pipe_name(), "AF_PIPE") as c:
            c.send_bytes(json.dumps(files).encode("utf-8"))
            return c.poll(5) and c.recv_bytes() == b"ok"
    except (OSError, EOFError):  # also: between two callers
        return False


def _listen(inbox: _Inbox) -> bool:
    """Receive files from later starts. False if another window already does."""
    from multiprocessing.connection import Listener
    try:
        server = Listener(_pipe_name(), "AF_PIPE")
    except OSError:
        return False

    def serve():
        while True:
            try:
                with server.accept() as c:
                    files = json.loads(c.recv_bytes(1 << 20).decode("utf-8"))
                    ok = isinstance(files, list) and inbox.offer([str(f) for f in files])
                    c.send_bytes(b"ok" if ok else b"closing")
            except Exception:  # noqa: BLE001  (a caller that vanished)
                time.sleep(0.05)
    threading.Thread(target=serve, daemon=True).start()
    return True


def _restart(files: list[str]) -> None:
    """Open a new window for files that arrived while this one was closing."""
    import subprocess
    subprocess.Popen([sys.executable, "-m", "uniconv.launch", *files],
                     cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main(argv: list[str] | None = None) -> None:
    # a windowed program has no console: libraries that print must not crash
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
    files = [os.path.abspath(a) for a in (sys.argv[1:] if argv is None else argv)]
    try:
        packaged.use_shared_temp()
        inbox = _Inbox(files)
        only_window = _listen(inbox)
        end = time.time() + 15
        while not only_window and files and time.time() < end:
            if _hand_over(files):
                return
            time.sleep(0.1)
            only_window = _listen(inbox)  # the other window may have closed by now
        if only_window:
            packaged.clean_temp()
        from .gui import main as gui_main
        gui_main(inbox)
        late = inbox.close()
        if only_window:
            from .office import shutdown
            shutdown()  # Office lets go of its files first
            packaged.clean_temp()
        if late:
            _restart(late)
    except Exception:  # noqa: BLE001
        import tkinter
        from tkinter import messagebox
        tkinter.Tk().withdraw()
        hint = "" if packaged.family_name() else \
            "\n\nRun install.bat once to install the required libraries."
        messagebox.showerror("Could not start", traceback.format_exc()[-1500:] + hint)


if __name__ == "__main__":
    main()
