"""Hosted-test behaviour: session isolation, limits, budget, retention, durable store, secrets.
Uses the TEST-ONLY scripted provider and a TEST-ONLY Turso stand-in (mechanics, not the real services)."""
import re
import sqlite3
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

import builders as B
from app.config import Deploy, LIMITS, Settings, public_limits
from app.main import create_app
from app.sessions import COOKIE, owner_of
from app.store import StoreError, sqlite_store, turso_store
from conftest import TEST_SETTINGS, events
from fake_turso import FakeTurso, TOKEN
from fakes import FakeProvider

SHORT = "Customer: my AeroSound H7 headphones are not charging, order ORD-784521."


def pub(**kw) -> Deploy:
    base = dict(public=True, retention_days=7, budget_daily_analyses=50, budget_daily_model_calls=500,
                budget_total_model_calls=5000, rate_analyses_per_session_hour=50, rate_analyses_per_ip_hour=100,
                rate_reads_per_ip_minute=1000)
    base.update(kw)
    return Deploy(**base)


def make_app(tmp, provider=None, deploy=None, store=None, limits=None, settings=TEST_SETTINGS):
    return create_app(data_dir=tmp, provider_factory=lambda s: provider or FakeProvider(),
                      settings_loader=lambda: settings, deploy=deploy or pub(), store=store,
                      limits=limits or replace(public_limits(), heartbeat_s=10.0))


def visitor(app):
    return TestClient(app, base_url="https://testserver")  # each TestClient has its own cookie jar


def client(tmp, **kw):
    return visitor(make_app(tmp, **kw))


def post(c, text=SHORT, sid="aaaaaaaa-0001"):
    return c.post(f"/api/analyze?submission_id={sid}&kind=text", content=text.encode())


def last(r):
    return events(r)[-1]


def today():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


# ---------------------------------------------------------------- session isolation

def test_history_is_isolated_between_browser_sessions(tmp_path):
    shared = sqlite_store(tmp_path / "shared.sqlite3")  # ONE database behind every visitor
    provider = FakeProvider()
    app = make_app(tmp_path, provider=provider, store=shared)
    a, b = visitor(app), visitor(app)
    ra = last(post(a))
    assert ra["type"] == "result"
    aid = ra["analysis"]["id"]
    assert [h["id"] for h in a.get("/api/history").json()["items"]] == [aid]
    assert a.get(f"/api/history/{aid}").status_code == 200

    nocookie, forged = visitor(app), visitor(app)
    forged.cookies.set(COOKIE, "x" * 43)
    for who in (b, nocookie, forged):  # never analysed / no cookie / forged cookie
        assert who.get("/api/history").json() == {"items": []}
        assert who.get(f"/api/history/{aid}").status_code == 404
        assert who.get("/api/history?q=AeroSound").json() == {"items": []}

    calls = len(provider.calls)
    rb = last(post(b))  # B uses the SAME submission id as A: must get its own record, never A's
    assert rb["type"] == "result" and rb["analysis"]["id"] != aid and len(provider.calls) > calls
    assert [h["id"] for h in a.get("/api/history").json()["items"]] == [aid]
    assert [h["id"] for h in b.get("/api/history").json()["items"]] == [rb["analysis"]["id"]]
    assert b.get(f"/api/history/{aid}").status_code == 404


def test_session_cookie_is_httponly_secure_unguessable_and_hashed_in_storage(tmp_path):
    shared = sqlite_store(tmp_path / "s.sqlite3")
    c = client(tmp_path, store=shared)
    r = post(c)
    sc = r.headers["set-cookie"]
    assert COOKIE in sc and "HttpOnly" in sc and "Secure" in sc and "SameSite=lax" in sc and "Path=/" in sc
    token = c.cookies.get(COOKIE)
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", token)
    assert token not in r.text and token not in str(r.url) and token not in c.get("/api/history").text
    owner = sqlite3.connect(tmp_path / "s.sqlite3").execute("SELECT owner FROM analyses").fetchone()[0]
    assert owner == owner_of(token) and owner != token and token not in owner
    assert "set-cookie" not in post(c, sid="aaaaaaaa-0002").headers  # session continues; no new cookie
    assert "set-cookie" not in c.get("/api/history").headers


def test_reading_history_never_creates_a_session(tmp_path):
    r = client(tmp_path).get("/api/history")
    assert r.json() == {"items": []} and "set-cookie" not in r.headers


# ---------------------------------------------------------------- limits and budget

def test_rate_limits_per_session_per_ip_and_reads(tmp_path):
    shared = sqlite_store(tmp_path / "r.sqlite3")
    c = client(tmp_path, deploy=pub(rate_analyses_per_session_hour=2), store=shared)
    assert last(post(c, sid="bbbbbbbb-0001"))["type"] == "result"
    assert last(post(c, sid="bbbbbbbb-0002"))["type"] == "result"
    r = post(c, sid="bbbbbbbb-0003")
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limited"

    app = make_app(tmp_path, deploy=pub(rate_analyses_per_ip_hour=2), store=shared)
    codes = [post(visitor(app), sid=f"cccccccc-000{i}").status_code for i in range(3)]
    assert codes == [200, 200, 429]  # three DIFFERENT visitors from the same address

    c3 = client(tmp_path, deploy=pub(rate_reads_per_ip_minute=2), store=shared)
    assert [c3.get("/api/history").status_code for _ in range(3)] == [200, 200, 429]


def test_budget_stops_new_analyses_and_counts_model_calls(tmp_path):
    st = sqlite_store(tmp_path / "b.sqlite3")
    p = FakeProvider()
    c = client(tmp_path, provider=p, deploy=pub(budget_daily_analyses=2), store=st)
    assert last(post(c, sid="dddddddd-0001"))["type"] == "result"
    assert last(post(c, sid="dddddddd-0002"))["type"] == "result"
    calls_before = len(p.calls)
    r = post(c, sid="dddddddd-0003")
    assert r.status_code == 503 and r.json()["error"]["code"] == "budget_exhausted"
    assert len(p.calls) == calls_before  # refused before any model call
    u = st.usage(today())
    assert u["analyses"] == 2 and u["calls"] == calls_before and u["total_calls"] == calls_before


def test_model_call_budgets_daily_and_total_and_failures_count(tmp_path):
    for field in ("budget_daily_model_calls", "budget_total_model_calls"):
        st = sqlite_store(tmp_path / f"{field}.sqlite3")
        c = client(tmp_path, deploy=pub(**{field: 3}), store=st)
        assert last(post(c, sid="eeeeeeee-0001"))["type"] == "result"   # 2 calls (< 3): allowed
        assert last(post(c, sid="eeeeeeee-0002"))["type"] == "result"   # now at 4 calls
        r = post(c, sid="eeeeeeee-0003")
        assert r.status_code == 503 and r.json()["error"]["code"] == "budget_exhausted", field
    st = sqlite_store(tmp_path / "fail.sqlite3")
    c = client(tmp_path, provider=FakeProvider(malformed=2), store=st)
    assert last(post(c, sid="ffffffff-0001"))["error"]["code"] == "bad_model_output"
    assert st.usage(today())["calls"] == 2  # spent calls count even when the analysis fails


def test_public_limits_are_tighter_and_upload_cap_enforced(tmp_path):
    pl = public_limits()
    assert pl.max_upload_bytes == 5 * 1024 * 1024 < LIMITS.max_upload_bytes
    assert pl.max_model_calls < LIMITS.max_model_calls and pl.max_total_chars < LIMITS.max_total_chars
    app = create_app(data_dir=tmp_path, provider_factory=lambda s: FakeProvider(),
                     settings_loader=lambda: TEST_SETTINGS, deploy=pub())  # default (public) limits
    c = visitor(app)
    r = c.post("/api/analyze?submission_id=gggggggg-0001&kind=file&ext=txt", content=b"a" * (6 * 1024 * 1024))
    assert r.status_code == 413 and r.json()["error"]["code"] == "too_large"
    assert c.get("/api/history").json() == {"items": []}


def test_hosted_errors_hide_setup_details_and_secrets(tmp_path):
    app = make_app(tmp_path, settings=Settings("", ""))
    c = visitor(app)
    r = post(c, sid="hhhhhhhh-0001")
    assert r.status_code == 503 and ".env" not in r.text and "GEMINI" not in r.text
    h = c.get("/api/health").json()
    assert h["public"] is True and h["model"] == "" and h["retention_days"] == 7


def test_progress_stream_sends_heartbeats_while_the_model_is_slow(tmp_path):
    c = client(tmp_path, provider=FakeProvider(delay=0.7), limits=replace(public_limits(), heartbeat_s=0.2))
    types = [e["type"] for e in events(post(c))]
    assert "ping" in types and types[-1] == "result"


# ---------------------------------------------------------------- retention

def test_retention_purge_and_per_session_cap(tmp_path):
    st = sqlite_store(tmp_path / "ret.sqlite3")
    st.init()
    for i in range(5):
        st.insert_analysis("owner-a", f"sid-a-{i:04d}", f"t{i}", "n", "text")
    st.insert_analysis("owner-b", "sid-b-0001", "tb", "n", "text")
    st.b.run([("UPDATE analyses SET created_at='2020-01-01T00:00:00+00:00' WHERE submission_id=?", ["sid-a-0000"])],
             write=True)
    st.purge_older_than(7)
    assert {r["title"] for r in st.list_analyses("owner-a")} == {"t1", "t2", "t3", "t4"}
    st.trim_owner("owner-a", 2)
    assert {r["title"] for r in st.list_analyses("owner-a")} == {"t3", "t4"}
    assert [r["title"] for r in st.list_analyses("owner-b")] == ["tb"]  # other owners untouched


# ---------------------------------------------------------------- durable (Turso) store, stand-in server

def test_turso_store_crud_isolation_usage_and_restart(tmp_path):
    fake = FakeTurso()

    def mk():
        return turso_store("libsql://db-org.turso.io", TOKEN, fake.client())

    a = client(tmp_path, store=mk())
    aid = last(post(a))["analysis"]["id"]
    # "restart": brand-new app + brand-new store object against the same remote database
    app2 = make_app(tmp_path, store=mk())
    a2 = visitor(app2)
    a2.cookies.set(COOKIE, a.cookies.get(COOKIE))
    assert [h["id"] for h in a2.get("/api/history").json()["items"]] == [aid]
    other = visitor(app2)
    assert other.get("/api/history").json() == {"items": []} and other.get(f"/api/history/{aid}").status_code == 404
    st = mk()
    base = st.usage("2000-01-01")["total_calls"]
    st.usage_add("2000-01-01", 1, 5)
    st.usage_add("2000-01-01", 1, 2)
    u = st.usage("2000-01-01")
    assert (u["analyses"], u["calls"], u["total_calls"]) == (2, 7, base + 7)


def test_turso_wrong_token_and_outage_fail_safely_without_leaking(tmp_path):
    fake = FakeTurso()
    bad = turso_store("libsql://db-org.turso.io", "wrong-token-xyz", fake.client())
    try:
        bad.init()
        raise AssertionError("should have failed")
    except StoreError as e:
        assert "wrong-token-xyz" not in str(e)
    c = client(tmp_path, store=turso_store("libsql://db-org.turso.io", TOKEN, fake.client()))
    assert last(post(c))["type"] == "result"
    fake.fail = True  # outage
    r = c.get("/api/history")
    assert r.status_code == 503 and r.json()["error"]["code"] == "history_unavailable"
    assert TOKEN not in r.text and "turso" not in r.text.lower()
    r = post(c, sid="iiiiiiii-0001")
    assert r.status_code == 503 and TOKEN not in r.text and "turso.io" not in r.text
    fake.fail = False
    assert c.get("/api/history").status_code == 200  # recovers without a restart


def test_no_temp_files_are_left_behind(tmp_path):
    c = client(tmp_path / "data")
    last(post(c))
    last(c.post("/api/analyze?submission_id=jjjjjjjj-0001&kind=file&ext=png", content=B.png_bytes(["x"])))
    files = [p.name for p in (tmp_path / "data").rglob("*") if p.is_file()]
    assert all(n.startswith("history.sqlite3") for n in files), files


# ---------------------------------------------------------------- secrets stay out of the repository

ROOT = Path(__file__).resolve().parent.parent
KEY_LIKE = re.compile(r"AQ\.[A-Za-z0-9_-]{30,}|AIza[0-9A-Za-z_-]{30,}|eyJ[A-Za-z0-9_-]{40,}\.")
SKIP_DIRS = {".venv", "data", "__pycache__", ".pytest_cache", ".git"}


def _shippable_files():
    """Files that git would include: everything except what .gitignore names."""
    for p in ROOT.rglob("*"):
        rel = p.relative_to(ROOT)
        if p.is_dir() or SKIP_DIRS & set(rel.parts):
            continue
        if p.name == ".env" or p.suffix in (".sqlite3", ".zip") or (p.name.startswith(".env.") and p.name != ".env.example"):
            continue
        yield p


def test_gitignore_excludes_secrets_and_data():
    lines = (ROOT / ".gitignore").read_text().split()
    for must in (".env", "data/", ".venv/", "*.sqlite3"):
        assert must in lines
    assert "!.env.example" in lines


def test_no_key_like_strings_in_any_shippable_file():
    bad = [str(p.relative_to(ROOT)) for p in _shippable_files()
           if KEY_LIKE.search(p.read_text(encoding="utf-8", errors="ignore"))]
    assert bad == []


def test_env_example_and_blueprint_contain_only_placeholders():
    assert "GEMINI_API_KEY=PASTE_KEY_HERE" in (ROOT / ".env.example").read_text()
    bp = (ROOT / "render.yaml").read_text()
    for secret in ("GEMINI_API_KEY", "TURSO_DATABASE_URL", "TURSO_AUTH_TOKEN"):
        block = bp.split(f"key: {secret}")[1].split("- key:")[0]
        assert "sync: false" in block and "value:" not in block, secret
    assert "plan: free" in bp
