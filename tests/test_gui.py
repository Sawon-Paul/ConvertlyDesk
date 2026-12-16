"""Drive the real window: add files of every kind, change targets, convert,
check every row, take screenshots, test cancel.

    python tests/test_gui.py SAMPLES_DIR OUT_DIR
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__import__("os").environ.get("UNICONV_ROOT") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(ROOT))

from uniconv import gui  # noqa: E402

samples, out = Path(sys.argv[1]), Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
gui.SETTINGS = out / "settings.json"  # don't touch the user's real settings
problems: list[str] = []


def shot(app, name):
    from PIL import ImageGrab
    app.update()
    x, y = app.winfo_rootx(), app.winfo_rooty()
    w, h = app.winfo_width(), app.winfo_height()
    ImageGrab.grab((x, y, x + w, y + h), all_screens=True).save(out / name)


def wait(app, cond, timeout=300):
    t0 = time.time()
    while not cond():
        app.update()
        time.sleep(0.05)
        if time.time() - t0 > timeout:
            problems.append("timed out waiting")
            return


import ctypes  # noqa: E402
ctypes.windll.shcore.SetProcessDpiAwareness(1)  # same as the real app, so screenshots line up

# a 40 s video so there is time to press Cancel mid-encode
import subprocess  # noqa: E402
from uniconv.core import Tools, NOWIN  # noqa: E402
long_video = out / "long.mkv"
subprocess.run([Tools.ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i",
                "testsrc2=size=1280x720:rate=30:duration=40", "-c:v", "libx264", "-preset",
                "ultrafast", str(long_video)], check=True, creationflags=NOWIN)

app = gui.App()
app.geometry("1100x720+40+40")
app.attributes("-topmost", True)
app.update()
shot(app, "gui_empty.png")

files = [samples / n for n in ("sample.heic", "sample.png", "sample.mkv", "sample.flac", "sample.docx",
                                "sample.md", "sample.pptx", "sample.csv", "sample.xlsx", "sample.pdf",
                                "sample.epub", "sample.svg", "sample.wav")]
app.add_paths([str(f) for f in files] + [str(samples / "nope.xyz")])
app.add_paths([str(samples / "sample.png")])  # duplicate must be ignored
if len(app.jobs) != len(files):
    problems.append(f"expected {len(files)} rows, got {len(app.jobs)}")

# per-group "convert all": images -> webp
app._set_group_target("image", "webp")
for j in app.jobs.values():
    if j.src.suffix in (".heic", ".png") and j.target != "webp":
        problems.append(f"group target not applied to {j.src.name}")
# single row change via the in-cell dropdown (what a double-click opens): pdf -> png pages
from tkinter import ttk  # noqa: E402
pdf_iid = next(i for i, j in app.jobs.items() if j.src.name == "sample.pdf")
app.tree.see(pdf_iid)
app.update()
app._edit_target(pdf_iid)
app.update()
editors = [w for w in app.tree.winfo_children() if isinstance(w, ttk.Combobox)]
if len(editors) != 1:
    problems.append(f"in-cell editor not shown ({len(editors)})")
else:
    cb = editors[0]
    if "png" not in cb.cget("values"):
        problems.append(f"editor offers wrong formats: {cb.cget('values')}")
    cb.set("png")
    cb.event_generate("<<ComboboxSelected>>")
    app.update()
    if app.jobs[pdf_iid].target != "png" or app.tree.item(pdf_iid, "values")[2] != "PNG":
        problems.append("in-cell editor did not change the target")
    if cb.winfo_exists():
        problems.append("in-cell editor did not close")
# right-click "Convert to" path (menu action) on several rows at once
md_iid = next(i for i, j in app.jobs.items() if j.src.name == "sample.md")
docx_iid = next(i for i, j in app.jobs.items() if j.src.name == "sample.docx")
app.tree.selection_set((md_iid, docx_iid))
app._set_selected_target("html")
if {app.jobs[md_iid].target, app.jobs[docx_iid].target} != {"html"}:
    problems.append("multi-select target change failed")
app._set_selected_target("docx")  # docx->docx is not offered: must only change the .md file
if app.jobs[md_iid].target != "docx" or app.jobs[docx_iid].target != "html":
    problems.append("invalid target applied to a file that can't take it")
app.jobs[docx_iid].target = "pdf"
app._refresh_row(docx_iid)

app.out_mode.set("folder")
app.out_dir.set(str(out / "gui_out"))
app.quality.set("Balanced")
app.update()
shot(app, "gui_ready.png")

app.start()
wait(app, lambda: app.running)
time.sleep(0.5)
shot(app, "gui_running.png")
wait(app, lambda: not app.running)
shot(app, "gui_done.png")

for iid, j in app.jobs.items():
    row = app.tree.item(iid, "values")
    print(f"{j.status:8} {j.src.name:14} -> {j.target:5} | {row[3]}")
    if j.status != "done":
        problems.append(f"{j.src.name}: {j.status} {j.error}")
    for p in j.outputs:
        if not p.exists():
            problems.append(f"missing output {p}")

app._toggle_theme()
shot(app, "gui_dark.png")
app._toggle_theme()

# cancel test: a long video encode, cancelled after a moment
app.clear()
app.add_paths([str(long_video)])
j = next(iter(app.jobs.values()))
j.target = "webm"
app.quality.set("Best quality")
app.start()
wait(app, lambda: j.status == "running" and j.progress > 0.02)
shot(app, "gui_progress.png")
print(f"progress before cancel: {j.progress:.0%}")
t_cancel = time.time()
app._go_or_cancel()
wait(app, lambda: not app.running, 60)
print(f"cancel test: {j.status} in {time.time() - t_cancel:.1f}s | {app.status.cget('text')}")
if j.status != "cancelled":
    problems.append(f"cancel: job ended as {j.status}")
leftovers = list((out / "gui_out").glob("long*.webm"))
if leftovers:
    problems.append(f"cancelled job left a partial file: {leftovers}")

app._on_close()
print("PROBLEMS:" if problems else "GUI test passed", *problems, sep="\n  ")
sys.exit(1 if problems else 0)
