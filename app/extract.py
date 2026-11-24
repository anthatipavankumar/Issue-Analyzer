"""Per-format extraction. Output is an ordered list of Items: local text, or a visual job
(scanned page / image) that the pipeline sends to the model for transcription.

Nothing is silently dropped: every page, sheet and row either becomes an Item or the call fails."""
from __future__ import annotations

import csv
import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass
from datetime import date, datetime

from .config import Limits
from .errors import AppError

ALLOWED_EXT = {"txt", "csv", "xlsx", "pdf", "png", "jpg", "jpeg"}
SOURCE_TYPE = {"txt": "txt", "csv": "csv", "xlsx": "xlsx", "pdf": "pdf", "png": "image", "jpg": "image", "jpeg": "image"}

PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8\xff"
OLE = b"\xd0\xcf\x11\xe0"


@dataclass
class Item:
    kind: str  # "text" | "visual"
    label: str
    text: str = ""
    mime: str = ""
    data: bytes = b""


@dataclass
class Segment:
    pos: int
    label: str
    text: str


# ---------------------------------------------------------------- gate

def detect_kind(ext: str, data: bytes) -> str:
    """Validate extension against real content. Returns the extension key."""
    ext = ext.lower().lstrip(".")
    if ext == "xls":
        raise AppError("unsupported_type", "Legacy .xls files are not supported in this release. "
                       "Save the workbook as .xlsx and upload it again.", 415)
    if ext not in ALLOWED_EXT:
        raise AppError("unsupported_type", "This file type is not supported. Use TXT, PDF, PNG, JPG, CSV or XLSX.", 415)
    if not data:
        raise AppError("empty", "The file is empty.", 422)
    head = data[:1024]
    is_pdf = b"%PDF-" in head
    is_png = data.startswith(PNG)
    is_jpg = data.startswith(JPEG)
    is_zip = data.startswith(b"PK\x03\x04")
    is_ole = data.startswith(OLE)
    ok = {
        "pdf": is_pdf,
        "png": is_png,
        "jpg": is_jpg,
        "jpeg": is_jpg,
        "xlsx": is_zip,
        "txt": not (is_pdf or is_png or is_jpg or is_zip or is_ole),
        "csv": not (is_pdf or is_png or is_jpg or is_zip or is_ole),
    }[ext]
    if not ok:
        if is_ole and ext == "xlsx":
            raise AppError("unsupported_type", "This looks like a legacy .xls workbook, which is not supported. "
                           "Save it as .xlsx and upload it again.", 415)
        raise AppError("type_mismatch", "The file content does not match its extension.", 415)
    return ext


# ---------------------------------------------------------------- text helpers

def normalize_text(s: str) -> str:
    s = unicodedata.normalize("NFC", s).replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in s.split("\n")).strip("\n")


def decode_text(data: bytes) -> str:
    if b"\x00" in data[:8192]:
        raise AppError("unreadable", "The file looks binary and could not be read as text.", 422)
    try:
        s = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            s = data.decode("cp1252")
        except UnicodeDecodeError:
            raise AppError("unreadable", "The text could not be decoded.", 422)
    return s


MSG_START = re.compile(
    r"""^\s*(?:
        \[[^\]\n]{3,60}\]
      | \d{4}-\d{2}-\d{2}[T\s]\d
      | \d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}[\s,]
      | (?:customer|agent|junior\ agent|senior\ agent|support|system|user|assistant|bot|client)\b[^:\n]{0,40}:
      | [A-Z][\w.'-]*(?:\ [\w.'-]+){0,3}:\s
    )""",
    re.I | re.X,
)

_SENT = re.compile(r"(?<=[.!?])\s+")


def _split_oversized(text: str, limit: int) -> list[str]:
    if len(text) <= limit:
        return [text]
    parts: list[str] = []
    cur = ""
    for sent in _SENT.split(text):
        while len(sent) > limit:  # no sentence boundary: hard split, still no loss
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(sent[:limit])
            sent = sent[limit:]
        if len(cur) + len(sent) + 1 > limit and cur:
            parts.append(cur)
            cur = sent
        else:
            cur = f"{cur} {sent}".strip() if cur else sent
    if cur:
        parts.append(cur)
    return parts


def split_messages(text: str) -> list[str]:
    """Split on message starts; fall back to paragraphs. Source order is always preserved."""
    lines = text.split("\n")
    starts = [i for i, ln in enumerate(lines) if MSG_START.match(ln)]
    blocks: list[str] = []
    if len(starts) >= 2:
        if starts[0] > 0 and "\n".join(lines[: starts[0]]).strip():
            blocks.append("\n".join(lines[: starts[0]]).strip())
        for a, b in zip(starts, starts[1:] + [len(lines)]):
            blocks.append("\n".join(lines[a:b]).strip())
    else:
        blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    return [b for b in blocks if b]


def text_items(text: str, label: str, limits: Limits) -> list[Item]:
    items: list[Item] = []
    for block in split_messages(normalize_text(text)):
        parts = _split_oversized(block, limits.segment_max_chars)
        for k, part in enumerate(parts, 1):
            lab = label if len(parts) == 1 else f"{label} (part {k} of {len(parts)})"
            items.append(Item("text", lab, part))
    return items


# ---------------------------------------------------------------- formats

def from_text(text: str, limits: Limits) -> list[Item]:
    items = text_items(text, "Message", limits)
    if not items:
        raise AppError("empty", "There is no text to analyze.", 422)
    return items


def from_txt(data: bytes, limits: Limits) -> list[Item]:
    items = text_items(decode_text(data), "Message", limits)
    if not items:
        raise AppError("empty", "The file contains no text.", 422)
    return items


def _fmt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return str(v).strip()


def _row_text(header: list[str], row: list[str]) -> str:
    pairs = []
    for i, v in enumerate(row):
        if v == "":
            continue
        h = header[i] if i < len(header) and header[i] else f"col{i + 1}"
        pairs.append(f"{h}={v}")
    return "; ".join(pairs)


def from_csv(data: bytes, limits: Limits) -> list[Item]:
    text = normalize_text(decode_text(data))
    if not text.strip():
        raise AppError("empty", "The file contains no data.", 422)
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    csv.field_size_limit(limits.max_upload_bytes)
    items: list[Item] = []
    header: list[str] | None = None
    nonempty = 0
    try:
        for n, row in enumerate(csv.reader(io.StringIO(text), dialect), 1):
            cells = [c.strip() for c in row]
            if not any(cells):
                continue
            nonempty += 1
            if nonempty > limits.max_csv_rows:
                raise AppError("over_budget", f"The CSV has more than {limits.max_csv_rows} rows, "
                               "which is above this release's limit.", 413)
            if header is None:
                header = cells
                continue
            items.append(Item("text", f"Row {n}", _row_text(header, cells)))
    except csv.Error:
        raise AppError("corrupt", "The CSV could not be parsed.", 422)
    if header is not None and not items:
        items.append(Item("text", "Header row", " | ".join(c for c in header if c)))
    if not items:
        raise AppError("empty", "The file contains no data.", 422)
    return items


def from_xlsx(data: bytes, limits: Limits) -> list[Item]:
    from openpyxl import load_workbook

    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise AppError("corrupt", "The workbook is corrupt or not a valid .xlsx file.", 422)
    with zf:
        names = set(zf.namelist())
        if "xl/workbook.xml" not in names:
            raise AppError("type_mismatch", "The file is not an Excel .xlsx workbook.", 415)
        if sum(i.file_size for i in zf.infolist()) > limits.max_zip_uncompressed_bytes:
            raise AppError("over_budget", "The workbook expands to more data than this release allows.", 413)
    try:
        wv = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        wf = load_workbook(io.BytesIO(data), read_only=True, data_only=False)
    except Exception:
        raise AppError("corrupt", "The workbook could not be opened.", 422)
    items: list[Item] = []
    cells = rows = 0
    try:
        if len(wv.worksheets) > limits.max_xlsx_sheets:
            raise AppError("over_budget", f"The workbook has more than {limits.max_xlsx_sheets} sheets.", 413)
        for sv, sf in zip(wv.worksheets, wf.worksheets):
            header: list[str] | None = None
            sheet_rows = 0
            for r, (rv, rf) in enumerate(zip(sv.iter_rows(values_only=True), sf.iter_rows(values_only=True)), 1):
                vals = []
                for v, f in zip(rv, rf):
                    cells += 1
                    if cells > limits.max_xlsx_cells:
                        raise AppError("over_budget", "The workbook has more cells than this release allows.", 413)
                    if v is None and isinstance(f, str) and f.startswith("="):
                        vals.append("[formula value unavailable]")
                    else:
                        vals.append(_fmt(v))
                if not any(vals):
                    continue
                rows += 1
                if rows > limits.max_xlsx_rows:
                    raise AppError("over_budget", f"The workbook has more than {limits.max_xlsx_rows} rows.", 413)
                sheet_rows += 1
                if header is None:
                    header = vals
                    continue
                items.append(Item("text", f"Sheet '{sv.title}' row {r}", _row_text(header, vals)))
            if header is not None and sheet_rows == 1:
                items.append(Item("text", f"Sheet '{sv.title}' header row", " | ".join(c for c in header if c)))
    finally:
        wv.close()
        wf.close()
    if not items:
        raise AppError("empty", "The workbook has no data in any sheet.", 422)
    return items


def from_image(data: bytes, ext: str, limits: Limits) -> list[Item]:
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as im:
            w, h = im.size
            fmt = im.format
            if w * h > limits.max_image_pixels:
                raise AppError("over_budget", f"The image is larger than {limits.max_image_pixels // 1_000_000} "
                               "megapixels, which is above this release's limit.", 413)
            im.verify()
    except AppError:
        raise
    except Exception:
        raise AppError("corrupt", "The image is corrupt or could not be opened.", 422)
    if fmt not in ("PNG", "JPEG"):
        raise AppError("type_mismatch", "The image is not a PNG or JPEG.", 415)
    return [Item("visual", "Image", mime="image/png" if fmt == "PNG" else "image/jpeg", data=data)]


def from_pdf(data: bytes, limits: Limits) -> list[Item]:
    from pypdf import PdfReader, PdfWriter
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise AppError("encrypted", "The PDF is password-protected. Remove the protection and try again.", 422)
        n = len(reader.pages)
    except AppError:
        raise
    except (PyPdfError, Exception):
        raise AppError("corrupt", "The PDF is corrupt or could not be opened.", 422)
    if n == 0:
        raise AppError("empty", "The PDF has no pages.", 422)
    if n > limits.max_pdf_pages:
        raise AppError("over_budget", f"The PDF has {n} pages; this release handles at most "
                       f"{limits.max_pdf_pages}.", 413)
    items: list[Item] = []
    for i, page in enumerate(reader.pages, 1):
        try:
            text = normalize_text(page.extract_text() or "")
        except Exception:
            text = ""
        chars = len("".join(text.split()))
        try:
            has_images = bool(page.images)
        except Exception:
            has_images = False
        visual = chars < limits.min_page_text_chars or (has_images and chars < limits.image_page_text_chars)
        if visual:
            try:
                w = PdfWriter()
                w.add_page(page)
                buf = io.BytesIO()
                w.write(buf)
            except Exception:
                raise AppError("corrupt", f"Page {i} of the PDF could not be read.", 422)
            items.append(Item("visual", f"Page {i}", text=text, mime="application/pdf", data=buf.getvalue()))
        else:
            items.extend(text_items(text, f"Page {i}", limits))
    return items


def extract(ext: str, data: bytes, limits: Limits) -> list[Item]:
    ext = detect_kind(ext, data)
    if ext == "txt":
        return from_txt(data, limits)
    if ext == "csv":
        return from_csv(data, limits)
    if ext == "xlsx":
        return from_xlsx(data, limits)
    if ext in ("png", "jpg", "jpeg"):
        return from_image(data, ext, limits)
    return from_pdf(data, limits)
