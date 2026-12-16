"""Store screenshots of the real window, plus the listing logo.

    python store/make_store_images.py SAMPLE_FILES_DIR"""
import ctypes
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
ctypes.windll.shcore.SetProcessDpiAwareness(1)
from PIL import Image, ImageDraw  # noqa: E402
import win32gui  # noqa: E402
import win32ui  # noqa: E402

import json  # noqa: E402
import uniconv  # noqa: E402

ident = json.loads((Path(__file__).resolve().parent / "identity.json").read_text(encoding="utf-8"))
uniconv.APP_NAME = ident["app_name"]  # the name customers see, before the window is loaded
uniconv.BRAND.update(name=ident["app_name"], version=ident["version"], publisher=ident["publisher_name"],
                     support=ident["support_contact"], source=ident["source_url"])
from uniconv import gui  # noqa: E402

out = Path(__file__).resolve().parent / "images"
out.mkdir(exist_ok=True)
gui.draw_icon(300).save(out / "store-logo-300x300.png")
samples = Path(sys.argv[1])
work = Path(tempfile.mkdtemp(prefix="uniconv_shots_"))
gui.SETTINGS = work / "settings.json"
names = {"sample.heic": "Beach sunset.heic", "sample.mkv": "Birthday party.mkv", "sample.flac": "Piano recital.flac",
         "sample.docx": "Project report.docx", "sample.pptx": "Team update.pptx", "sample.xlsx": "Budget 2026.xlsx",
         "sample.pdf": "Contract.pdf", "sample.md": "Meeting notes.md", "sample.svg": "Logo.svg",
         "sample.epub": "Travel guide.epub"}
files = [Path(shutil.copyfile(samples / a, work / b)) for a, b in names.items()]

app = gui.App()
app.title("Store screenshots")  # not in the pictures
W, H = 1600, 900
app.geometry(f"{W}x{H}+30+30")
app.out_dir.set(str(work / "Converted"))


def settle(sec=0.6):
    t = time.time()
    while time.time() - t < sec:
        app.update()
        time.sleep(0.02)


def grab(win, frame=False):
    """Picture of this window only, drawn by the window itself: whatever else is
    on the screen (other programs, pop-ups) can never end up in it."""
    hwnd = win32gui.GetParent(win.winfo_id())
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    screen = win32gui.GetWindowDC(hwnd)
    source = win32ui.CreateDCFromHandle(screen)
    memory, bitmap = source.CreateCompatibleDC(), win32ui.CreateBitmap()
    bitmap.CreateCompatibleBitmap(source, right - left, bottom - top)
    memory.SelectObject(bitmap)
    ok = ctypes.windll.user32.PrintWindow(hwnd, memory.GetSafeHdc(), 2)  # PW_RENDERFULLCONTENT
    im = Image.frombuffer("RGB", (right - left, bottom - top), bitmap.GetBitmapBits(True), "raw", "BGRX", 0, 1).copy()
    memory.DeleteDC()
    source.DeleteDC()
    win32gui.ReleaseDC(hwnd, screen)
    win32gui.DeleteObject(bitmap.GetHandle())
    assert ok, "PrintWindow failed"
    x, y = win.winfo_rootx() - left, win.winfo_rooty() - top  # inner area, without the title bar
    return im.crop((x, 0 if frame else y, x + win.winfo_width(), y + win.winfo_height()))


def shot(name, dialog=None):
    settle()
    im = grab(app)
    if dialog is not None:
        top = grab(dialog, frame=True)
        at = ((im.width - top.width) // 2, (im.height - top.height) // 2)
        im = Image.blend(im, Image.new("RGB", im.size, "black"), 0.25)
        im.paste(top, at)
        ImageDraw.Draw(im).rectangle((at[0] - 1, at[1] - 1, at[0] + top.width, at[1] + top.height), outline="#8a8a8a")
    assert im.width >= 1366 and im.height >= 768, im.size
    im.save(out / name)
    print(name, im.size)


app.add_paths(files)
app.out_dir.set(r"D:\Converted")
shot("1-choose-formats.png")
app.out_dir.set(str(work / "Converted"))
app.start()
while app.running:
    settle(0.1)
bad = [j.error for j in app.jobs.values() if j.status != "done"]
assert not bad, bad
app.out_dir.set(r"D:\Converted")
shot("2-results.png")
app._toggle_theme()
shot("3-dark.png")
app._toggle_theme()
app._show_about()
settle(1.5)
shot("4-about.png", app.about)
app.destroy()
shutil.rmtree(work, ignore_errors=True)
