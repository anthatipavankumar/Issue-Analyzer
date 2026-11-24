"""HTTP API: upload gate, error contract, history persistence and idempotency, concurrency."""
import asyncio
from dataclasses import replace

import httpx

import builders as B
from app.config import LIMITS, Settings
from app.main import create_app
from conftest import TEST_SETTINGS, events, make_client, post_file, post_text, small_limits
from fakes import FakeProvider

SHORT = "Customer: my AeroSound H7 headphones are not charging, order ORD-784521."


def final(resp):
    return events(resp)[-1]


def test_success_streams_stages_then_saved_result_and_history(tmp_data):
    p = FakeProvider()
    c = make_client(tmp_data, p)
    r = post_text(c, B.long_conversation())
    ev = events(r)
    assert ev[0]["type"] == "start" and any(e["type"] == "stage" for e in ev)
    last = ev[-1]
    assert last["type"] == "result" and last["saved"] is True
    a = last["analysis"]
    hist = c.get("/api/history").json()["items"]
    assert [h["id"] for h in hist] == [a["id"]] and hist[0]["source_type"] == "text"
    assert "narrative" not in hist[0] and hist[0]["preview"]
    assert c.get(f"/api/history/{a['id']}").json()["narrative"] == a["narrative"]
    assert c.get("/api/history?q=" + "zzzz-no-match").json()["items"] == []
    assert len(c.get("/api/history?q=Fake").json()["items"]) == 1


def test_history_survives_restart(tmp_data):
    c1 = make_client(tmp_data, FakeProvider())
    aid = final(post_text(c1, SHORT))["analysis"]["id"]
    c2 = make_client(tmp_data, FakeProvider())  # a brand-new app instance on the same project-local data dir
    assert [h["id"] for h in c2.get("/api/history").json()["items"]] == [aid]
    assert (tmp_data / "history.sqlite3").exists()


def test_retry_with_same_submission_id_never_duplicates_or_recalls_model(tmp_data):
    p = FakeProvider()
    c = make_client(tmp_data, p)
    a1 = final(post_text(c, SHORT, sid="aaaaaaaa-1111"))["analysis"]
    calls = len(p.calls)
    a2 = final(post_text(c, SHORT, sid="aaaaaaaa-1111"))["analysis"]
    assert a1["id"] == a2["id"] and len(p.calls) == calls
    assert len(c.get("/api/history").json()["items"]) == 1


def test_failure_saves_nothing_and_uses_error_contract(tmp_data):
    c = make_client(tmp_data, FakeProvider(malformed=2))
    last = final(post_text(c, SHORT))
    assert last["type"] == "error" and last["error"]["code"] == "bad_model_output"
    assert set(last["error"]) == {"code", "message", "retryable"}
    assert c.get("/api/history").json()["items"] == []


def test_not_configured_blocks_analysis_but_not_history(tmp_data):
    c = make_client(tmp_data, FakeProvider(), settings=Settings("PASTE_KEY_HERE", "gemini-x"))
    r = post_text(c, SHORT)
    assert r.status_code == 503 and r.json()["error"]["code"] == "not_configured"
    assert "PASTE" not in r.text
    assert c.get("/api/history").status_code == 200
    h = c.get("/api/health").json()
    assert h["configured"] is False and "api_key" not in str(h).lower().replace("gemini_api_key", "")


def test_health_never_returns_the_key(tmp_data):
    c = make_client(tmp_data, FakeProvider(), settings=Settings("super-secret-key-123", "m"))
    assert "super-secret-key-123" not in c.get("/api/health").text


def test_upload_size_enforced_while_reading(tmp_data):
    c = make_client(tmp_data, FakeProvider(), limits=replace(small_limits(), max_upload_bytes=2048))
    r = post_file(c, b"a" * 4096, "txt")
    assert r.status_code == 413 and r.json()["error"]["code"] == "too_large"
    # chunked body without a content-length header is also cut off
    def gen():
        for _ in range(10):
            yield b"b" * 1024
    r2 = c.post("/api/analyze?submission_id=bbbbbbbb-2222&kind=file&ext=txt", content=gen())
    assert r2.status_code == 413
    assert c.get("/api/history").json()["items"] == []


def test_file_validation_errors_map_to_http_codes(tmp_data):
    c = make_client(tmp_data, FakeProvider())
    cases = [(b"\xd0\xcf\x11\xe0xx", "xls", 415, "unsupported_type"),
             (B.png_bytes(["x"]), "pdf", 415, "type_mismatch"),
             (B.encrypted_pdf(), "pdf", 422, "encrypted"),
             (b"%PDF-1.4 junk", "pdf", 422, "corrupt"),
             (b"", "txt", 422, "empty")]
    for i, (data, ext, status, code) in enumerate(cases):
        r = post_file(c, data, ext, sid=f"cccccccc-{i:04d}")
        assert (r.status_code, r.json()["error"]["code"]) == (status, code), code


def test_csv_xlsx_and_txt_files_end_to_end(tmp_data):
    c = make_client(tmp_data, FakeProvider(no_products=True))  # generic subjects: names must come from the source
    for i, (data, ext, st) in enumerate([(SHORT.encode(), "txt", "txt"), (B.csv_bytes(), "csv", "csv"),
                                         (B.xlsx_bytes(), "xlsx", "xlsx")]):
        last = final(post_file(c, data, ext, sid=f"dddddddd-{i:04d}"))
        # the fake only understands headphone/monitor keywords; csv/xlsx mention a monitor
        assert last["type"] == "result", (ext, last)
        assert last["analysis"]["source_type"] == st


def test_image_and_scanned_pdf_use_transcription(tmp_data):
    tx = {"Image": "Customer: my AeroSound H7 headphones are not charging, order ORD-784521.",
          "Page 1": "Customer: my AeroSound H7 headphones are not charging, order ORD-784521."}
    p = FakeProvider(transcripts=tx)
    c = make_client(tmp_data, p)
    assert final(post_file(c, B.png_bytes(["x"]), "png", sid="eeeeeeee-0001"))["analysis"]["source_type"] == "image"
    assert final(post_file(c, B.image_pdf(["x"]), "pdf", sid="eeeeeeee-0002"))["analysis"]["source_type"] == "pdf"
    assert p.calls.count("transcribe") == 2


def test_bad_requests_and_cross_origin(tmp_data):
    c = make_client(tmp_data, FakeProvider())
    assert c.post("/api/analyze?submission_id=x&kind=text", content=b"hi").status_code == 400
    r = c.post("/api/analyze?submission_id=ffffffff-0001&kind=text", content=SHORT.encode(),
               headers={"origin": "http://evil.example"})
    assert r.status_code == 403
    assert c.get("/", headers={"host": "evil.example"}).status_code == 400  # host check
    assert "frame-ancestors 'none'" in c.get("/").headers["content-security-policy"]


def test_history_search_escapes_wildcards(tmp_data):
    c = make_client(tmp_data, FakeProvider())
    final(post_text(c, SHORT))
    assert c.get("/api/history?q=%25").json()["items"] == []   # '%' is literal, not a wildcard
    assert c.get("/api/history?q=_").json()["items"] == []


def test_second_concurrent_analysis_gets_busy_and_first_succeeds(tmp_data):
    p = FakeProvider(delay=0.6)
    lim = small_limits(busy_wait_s=0.2)
    app = create_app(data_dir=tmp_data, provider_factory=lambda s: p, settings_loader=lambda: TEST_SETTINGS, limits=lim)

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as cl:
            async def one(sid):
                r = await cl.post(f"/api/analyze?submission_id={sid}&kind=text", content=SHORT.encode())
                return [__import__("json").loads(x) for x in r.text.splitlines()][-1]
            a = asyncio.create_task(one("gggggggg-0001"))
            await asyncio.sleep(0.15)
            b = await one("gggggggg-0002")
            return await a, b
    first, second = asyncio.run(go())
    assert first["type"] == "result"
    assert second["type"] == "error" and second["error"]["code"] == "busy"


# ---------------------------------------------------------------- At a glance persistence

def test_glance_is_returned_saved_and_readable_from_history(tmp_data):
    c = make_client(tmp_data, FakeProvider())
    a = final(post_text(c, B.long_conversation()))["analysis"]
    assert a["glance"]["customer"] == "Arjun Rao (CUST-20918)"
    assert a["glance"]["products"] == ["AeroSound H7 headphones", "ClearView monitor"]
    saved = c.get(f"/api/history/{a['id']}").json()
    assert saved["glance"] == a["glance"] and saved["narrative"] == a["narrative"]  # narrative kept beneath
    c2 = make_client(tmp_data, FakeProvider())  # restart
    assert c2.get(f"/api/history/{a['id']}").json()["glance"] == a["glance"]


def test_older_history_records_stay_readable_without_invented_fields(tmp_data):
    import sqlite3
    tmp_data.mkdir(parents=True)
    con = sqlite3.connect(tmp_data / "history.sqlite3")
    con.executescript("""CREATE TABLE analyses(id INTEGER PRIMARY KEY, submission_id TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL, narrative TEXT NOT NULL, source_type TEXT NOT NULL, created_at TEXT NOT NULL);
        INSERT INTO analyses(submission_id,title,narrative,source_type,created_at)
        VALUES('old-0000-0001','Old record','An older narrative about a monitor.','text','2026-11-01T10:00:00+00:00');""")
    con.commit(); con.close()
    c = make_client(tmp_data, FakeProvider())  # opening the app migrates the schema in place
    old = c.get("/api/history/1").json()
    assert old["glance"] is None and old["narrative"] == "An older narrative about a monitor."
    assert [h["title"] for h in c.get("/api/history").json()["items"]] == ["Old record"]
    new = final(post_text(c, SHORT, sid="newrec00-0001"))["analysis"]
    assert new["glance"] is not None and c.get("/api/history/1").json()["glance"] is None
    assert c.get("/api/history/1").json()["title"] == "Old record"


def test_glance_missing_details_through_api(tmp_data):
    c = make_client(tmp_data, FakeProvider(customer=False, no_products=True))
    g = final(post_text(c, "Customer: my headphones are not charging, please help.", sid="miss0000-0001"))["analysis"]["glance"]
    assert g["customer"] == "" and g["products"] == [] and g["issue"]


def test_thanks_only_sample_end_to_end(tmp_data):
    text = (__import__("pathlib").Path(__file__).parent / "fixtures" / "thanks_no_issue.txt").read_text(encoding="utf-8")
    c = make_client(tmp_data, FakeProvider())
    last = final(post_text(c, text, sid="thanks00-0001"))
    assert last["type"] == "result", last
    a = last["analysis"]
    assert a["glance"] == {"customer": "Anu", "products": [], "issue": "No issues found."}
    assert "does not describe a customer issue" in a["narrative"]
    assert c.get(f"/api/history/{a['id']}").json()["glance"] == a["glance"]
