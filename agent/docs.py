"""Reading files Ali sends in chat: PDF, spreadsheet, plain text. Images go to vision."""
from __future__ import annotations

import csv
import io
import os


def _pdf_text(data: bytes, max_pages: int = 30) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    chunks = []
    for index, page in enumerate(reader.pages[:max_pages]):
        try:
            chunks.append(f"[صفحة {index + 1}]\n" + (page.extract_text() or "").strip())
        except Exception:
            continue
    return "\n\n".join(c for c in chunks if c.strip())


def _xlsx_text(data: bytes, max_rows: int = 400) -> str:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    out = []
    for ws in wb.worksheets[:5]:
        rows = []
        for row in ws.iter_rows(values_only=True):
            cells = ["" if v is None else str(v) for v in row]
            if any(c.strip() for c in cells):
                rows.append(" | ".join(cells))
            if len(rows) >= max_rows:
                rows.append("…(باقي الصفوف اتقطعت)")
                break
        out.append(f"[ورقة: {ws.title}]\n" + "\n".join(rows))
    return "\n\n".join(out)


def _csv_text(data: bytes, max_rows: int = 400) -> str:
    text = data.decode("utf-8", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))
    return "\n".join(" | ".join(r) for r in rows[:max_rows])


def extract(name: str, data: bytes) -> dict:
    """Return {"kind", "text", "chars", "error"} for one uploaded file."""
    ext = os.path.splitext(name or "")[1].lower()
    kind, text, error = "text", "", ""
    try:
        if ext == ".pdf":
            kind, text = "pdf", _pdf_text(data)
        elif ext in (".xlsx", ".xlsm"):
            kind, text = "sheet", _xlsx_text(data)
        elif ext == ".csv":
            kind, text = "sheet", _csv_text(data)
        elif ext in (".png", ".jpg", ".jpeg", ".webp", ".heic"):
            kind = "image"
        elif ext in (".docx",):
            import zipfile
            import re
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                xml = zf.read("word/document.xml").decode("utf-8", errors="replace")
            text = re.sub(r"<[^>]+>", " ", xml)
            kind = "doc"
        else:
            text, kind = data.decode("utf-8", errors="replace"), "text"
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    text = (text or "").strip()
    return {"kind": kind, "text": text, "chars": len(text), "error": error}
