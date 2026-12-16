"""Runs inside the installed package (started by test_installed.ps1)."""
import sys
import tempfile
import traceback
from pathlib import Path

work, samples = Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else ""
log = open(work / "result.txt", "w", encoding="utf-8", buffering=1)
sys.stdout = sys.stderr = log
try:
    from uniconv import Job, Tools, packaged, run_batch
    print("package identity:", packaged.family_name() or "NONE")
    packaged.use_shared_temp()
    print("work folder:", tempfile.gettempdir())
    for name, ok, _ in Tools.summary():
        print("  ", "ok     " if ok else "missing", name)
    if samples:
        src = Path(samples)
        wanted = {"heic": "jpg", "png": "webp", "mkv": "mp4", "flac": "mp3", "docx": "pdf", "doc": "docx",
                  "pptx": "pdf", "ppt": "pptx", "xlsx": "pdf", "csv": "xls", "pdf": "docx", "md": "pdf",
                  "html": "pdf", "epub": "docx", "svg": "png"}
        jobs = [Job(src / f"sample.{a}", b, id=i) for i, (a, b) in enumerate(wanted.items())
                if (src / f"sample.{a}").exists()]
        run_batch(jobs, work / "converted")
        for j in jobs:
            print("  ", j.status, j.src.name, "->", j.target, j.error)
        print(sum(j.status == "done" for j in jobs), "of", len(jobs), "converted inside the package")
except Exception:
    traceback.print_exc()
print("FINISHED")
