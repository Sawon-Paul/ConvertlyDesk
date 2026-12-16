"""Desktop window for Universal Converter (Tkinter + Sun Valley theme)."""
from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import APP_NAME, BRAND, __version__, packaged
from .batch import Job, run_batch
from .core import (Tools, all_input_exts, default_target, ext_of, group_label, group_of,
                   needs_office, targets_for)

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    BaseTk = TkinterDnD.Tk
    HAS_DND = True
except Exception:  # drag & drop is optional
    BaseTk = tk.Tk
    HAS_DND = False

SETTINGS = Path(os.environ.get("APPDATA", Path.home())) / "UniversalConverter" / "settings.json"
DOCS = Path(__file__).resolve().parents[1] / "docs"
QUALITY_LABELS = {"best": "Best quality", "balanced": "Balanced", "small": "Smaller files"}
GROUP_ORDER = ["image", "audio", "video", "document", "presentation", "data", "pdf"]


def load_settings() -> dict:
    try:
        return json.loads(SETTINGS.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_settings(data: dict) -> None:
    try:
        SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass


def reveal(path: Path) -> None:
    """Open Explorer with the file selected (or open the folder)."""
    path = Path(path)
    if path.is_file():
        subprocess.Popen(["explorer", "/select,", str(path)])
    elif path.exists():
        os.startfile(str(path))


def make_icon(size: int = 64):
    from PIL import ImageTk
    return ImageTk.PhotoImage(draw_icon(size))


def draw_icon(size: int):
    """The app icon (two arrows in a rounded square); also used for the Store logos."""
    from PIL import Image, ImageDraw
    s = size * 4
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((8, 8, s - 8, s - 8), radius=s // 5, fill=(0, 103, 192, 255))
    w = s // 14
    d.line((s * .25, s * .38, s * .72, s * .38), fill="white", width=w)
    d.polygon([(s * .66, s * .26), (s * .80, s * .38), (s * .66, s * .50)], fill="white")
    d.line((s * .75, s * .62, s * .28, s * .62), fill="white", width=w)
    d.polygon([(s * .34, s * .50), (s * .20, s * .62), (s * .34, s * .74)], fill="white")
    return im.resize((size, size), Image.Resampling.LANCZOS)


class App(BaseTk):
    def __init__(self, inbox: list | None = None):
        super().__init__()
        self.inbox = inbox if inbox is not None else []   # files sent by later starts
        self.px = max(1.0, self.winfo_fpixels("1i") / 96)  # 1.5 on a 150 % display
        self.settings = load_settings()
        self.title(APP_NAME)
        self._place_window()
        try:
            self._icon = make_icon()
            self.iconphoto(True, self._icon)
        except Exception:
            pass

        self.jobs: dict[str, Job] = {}       # tree iid -> job
        self.next_id = 0
        self.running = False
        self.cancel_event = threading.Event()
        self.events: "queue.Queue" = queue.Queue()
        self.last_outputs: list[Path] = []
        self.group_vars: dict[str, tk.StringVar] = {}

        self.quality = tk.StringVar(value=QUALITY_LABELS.get(self.settings.get("quality", "best"), "Best quality"))
        self.out_mode = tk.StringVar(value=self.settings.get("out_mode", "folder"))
        self.out_dir = tk.StringVar(value=self.settings.get(
            "out_dir", str(packaged.documents_folder() / "Converted")))
        self.merge = tk.BooleanVar(value=self.settings.get("merge", False))
        self.theme = self.settings.get("theme", "light")

        self._apply_theme()
        self._build()
        self._refresh_groups()
        self._update_summary()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._poll)

    # ------------------------------------------------------------------ UI
    def _place_window(self):
        """Last size and place, unless that is (partly) off today's screens."""
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        mw, mh = min(int(1020 * self.px), sw), min(int(560 * self.px), sh - 80)
        self.minsize(mw, mh)
        w, h = min(int(1040 * self.px), sw), min(int(700 * self.px), sh - 80)
        x, y = (sw - w) // 2, max(0, (sh - h) // 3)
        m = re.fullmatch(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", str(self.settings.get("geometry", "")))
        if m:
            gw, gh, gx, gy = map(int, m.groups())
            vx, vy = self.winfo_vrootx(), self.winfo_vrooty()
            vw, vh = max(self.winfo_vrootwidth(), sw), max(self.winfo_vrootheight(), sh)
            if (gw >= mw and gh >= mh and vx - 20 <= gx <= vx + vw - 200
                    and vy - 5 <= gy <= vy + vh - 120):
                w, h, x, y = gw, gh, gx, gy
        self.geometry(f"{w}x{h}+{x}+{y}")

    def _apply_theme(self):
        try:
            import sv_ttk
            sv_ttk.set_theme(self.theme)
            # the theme's fonts are fixed pixel sizes: tiny on 150-200 % displays
            from tkinter import font as tkfont
            if not hasattr(self, "_font_px"):
                self._font_px = {n: tkfont.nametofont(n, root=self).cget("size") for n in tkfont.names(self)
                                 if n.startswith("SunValley")}
            for n, size in self._font_px.items():
                if size < 0:
                    tkfont.nametofont(n, root=self).configure(size=round(size * self.px))
        except Exception:
            ttk.Style(self).theme_use("vista" if "vista" in ttk.Style(self).theme_names() else "clam")
        style = ttk.Style(self)
        style.configure("Title.TLabel", font=("Segoe UI Semibold", 18))
        style.configure("Sub.TLabel", font=("Segoe UI", 10), foreground="#888")
        style.configure("Drop.TLabel", font=("Segoe UI", 12), anchor="center", justify="center")
        style.configure("Treeview", rowheight=int(30 * self.px))

    def _build(self):
        pad = {"padx": 16}
        # header
        head = ttk.Frame(self)
        head.pack(fill="x", pady=(14, 6), **pad)
        ttk.Label(head, text=APP_NAME, style="Title.TLabel").pack(side="left")
        ttk.Label(head, text="   Images · Audio · Video · Documents · Slides · Spreadsheets · PDF",
                  style="Sub.TLabel").pack(side="left", pady=(8, 0))
        ttk.Button(head, text="◐", width=3, command=self._toggle_theme).pack(side="right")
        ttk.Button(head, text="About", command=self._show_about).pack(side="right", padx=6)

        # drop zone: dashed rounded box drawn on a canvas (redrawn on resize/theme/hover)
        self.drop = tk.Canvas(self, height=int(92 * self.px), highlightthickness=0, cursor="hand2")
        self.drop.pack(fill="x", pady=(6, 10), **pad)
        self._drop_hover = False
        self.drop.bind("<Configure>", lambda e: self._draw_drop())
        self.drop.bind("<Enter>", lambda e: self._set_drop_hover(True))
        self.drop.bind("<Leave>", lambda e: self._set_drop_hover(False))
        self.drop.bind("<Button-1>", lambda e: self.add_files_dialog())
        btns = ttk.Frame(self)
        btns.pack(fill="x", **pad)
        ttk.Button(btns, text="Add files…", command=self.add_files_dialog).pack(side="left")
        ttk.Button(btns, text="Add folder…", command=self.add_folder_dialog).pack(side="left", padx=6)
        ttk.Button(btns, text="Remove selected", command=self.remove_selected).pack(side="left")
        ttk.Button(btns, text="Clear list", command=self.clear).pack(side="left", padx=6)
        self.summary = ttk.Label(btns, text="", style="Sub.TLabel")
        self.summary.pack(side="right")

        # queue
        body = ttk.Frame(self)
        cols = ("file", "type", "target", "status")
        self.tree = ttk.Treeview(body, columns=cols, show="headings", selectmode="extended")
        for c, text, w, st in (("file", "File", 260, True), ("type", "Type", 170, False),
                               ("target", "Convert to  ▾", 110, False), ("status", "Status", 320, True)):
            self.tree.heading(c, text=text, anchor="w")
            self.tree.column(c, width=int(w * self.px), stretch=st, anchor="w")
        sb = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self._color_tags()
        self.tree.bind("<Double-1>", self._on_double)
        self.tree.bind("<Button-3>", self._on_right)
        self.tree.bind("<Delete>", lambda e: self.remove_selected())
        self.tree.bind("<Control-a>", lambda e: self.tree.selection_set(self.tree.get_children()))
        self.empty_hint = ttk.Label(self.tree, style="Sub.TLabel", text=(
            "Your files will appear here.\n\nEach file gets its own target format: "
            "double-click the  “Convert to”  cell to change it."), justify="center")

        # per-group "convert all" bar
        self.groups_bar = ttk.Frame(self)

        # options
        opts = ttk.Frame(self)
        ttk.Label(opts, text="Quality").pack(side="left")
        ttk.Combobox(opts, textvariable=self.quality, values=list(QUALITY_LABELS.values()),
                     state="readonly", width=14).pack(side="left", padx=(6, 18))
        ttk.Radiobutton(opts, text="Save next to originals", value="same",
                        variable=self.out_mode, command=self._out_mode_changed).pack(side="left")
        ttk.Radiobutton(opts, text="Save to", value="folder",
                        variable=self.out_mode, command=self._out_mode_changed).pack(side="left", padx=(12, 4))
        self.out_entry = ttk.Entry(opts, textvariable=self.out_dir)
        self.out_entry.pack(side="left", fill="x", expand=True)
        self.out_btn = ttk.Button(opts, text="…", width=3, command=self._pick_out)
        self.out_btn.pack(side="left", padx=4)
        ttk.Checkbutton(opts, text="Merge PDFs into one", variable=self.merge).pack(side="left", padx=(12, 0))
        self._out_mode_changed()

        # footer
        foot = ttk.Frame(self)
        self.bar = ttk.Progressbar(foot, mode="determinate")
        self.bar.pack(side="left", fill="x", expand=True, padx=(0, 12))
        self.status = ttk.Label(foot, text="", width=28)
        self.status.pack(side="left")
        ttk.Button(foot, text="Open output folder", command=self._open_output).pack(side="left", padx=6)
        self.go = ttk.Button(foot, text="Convert", style="Accent.TButton", width=14, command=self._go_or_cancel)
        self.go.pack(side="left")

        # bottom-up, so on small windows the file list shrinks, never the controls
        foot.pack(side="bottom", fill="x", pady=(12, 16), **pad)
        opts.pack(side="bottom", fill="x", pady=(8, 0), **pad)
        self.groups_bar.pack(side="bottom", fill="x", **pad)
        body.pack(fill="both", expand=True, pady=8, **pad)

        if HAS_DND:
            for w in (self, self.drop, self.tree):
                w.drop_target_register(DND_FILES)
                w.dnd_bind("<<Drop>>", lambda e: self.add_paths(self.tk.splitlist(e.data)))
        self.bind("<Control-o>", lambda e: self.add_files_dialog())
        self.bind("<Return>", lambda e: None if self.running else self.start())

    # ------------------------------------------------------------- adding
    def add_files_dialog(self):
        exts = " ".join(f"*.{e}" for e in sorted(all_input_exts()))
        files = filedialog.askopenfilenames(title="Choose files to convert",
                                            filetypes=[("All supported files", exts), ("All files", "*.*")])
        if files:
            self.add_paths(files)

    def add_folder_dialog(self):
        d = filedialog.askdirectory(title="Choose a folder (all supported files inside are added)")
        if d:
            self.add_paths([d])

    def add_paths(self, paths):
        exts = all_input_exts()
        files: list[Path] = []
        skipped: set[str] = set()
        need: set[str] = set()
        for p in map(Path, paths):
            if p.is_dir():
                for f in sorted(f for f in p.rglob("*") if f.is_file() and ext_of(f) in exts):
                    if targets_for(ext_of(f)):
                        files.append(f)
                    else:
                        need.add(ext_of(f))
            elif p.is_file():
                if ext_of(p) in exts and targets_for(ext_of(p)):
                    files.append(p)
                elif needs_office(ext_of(p)):
                    need.add(ext_of(p))
                else:
                    skipped.add(p.suffix.lower() or p.name)
        queued = {str(j.src).lower() for j in self.jobs.values() if j.status != "done"}
        added = 0
        for f in files:
            if str(f).lower() in queued:
                continue
            g = group_of(ext_of(f))
            remembered = self.group_vars.get(g).get() if g in self.group_vars else \
                self.settings.get("targets", {}).get(g)
            options = targets_for(ext_of(f))
            target = remembered if remembered in options and remembered != ext_of(f) else default_target(ext_of(f))
            job = Job(f, target, id=self.next_id)
            self.next_id += 1
            iid = str(job.id)
            self.jobs[iid] = job
            self.tree.insert("", "end", iid=iid, values=self._row(job))
            queued.add(str(f).lower())
            added += 1
        self._refresh_groups()
        self._update_summary()
        msg = f"Added {added} file{'s' * (added != 1)}" if added else "Nothing new to add"
        if skipped:
            msg += f" · skipped unsupported: {', '.join(sorted(skipped)[:6])}"
        self.status.config(text=msg if len(msg) < 40 else msg[:38] + "…")
        need = {e for e in need if needs_office(e)}
        if need:
            messagebox.showinfo(APP_NAME, "\n".join(
                f".{e} files can only be read when {needs_office(e)} is installed on this PC."
                for e in sorted(need)) + "\n\nNewer file types such as .docx and .pptx work without it.")
        if skipped and not added:
            messagebox.showinfo(APP_NAME, "These files can't be converted:\n" + ", ".join(sorted(skipped)))

    def _row(self, j: Job):
        g = group_of(ext_of(j.src)) or ""
        kind = f"{group_label(g).split(' ')[0]} · {ext_of(j.src).upper()}"
        if j.status == "waiting":
            st = "Ready"
        elif j.status == "running":
            st = f"Converting…  {int(j.progress * 100)}%"
        elif j.status == "done":
            names = [p.name for p in j.outputs]
            st = "✓  " + names[0] + (f"  (+{len(names) - 1} more)" if len(names) > 1 else "")
        elif j.status == "failed":
            st = "✗  " + j.error[:120]
        else:
            st = "Cancelled"
        return (j.src.name, kind, j.target.upper(), st)

    def _refresh_row(self, iid: str):
        j = self.jobs.get(iid)
        if j and self.tree.exists(iid):
            tags = (j.status,) if j.status in ("done", "failed", "cancelled") else ()
            self.tree.item(iid, values=self._row(j), tags=tags)

    # ------------------------------------------------- per-group targets
    def _refresh_groups(self):
        for w in self.groups_bar.winfo_children():
            w.destroy()
        by_group: dict[str, list[Job]] = {}
        for j in self.jobs.values():
            by_group.setdefault(group_of(ext_of(j.src)) or "", []).append(j)
        if not by_group:
            self.empty_hint.place(relx=0.5, rely=0.45, anchor="center")
            return
        self.empty_hint.place_forget()
        ttk.Label(self.groups_bar, text="Convert all").grid(row=0, column=0, sticky="w", padx=(0, 10))
        slot = 0
        for g in sorted(by_group, key=lambda k: GROUP_ORDER.index(k) if k in GROUP_ORDER else 99):
            jobs = by_group[g]
            common = None
            for j in jobs:
                t = targets_for(ext_of(j.src))
                common = [x for x in (common if common is not None else t) if x in t]
            if not common:
                continue
            current = {j.target for j in jobs}
            var = self.group_vars.setdefault(g, tk.StringVar())
            var.set(current.pop() if len(current) == 1 else "mixed")
            f = ttk.Frame(self.groups_bar)
            f.grid(row=slot // 4, column=1 + slot % 4, sticky="w", padx=(0, 16), pady=2)
            slot += 1
            ttk.Label(f, text=f"{group_label(g).split(' ')[0]} ({len(jobs)})", width=15).pack(side="left")
            cb = ttk.Combobox(f, textvariable=var, values=common, state="readonly", width=7)
            cb.pack(side="left", padx=4)
            cb.bind("<<ComboboxSelected>>", lambda e, g=g, v=var: self._set_group_target(g, v.get()))

    def _set_group_target(self, g: str, target: str):
        for iid, j in self.jobs.items():
            if group_of(ext_of(j.src)) == g and j.status != "running" and target in targets_for(ext_of(j.src)):
                j.target = target
                if j.status != "done":
                    j.status = "waiting"
                self._refresh_row(iid)
        self.settings.setdefault("targets", {})[g] = target
        self._update_summary()

    # ------------------------------------------------------------ editing
    def _on_double(self, event):
        iid = self.tree.identify_row(event.y)
        col = self.tree.identify_column(event.x)
        if not iid:
            if not self.jobs:
                self.add_files_dialog()
            return
        j = self.jobs[iid]
        if col == "#3" and j.status != "running":
            self._edit_target(iid)
        elif j.status == "done" and j.outputs:
            reveal(j.outputs[0])
        elif j.status == "failed":
            messagebox.showerror(APP_NAME, f"{j.src.name}\n\n{j.error}")
        else:
            self._edit_target(iid)

    def _edit_target(self, iid: str):
        j = self.jobs[iid]
        bbox = self.tree.bbox(iid, "#3")
        if not bbox:
            return
        x, y, w, h = bbox
        var = tk.StringVar(value=j.target)
        cb = ttk.Combobox(self.tree, textvariable=var, values=targets_for(ext_of(j.src)), state="readonly")
        cb.place(x=x, y=y, width=max(w, 110), height=h)
        cb.focus_set()

        def done(_=None):
            if var.get() and var.get() != j.target:
                j.target = var.get()
                j.status, j.outputs, j.error = "waiting", [], ""
                self._refresh_row(iid)
                self._refresh_groups()
                self._update_summary()
            cb.destroy()
        cb.bind("<<ComboboxSelected>>", done)
        cb.bind("<FocusOut>", lambda e: self.after(150, lambda: cb.winfo_exists() and cb.destroy()))
        cb.bind("<Escape>", lambda e: cb.destroy())
        self.after(50, lambda: cb.winfo_exists() and cb.event_generate("<Button-1>"))

    def _on_right(self, event):
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        if iid not in self.tree.selection():
            self.tree.selection_set(iid)
        j = self.jobs[iid]
        m = tk.Menu(self, tearoff=False)
        sub = tk.Menu(m, tearoff=False)
        for t in targets_for(ext_of(j.src)):
            sub.add_command(label=t.upper(), command=lambda t=t: self._set_selected_target(t))
        m.add_cascade(label="Convert to", menu=sub)
        if j.status == "done" and j.outputs:
            m.add_command(label="Show result in folder", command=lambda: reveal(j.outputs[0]))
            m.add_command(label="Open result", command=lambda: os.startfile(str(j.outputs[0])))
        if j.status == "failed":
            m.add_command(label="Show error", command=lambda: messagebox.showerror(APP_NAME, j.error))
        m.add_command(label="Show original in folder", command=lambda: reveal(j.src))
        m.add_separator()
        m.add_command(label="Remove from list", command=self.remove_selected)
        m.tk_popup(event.x_root, event.y_root)

    def _set_selected_target(self, t: str):
        for iid in self.tree.selection():
            j = self.jobs[iid]
            if j.status != "running" and t in targets_for(ext_of(j.src)):
                j.target, j.status, j.outputs, j.error = t, "waiting", [], ""
                self._refresh_row(iid)
        self._refresh_groups()
        self._update_summary()

    def remove_selected(self):
        for iid in self.tree.selection():
            if self.jobs[iid].status != "running":
                self.tree.delete(iid)
                del self.jobs[iid]
        self._refresh_groups()
        self._update_summary()

    def clear(self):
        if self.running:
            return
        self.tree.delete(*self.tree.get_children())
        self.jobs.clear()
        self._refresh_groups()
        self._update_summary()
        self.bar.config(value=0)
        self.status.config(text="")

    # ------------------------------------------------------------ options
    def _out_mode_changed(self):
        state = "normal" if self.out_mode.get() == "folder" else "disabled"
        self.out_entry.config(state=state)
        self.out_btn.config(state=state)

    def _pick_out(self):
        d = filedialog.askdirectory(title="Save converted files to", initialdir=self.out_dir.get())
        if d:
            self.out_dir.set(str(Path(d)))

    def _quality_key(self) -> str:
        return next((k for k, v in QUALITY_LABELS.items() if v == self.quality.get()), "best")

    def _toggle_theme(self):
        self.theme = "dark" if self.theme == "light" else "light"
        self._apply_theme()
        self._color_tags()
        self._draw_drop()

    def _palette(self) -> dict:
        dark = self.theme == "dark"
        return {
            "bg": ttk.Style(self).lookup("TFrame", "background") or ("#1c1c1c" if dark else "#fafafa"),
            "line": "#5a5a5a" if dark else "#b8b8b8",
            "hover": "#2b2b2b" if dark else "#eef4fb",
            "accent": "#57a7f2" if dark else "#0067c0",
            "text": "#e6e6e6" if dark else "#1b1b1b",
            "sub": "#9a9a9a" if dark else "#6b6b6b",
            "done": "#6ccb5f" if dark else "#0f7b0f",
            "failed": "#ff99a4" if dark else "#c42b1c",
        }

    def _color_tags(self):
        p = self._palette()
        self.tree.tag_configure("done", foreground=p["done"])
        self.tree.tag_configure("failed", foreground=p["failed"])
        self.tree.tag_configure("cancelled", foreground=p["sub"])

    def _set_drop_hover(self, on: bool):
        self._drop_hover = on
        self._draw_drop()

    def _draw_drop(self):
        c, p = self.drop, self._palette()
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        c.configure(bg=p["bg"])
        if w < 20:
            return
        r, x0, y0, x1, y1 = 12, 2, 2, w - 3, h - 3
        fill = p["hover"] if self._drop_hover else p["bg"]
        outline = p["accent"] if self._drop_hover else p["line"]
        pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1,
               x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
        c.create_polygon(pts, smooth=True, fill=fill, outline=outline, dash=(6, 4), width=2)
        main = "Drop files or folders here" if HAS_DND else "Click here to choose files"
        c.create_text(w / 2, h / 2 - 11 * self.px, text=main, fill=p["text"], font=("Segoe UI Semibold", 13))
        c.create_text(w / 2, h / 2 + 14 * self.px, fill=p["sub"], font=("Segoe UI", 10),
                      text="or click to browse  ·  any mix of images, audio, video, documents, "
                           "slides, spreadsheets and PDFs")

    def _show_about(self):
        if getattr(self, "about", None) and self.about.winfo_exists():
            self.about.lift()
            return
        win = self.about = tk.Toplevel(self, bg=self._palette()["bg"])
        win.title(f"About {APP_NAME}")
        win.transient(self)
        win.resizable(False, False)
        f = ttk.Frame(win, padding=20)
        f.pack()
        ttk.Label(f, text=f"{APP_NAME}  {__version__}", style="Title.TLabel").pack(anchor="w")
        about = ("Converts files on this PC. Your files are never uploaded. The internet is used only to\n"
                 "fetch pictures that a web page or Markdown file you convert links to.")
        for key, label in (("publisher", "Published by"), ("support", "Help and contact:"),
                           ("source", "Source code:")):
            if BRAND.get(key):
                about += f"\n{label} {BRAND[key]}"
        ttk.Label(f, text=about).pack(anchor="w", pady=(6, 14))
        grid = ttk.Frame(f)
        grid.pack(anchor="w")
        for i, (name, ok, use) in enumerate(Tools.summary()):
            ttk.Label(grid, text="✓" if ok else "–").grid(row=i, column=0, sticky="w")
            ttk.Label(grid, text=name).grid(row=i, column=1, sticky="w", padx=12)
            ttk.Label(grid, text=use).grid(row=i, column=2, sticky="w")
        ttk.Label(f, text="Microsoft Office is optional. Without it, Word files and slides are converted\n"
                          "from their text, tables and pictures instead of their exact layout."
                  ).pack(anchor="w", pady=(14, 14))
        row = ttk.Frame(f)
        row.pack(fill="x")
        ttk.Button(row, text="Close", style="Accent.TButton", command=win.destroy).pack(side="right")
        for label, name in (("Privacy", "PRIVACY.txt"), ("Licences", "LICENCES.txt")):
            if (DOCS / name).is_file():
                ttk.Button(row, text=label, command=lambda n=name, t=label: self._show_text(t, DOCS / n)
                           ).pack(side="left", padx=(0, 6))
        win.bind("<Escape>", lambda e: win.destroy())
        win.geometry(f"+{self.winfo_rootx() + 60}+{self.winfo_rooty() + 40}")
        win.focus_set()

    def _show_text(self, title: str, path: Path):
        p = self._palette()
        win = tk.Toplevel(self, bg=p["bg"])
        win.title(f"{title} · {APP_NAME}")
        box = tk.Text(win, wrap="word", width=92, height=32, padx=14, pady=10, relief="flat",
                      font=("Segoe UI", 10), bg=p["bg"], fg=p["text"])
        sb = ttk.Scrollbar(win, orient="vertical", command=box.yview)
        box.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        box.pack(fill="both", expand=True)
        box.insert("1.0", path.read_text(encoding="utf-8"))
        box.configure(state="disabled")
        win.bind("<Escape>", lambda e: win.destroy())
        win.focus_set()

    def _open_output(self):
        if self.last_outputs:
            reveal(self.last_outputs[-1])
        elif self.out_mode.get() == "folder":
            p = Path(self.out_dir.get())
            p.mkdir(parents=True, exist_ok=True)
            os.startfile(str(p))

    # ------------------------------------------------------------ running
    def _update_summary(self):
        js = list(self.jobs.values())
        todo = sum(j.status in ("waiting", "failed", "cancelled") for j in js)
        done = sum(j.status == "done" for j in js)
        n = len(js)
        self.summary.config(text=f"{n} file{'s' * (n != 1)} · {done} done · {todo} to convert" if js else "")

    def _go_or_cancel(self):
        if self.running:
            self.cancel_event.set()
            self.go.config(text="Cancelling…", state="disabled")
        else:
            self.start()

    def start(self):
        pending = [j for j in self.jobs.values() if j.status in ("waiting", "failed", "cancelled")]
        if not pending:
            if not self.jobs:
                self.add_files_dialog()
            else:
                self.status.config(text="Everything is converted already")
            return
        out_dir = None
        if self.out_mode.get() == "folder":
            out_dir = Path(self.out_dir.get().strip() or ".").expanduser()
            try:
                out_dir.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                messagebox.showerror(APP_NAME, f"Cannot use the output folder:\n{e}")
                return
        for j in pending:
            j.status, j.progress, j.outputs, j.error = "waiting", 0.0, [], ""
            self._refresh_row(str(j.id))
        self.running = True
        self.cancel_event = threading.Event()
        self.batch = pending
        self.bar.config(maximum=len(pending), value=0)
        self.go.config(text="Cancel", style="TButton")
        self.status.config(text=f"Converting {len(pending)} files…")
        threading.Thread(target=self._worker, args=(pending, out_dir, self._quality_key(),
                                                    self.merge.get()), daemon=True).start()

    def _worker(self, jobs, out_dir, quality, merge):
        merged, crash = None, None
        try:
            merged = run_batch(jobs, out_dir, quality, merge, self.cancel_event,
                               on_update=lambda j: self.events.put(("job", str(j.id))))
        except Exception as e:  # noqa: BLE001
            crash = str(e)
        self.events.put(("finished", (merged, crash)))

    def _poll(self):
        if self.inbox:
            files = list(self.inbox)
            del self.inbox[:len(files)]
            if self.state() == "iconic":
                self.deiconify()
            self.lift()
            self.focus_force()
            self.after_idle(self.add_paths, files)
        try:
            changed = set()
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "job":
                    changed.add(payload)
                else:
                    for iid in changed:
                        self._refresh_row(iid)
                    changed.clear()
                    self._finished(*payload)
        except queue.Empty:
            pass
        for iid in changed:
            self._refresh_row(iid)
        if self.running and changed:
            done = sum(j.progress if j.status == "running" else
                       (1 if j.status in ("done", "failed", "cancelled") else 0) for j in self.batch)
            self.bar.config(value=done)
            finished = sum(j.status in ("done", "failed", "cancelled") for j in self.batch)
            self.status.config(text=f"Converting… {finished}/{len(self.batch)}")
        self.after(100, self._poll)

    def _finished(self, merged, crash):
        self.running = False
        self.go.config(text="Convert", state="normal", style="Accent.TButton")
        jobs = self.batch
        ok = [j for j in jobs if j.status == "done"]
        failed = [j for j in jobs if j.status == "failed"]
        self.last_outputs = [p for j in ok for p in j.outputs] or self.last_outputs
        self.bar.config(value=len(jobs))
        self._update_summary()
        if crash:
            messagebox.showerror(APP_NAME, f"Something went wrong:\n{crash}")
        if any(j.status == "cancelled" for j in jobs):
            self.status.config(text=f"Cancelled · {len(ok)} converted")
        elif failed:
            self.status.config(text=f"{len(ok)} converted · {len(failed)} failed")
            self.bell()
        else:
            self.status.config(text=f"✓ All {len(ok)} converted" + (" & merged" if merged else ""))
        if merged:
            self.last_outputs = [merged]

    def _on_close(self):
        if self.running and not messagebox.askyesno(APP_NAME, "A conversion is running. Stop it and quit?"):
            return
        self.cancel_event.set()
        self.settings.update({
            "geometry": self.geometry(), "quality": self._quality_key(), "out_mode": self.out_mode.get(),
            "out_dir": self.out_dir.get(), "merge": self.merge.get(), "theme": self.theme,
        })
        save_settings(self.settings)
        self.destroy()


def main(files=None):
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # crisp text on high-DPI screens
            if not packaged.family_name():  # a package has its own identity already
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("UniversalConverter")
        except Exception:
            pass
    app = App(files if isinstance(files, list) else list(files or []))
    app.mainloop()


if __name__ == "__main__":
    main(sys.argv[1:])
