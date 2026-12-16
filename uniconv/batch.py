"""Batch runner shared by the GUI and the command line: converts many files in
parallel, reports progress per file, supports cancel and "merge into one PDF"."""
from __future__ import annotations

import os
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from . import office
from .core import Cancelled, Ctx, convert_file, ext_of, reserve_path, release_paths


@dataclass
class Job:
    src: Path
    target: str
    id: int = 0
    status: str = "waiting"        # waiting | running | done | failed | cancelled
    progress: float = 0.0
    outputs: list[Path] = field(default_factory=list)
    error: str = ""
    seconds: float = 0.0


Callback = Callable[[Job], None]


def run_batch(jobs: list[Job], out_dir: Optional[Path], quality: str = "best",
              merge_pdf: bool = False, cancel: Optional[threading.Event] = None,
              on_update: Optional[Callback] = None, workers: Optional[int] = None) -> Optional[Path]:
    """Convert all jobs. out_dir=None writes next to each source file.
    Returns the merged PDF path when merge_pdf is used, else None."""
    cancel = cancel or threading.Event()
    notify = on_update or (lambda j: None)
    workers = workers or max(2, min(4, (os.cpu_count() or 4) // 2))
    merge_jobs = [j for j in jobs if merge_pdf and j.target == "pdf"]
    merge_tmp = tempfile.mkdtemp(prefix="uniconv_merge_") if len(merge_jobs) > 1 else None
    if not merge_tmp:
        merge_jobs = []

    def work(job: Job):
        if cancel.is_set():
            job.status = "cancelled"
            notify(job)
            return
        job.status, job.progress, t0 = "running", 0.0, time.time()
        notify(job)

        last = [0.0]

        def on_progress(f: float):
            job.progress = f
            if f - last[0] >= 0.02 or f >= 1:
                last[0] = f
                notify(job)

        ctx = Ctx(quality, cancel, on_progress)
        try:
            if job in merge_jobs:
                if ext_of(job.src) == "pdf":
                    job.outputs = [job.src]  # used as-is in the merge
                else:
                    job.outputs = convert_file(job.src, "pdf", Path(merge_tmp) / str(job.id), ctx)
            else:
                dest = out_dir if out_dir else job.src.parent
                job.outputs = convert_file(job.src, job.target, dest, ctx)
            job.status, job.progress = "done", 1.0
        except Cancelled:
            job.status = "cancelled"
        except Exception as e:  # noqa: BLE001
            job.status, job.error = "failed", " ".join(str(e).split()) or e.__class__.__name__
        job.seconds = time.time() - t0
        notify(job)

    merged: Optional[Path] = None
    try:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="convert") as pool:
            list(pool.map(work, jobs))
        good = [j for j in merge_jobs if j.status == "done"]
        if good and not cancel.is_set():
            from .pdfs import merge_pdfs
            dest = out_dir if out_dir else good[0].src.parent
            dest.mkdir(parents=True, exist_ok=True)
            merged = reserve_path(dest, "Merged", "pdf")
            try:
                merge_pdfs([j.outputs[0] for j in good], merged, Ctx(quality, cancel),
                           titles=[j.src.name for j in good])
            finally:
                release_paths([merged])
            for j in good:
                j.outputs = [merged]
                notify(j)
    finally:
        office.shutdown()
        if merge_tmp:
            import shutil
            shutil.rmtree(merge_tmp, ignore_errors=True)
    return merged
