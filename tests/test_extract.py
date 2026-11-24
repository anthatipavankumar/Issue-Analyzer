"""Upload validation and per-format extraction (deterministic, no model)."""
import pytest

from app.config import LIMITS
from app.errors import AppError
from app.extract import extract

import builders as B


def code(fn, *a):
    with pytest.raises(AppError) as e:
        fn(*a)
    return e.value.code


def test_txt_preserves_messages_order_and_values():
    text = B.long_conversation()
    items = extract("txt", text.encode(), LIMITS)
    assert len(items) == len(text.splitlines())  # one segment per message, none lost
    assert "ORD-784521" in items[0].text and "₹10,999" in "".join(i.text for i in items)
    assert items[-1].text.endswith("awaiting manager approval.")


def test_oversized_message_is_split_not_truncated():
    big = "Customer: " + "This is a sentence about the order. " * 400
    items = extract("txt", big.encode(), LIMITS)
    assert len(items) > 1
    joined = " ".join(i.text for i in items)
    assert joined.count("This is a sentence about the order.") == 400


def test_csv_keeps_headers_and_all_rows():
    items = extract("csv", B.csv_bytes(), LIMITS)
    assert [i.label for i in items] == ["Row 2", "Row 4"]
    assert items[1].text == "Ticket=T-2; Customer=Ravi; Note=Refund requested, pending"


def test_xlsx_all_sheets_formula_unavailable_blank_skipped():
    items = extract("xlsx", B.xlsx_bytes(), LIMITS)
    labels = [i.label for i in items]
    assert labels == ["Sheet 'Tickets' row 2", "Sheet 'Tickets' row 3", "Sheet 'Followups' row 2"]
    assert "[formula value unavailable]" in items[2].text and "3" not in items[2].text.split("Total=")[1][:1]
    assert "₹499" in items[1].text


def test_image_becomes_visual_item_and_pixel_cap():
    items = extract("png", B.png_bytes(["Hello"]), LIMITS)
    assert items[0].kind == "visual" and items[0].mime == "image/png"
    assert extract("jpg", B.jpeg_bytes(["Hello"]), LIMITS)[0].mime == "image/jpeg"
    from dataclasses import replace
    assert code(extract, "png", B.png_bytes(["x"]), replace(LIMITS, max_image_pixels=100)) == "over_budget"


def test_pdf_text_page_local_and_scanned_page_visual():
    items = extract("pdf", B.mixed_pdf(), LIMITS)
    assert items[0].kind == "text" and "ORD-784521" in items[0].text and items[0].label == "Page 1"
    assert items[1].kind == "visual" and items[1].label == "Page 2" and items[1].mime == "application/pdf"
    scanned = extract("pdf", B.image_pdf(["Customer: hello"]), LIMITS)
    assert [i.kind for i in scanned] == ["visual"]


def test_pdf_page_cap_fails_clearly():
    from dataclasses import replace
    assert code(extract, "pdf", B.text_pdf([["A page with enough text to be read locally by pypdf."]] * 3),
                replace(LIMITS, max_pdf_pages=2)) == "over_budget"


def test_gate_rejections():
    assert code(extract, "xls", b"\xd0\xcf\x11\xe0abc", LIMITS) == "unsupported_type"
    assert code(extract, "docx", b"abc", LIMITS) == "unsupported_type"
    assert code(extract, "pdf", B.png_bytes(["x"]), LIMITS) == "type_mismatch"
    assert code(extract, "txt", B.png_bytes(["x"]), LIMITS) == "type_mismatch"
    assert code(extract, "xlsx", B.text_pdf([["x"]]), LIMITS) == "type_mismatch"
    assert code(extract, "txt", b"", LIMITS) == "empty"
    assert code(extract, "txt", b"   \n\n  ", LIMITS) == "empty"
    assert code(extract, "pdf", b"%PDF-1.4 garbage", LIMITS) == "corrupt"
    assert code(extract, "pdf", B.encrypted_pdf(), LIMITS) == "encrypted"
    assert code(extract, "png", b"\x89PNG\r\n\x1a\nnotreally", LIMITS) == "corrupt"
    assert code(extract, "xlsx", b"PK\x03\x04nonsense", LIMITS) == "corrupt"
    assert code(extract, "txt", b"abc\x00def", LIMITS) == "unreadable"


def test_xlsx_decompression_limit():
    from dataclasses import replace
    assert code(extract, "xlsx", B.xlsx_bytes(), replace(LIMITS, max_zip_uncompressed_bytes=100)) == "over_budget"
