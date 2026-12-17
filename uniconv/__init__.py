"""Universal Converter: convert images, audio, video, documents, presentations,
spreadsheets/data and PDFs between formats."""
from . import images, media, pdfs, documents, data  # noqa: F401  (registers the routes)
from .batch import Job, run_batch  # noqa: F401
from .core import (Ctx, Tools, convert_file, default_target, group_label,  # noqa: F401
                   group_of, targets_for, ext_of, all_input_exts)

__version__ = "1.1.1"


def _brand() -> dict:
    """The Store build writes the name reserved in Partner Center (and contact
    details) to brand.json; without it this is the plain desktop version."""
    import json
    from pathlib import Path
    try:
        return json.loads((Path(__file__).parent / "brand.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


BRAND = _brand()
APP_NAME = BRAND.get("name") or "Universal Converter"
__version__ = BRAND.get("version") or __version__
