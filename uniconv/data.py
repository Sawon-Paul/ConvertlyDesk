"""Spreadsheets and data via pandas (+ Microsoft Excel for formatting-perfect
Excel <-> Excel/ODS and -> PDF).

Highlights
* CSV delimiter and text encoding are detected automatically.
* Leading zeros (ZIP codes, phone numbers) and long IDs are never mangled.
* Every sheet of a workbook is converted: one file per sheet for CSV/TSV/XML,
  one section per sheet for HTML/Markdown, one key per sheet for JSON.
* XLSX output gets a bold, frozen header row and fitted column widths.
"""
from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path

from . import office
from .core import GROUPS, Ctx, Tools, chain, ext_of, read_text_any, reserve_path, route

DATA_IN = GROUPS["data"][1]
DATA_OUT = ("xlsx", "ods", "csv", "tsv", "json", "xml", "html", "md")


def has_pandas() -> bool:
    return Tools.module("pandas") and Tools.module("openpyxl")


# --------------------------------------------------------------------------
# Reading
# --------------------------------------------------------------------------
_LEADING_ZERO = re.compile(r"^[+-]?0\d")


def _smart_types(df):
    """Columns read as text become numbers only when that loses nothing."""
    import pandas as pd
    for col in df.columns:
        s = df[col]
        if s.dtype != object:
            continue
        vals = s[s.astype(str).str.strip() != ""].astype(str).str.strip()
        if vals.empty:
            continue
        if vals.str.match(_LEADING_ZERO).any():
            continue  # 00123 must stay 00123
        if vals.str.replace(r"[^0-9]", "", regex=True).str.len().max() > 15:
            continue  # long IDs / card numbers lose digits as floats
        nums = pd.to_numeric(vals, errors="coerce")
        if nums.isna().any():
            continue
        out = pd.to_numeric(s.where(s.astype(str).str.strip() != "", None), errors="coerce")
        if (out.dropna() % 1 == 0).all():
            out = out.astype("Int64")
        df[col] = out
    return df


def _read_csv(src: Path, sep: str | None):
    import pandas as pd
    text = read_text_any(src)
    if sep is None:
        sample = text[:64_000]
        try:
            sep = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
        except csv.Error:
            sep = ","
    rows = [r for r in csv.reader(io.StringIO(text), delimiter=sep) if any(c.strip() for c in r)]
    if not rows:
        raise ValueError("the file has no rows")
    # Real-world CSVs often have rows with missing or extra fields: pad them
    # instead of failing, and name any extra columns.
    width = max(len(r) for r in rows)
    header = [h if h.strip() else f"column_{i + 1}" for i, h in enumerate(rows[0])]
    header += [f"column_{i + 1}" for i in range(len(header), width)]
    seen: dict[str, int] = {}
    for i, h in enumerate(header):  # duplicate names would collide in JSON/XML
        if h in seen:
            seen[h] += 1
            header[i] = f"{h}_{seen[h]}"
        else:
            seen[h] = 1
    body = [r + [""] * (width - len(r)) for r in rows[1:]]
    df = pd.DataFrame(body, columns=header, dtype=str)
    return {"Sheet1": _smart_types(df)}


def _read_json(src: Path):
    import pandas as pd
    obj = json.loads(read_text_any(src))
    if isinstance(obj, dict) and obj and all(isinstance(v, list) for v in obj.values()) \
            and all(all(isinstance(r, dict) for r in v) for v in obj.values()):
        # {"Sheet1": [...], "Sheet2": [...]} as written by this tool
        return {str(k): pd.json_normalize(v) for k, v in obj.items()}
    if isinstance(obj, dict):
        # a single record or {"data": [...]} wrapper
        lists = [k for k, v in obj.items() if isinstance(v, list) and v and isinstance(v[0], dict)]
        if len(lists) == 1:
            obj = obj[lists[0]]
        else:
            obj = [obj]
    if isinstance(obj, list) and obj and not isinstance(obj[0], dict):
        return {"Sheet1": pd.DataFrame({"value": obj})}
    return {"Sheet1": pd.json_normalize(obj)}


def read_tables(src: Path) -> dict:
    import pandas as pd
    ext = ext_of(src)
    if ext == "csv":
        return _read_csv(src, None)
    if ext == "tsv":
        return _read_csv(src, "\t")
    if ext in ("xlsx", "xlsm", "xls", "ods"):
        engine = {"xls": "xlrd", "ods": "odf"}.get(ext, "openpyxl")
        # dtype=object keeps each cell's own type: text "00123" stays text,
        # numbers stay numbers (pandas would otherwise parse text into numbers)
        sheets = pd.read_excel(src, sheet_name=None, engine=engine, dtype=object)
        return {name: df.dropna(how="all").dropna(axis=1, how="all").infer_objects()
                for name, df in sheets.items()} or {"Sheet1": pd.DataFrame()}
    if ext == "json":
        return _read_json(src)
    if ext == "xml":
        try:
            return {"Sheet1": pd.read_xml(src, parser="lxml")}
        except ImportError:
            return {"Sheet1": pd.read_xml(src, parser="etree")}
    raise RuntimeError(f"cannot read .{ext} as a table")


# --------------------------------------------------------------------------
# Writing
# --------------------------------------------------------------------------
def _sheet_name(name: str, used: set) -> str:
    base = re.sub(r"[\[\]:*?/\\]", "_", str(name)).strip("'")[:31] or "Sheet"
    n, out = 1, base
    while out.lower() in used:
        suffix = f" ({n})"
        out = base[:31 - len(suffix)] + suffix
        n += 1
    used.add(out.lower())
    return out


def _xml_name(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_.-]", "_", str(name).strip()) or "field"
    return s if re.match(r"[A-Za-z_]", s) else "_" + s


def _write_xlsx(tables: dict, dst: Path) -> None:
    import pandas as pd
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    used: set = set()
    with pd.ExcelWriter(dst, engine="openpyxl") as xw:
        for name, df in tables.items():
            sheet = _sheet_name(name, used)
            df.to_excel(xw, sheet_name=sheet, index=False)
            ws = xw.sheets[sheet]
            ws.freeze_panes = "A2"
            for cell in ws[1]:
                cell.font = Font(bold=True)
            for i, col in enumerate(df.columns, 1):
                sample = [str(col)] + [str(v) for v in df[col].head(500).tolist()]
                ws.column_dimensions[get_column_letter(i)].width = min(60, max(8, max(map(len, sample)) + 2))
            if len(df.columns):
                ws.auto_filter.ref = ws.dimensions


def _html_tables(tables: dict, title: str) -> str:
    import html as h
    parts = []
    for name, df in tables.items():
        if len(tables) > 1:
            parts.append(f"<h2>{h.escape(str(name))}</h2>")
        parts.append(df.to_html(index=False, na_rep="", border=0, escape=True))
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'>"
            f"<title>{h.escape(title)}</title><style>"
            "body{font-family:Segoe UI,Arial,sans-serif;margin:2em}"
            "table{border-collapse:collapse;margin-bottom:2em}"
            "th,td{border:1px solid #ccc;padding:4px 10px;text-align:left}"
            "th{background:#f2f2f2}tr:nth-child(even) td{background:#fafafa}"
            "</style></head><body>\n" + "\n".join(parts) + "\n</body></html>\n")


def write_tables(tables: dict, fmt: str, dst: Path, title: str) -> list[Path]:
    import pandas as pd
    if fmt == "xlsx":
        _write_xlsx(tables, dst)
        return [dst]
    if fmt == "ods":
        used: set = set()
        with pd.ExcelWriter(dst, engine="odf") as xw:
            for name, df in tables.items():
                df.to_excel(xw, sheet_name=_sheet_name(name, used), index=False)
        return [dst]
    if fmt == "json":
        def records(df):
            return json.loads(df.to_json(orient="records", date_format="iso", force_ascii=False))
        obj = records(next(iter(tables.values()))) if len(tables) == 1 else \
            {str(k): records(v) for k, v in tables.items()}
        dst.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return [dst]
    if fmt == "html":
        dst.write_text(_html_tables(tables, dst.stem), encoding="utf-8")
        return [dst]
    if fmt == "md":
        parts = []
        for name, df in tables.items():
            if len(tables) > 1:
                parts.append(f"## {name}\n")
            parts.append(df.fillna("").to_markdown(index=False) + "\n")
        dst.write_text("\n".join(parts), encoding="utf-8")
        return [dst]

    # one file per sheet
    outs = []
    items = list(tables.items())
    for i, (name, df) in enumerate(items):
        if len(items) == 1:
            path = dst
        else:
            safe = re.sub(r'[<>:"/\\|?*]', "_", str(name)).strip() or f"Sheet{i + 1}"
            path = reserve_path(dst.parent, f"{dst.stem} - {safe}", fmt)
        if fmt == "csv":
            df.to_csv(path, index=False, encoding="utf-8-sig")  # BOM: Excel shows accents right
        elif fmt == "tsv":
            df.to_csv(path, index=False, sep="\t", encoding="utf-8")
        elif fmt == "xml":
            clean = df.copy()
            clean.columns = [_xml_name(c) for c in clean.columns]
            clean.to_xml(path, index=False, root_name="data", row_name="row",
                         parser="lxml" if Tools.module("lxml.etree") else "etree")
        else:
            raise ValueError(fmt)
        outs.append(path)
    return outs


# --------------------------------------------------------------------------
@route("Microsoft Excel", {"xlsx", "xlsm", "xls", "ods"}, ("xlsx", "xls", "ods", "pdf"),
       lambda: office.available("Excel"), priority=10, same_format=False)
def via_excel(src: Path, fmt: str, dst: Path, ctx: Ctx) -> list[Path]:
    office.excel(src, dst, fmt, ctx.quality, ctx.cancel)
    return [dst]


# CSV/TSV/JSON/XML -> ODS, XLS, PDF: pandas writes a clean XLSX first (right
# encoding, leading zeros kept, typed columns), then Excel makes the target.
# Much faster than pandas' own ODS writer on big tables, and the only way to XLS.
# (Excel opening a CSV directly would use the ANSI code page and drop zeros.)
chain(DATA_IN - {"xlsx", "xlsm", "xls", "ods"}, "xlsx", ("ods", "xls", "pdf"), priority=15)


@route("pandas", DATA_IN, DATA_OUT, has_pandas, priority=20, same_format=False)
def via_pandas(src: Path, fmt: str, dst: Path, ctx: Ctx) -> list[Path]:
    tables = read_tables(src)
    ctx.progress(0.5)
    ctx.check()
    return write_tables(tables, fmt, dst, src.stem)


@route("pandas + PDF renderer", DATA_IN, ("pdf",), lambda: has_pandas() and Tools.module("fitz"),
       priority=40)
def data_to_pdf(src: Path, fmt: str, dst: Path, ctx: Ctx) -> list[Path]:
    from .pdfs import html_to_pdf
    tables = read_tables(src)
    html_to_pdf(_html_tables(tables, src.stem), dst, ctx)
    return [dst]
