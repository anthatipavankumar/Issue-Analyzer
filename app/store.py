"""History + usage storage. One `Store` holds all SQL; two backends run it:

* SqliteBackend: local file (the default; also used when no hosted database is configured).
* TursoBackend: Turso/libSQL over its plain HTTP API (durable free storage for the hosted test).

Every query is parameterized. `owner=None` means unscoped (the single-user local app); in hosted mode every
call passes the session-derived owner and the SQL filters on it."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx


class StoreError(Exception):
    """Storage failed (unreachable, rejected, or a conflicting row). Never carries query text or payloads."""


# ---------------------------------------------------------------- backends

class SqliteBackend:
    kind = "sqlite"

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def run(self, stmts: list[tuple[str, list]], write: bool = False) -> list[list[dict]]:
        try:
            with closing(sqlite3.connect(self.path, timeout=5.0, isolation_level=None)) as c:
                c.row_factory = sqlite3.Row
                c.execute("PRAGMA busy_timeout=5000")
                out: list[list[dict]] = []
                if write:
                    c.execute("BEGIN IMMEDIATE")
                try:
                    for sql, args in stmts:
                        cur = c.execute(sql, args)
                        out.append([dict(r) for r in cur.fetchall()] if cur.description else [])
                    if write:
                        c.execute("COMMIT")
                except Exception:
                    if write:
                        c.execute("ROLLBACK")
                    raise
                return out
        except sqlite3.Error as e:
            raise StoreError(type(e).__name__) from None

    def prepare(self) -> None:
        try:
            with closing(sqlite3.connect(self.path, timeout=5.0)) as c:
                c.execute("PRAGMA journal_mode=WAL")
        except sqlite3.Error as e:
            raise StoreError(type(e).__name__) from None


def _arg(v: Any) -> dict:
    if v is None:
        return {"type": "null"}
    if isinstance(v, bool):
        return {"type": "integer", "value": str(int(v))}
    if isinstance(v, int):
        return {"type": "integer", "value": str(v)}
    if isinstance(v, float):
        return {"type": "float", "value": v}
    return {"type": "text", "value": str(v)}


def _cell(c: dict) -> Any:
    t = c.get("type")
    if t == "null":
        return None
    if t == "integer":
        return int(c["value"])
    if t == "float":
        return float(c["value"])
    return c.get("value")


class TursoBackend:
    kind = "turso"

    def __init__(self, url: str, token: str, client: httpx.Client | None = None):
        base = url.strip().replace("libsql://", "https://", 1).rstrip("/")
        if not base.startswith("https://"):
            raise StoreError("TURSO_DATABASE_URL must be a libsql:// or https:// URL")
        self.endpoint = base + "/v2/pipeline"
        self.headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        self.client = client or httpx.Client(timeout=httpx.Timeout(15.0, connect=8.0))

    def run(self, stmts: list[tuple[str, list]], write: bool = False) -> list[list[dict]]:
        body = {"requests": [{"type": "execute", "stmt": {"sql": s, "args": [_arg(a) for a in args]}}
                             for s, args in stmts] + [{"type": "close"}]}
        try:
            r = self.client.post(self.endpoint, json=body, headers=self.headers)
        except httpx.HTTPError as e:
            raise StoreError("unreachable:" + type(e).__name__) from None
        if r.status_code != 200:
            raise StoreError(f"http:{r.status_code}")
        try:
            results = r.json()["results"]
        except (ValueError, KeyError):
            raise StoreError("bad-response") from None
        out: list[list[dict]] = []
        for item in results[: len(stmts)]:
            if item.get("type") != "ok":
                raise StoreError("statement-failed")
            res = item["response"]["result"]
            names = [c.get("name") for c in res.get("cols", [])]
            out.append([dict(zip(names, (_cell(c) for c in row))) for row in res.get("rows", [])])
        if len(out) != len(stmts):
            raise StoreError("short-response")
        return out

    def prepare(self) -> None:
        self.run([("SELECT 1", [])])


# ---------------------------------------------------------------- store

TABLES = [
    ("""CREATE TABLE IF NOT EXISTS analyses(
          id INTEGER PRIMARY KEY,
          submission_id TEXT NOT NULL,
          title TEXT NOT NULL,
          narrative TEXT NOT NULL,
          source_type TEXT NOT NULL,
          created_at TEXT NOT NULL,
          glance TEXT,
          owner TEXT NOT NULL DEFAULT '',
          UNIQUE(owner, submission_id))""", []),
    ("CREATE INDEX IF NOT EXISTS idx_analyses_created ON analyses(created_at DESC, id DESC)", []),
    ("""CREATE TABLE IF NOT EXISTS usage(
          day TEXT PRIMARY KEY,
          analyses INTEGER NOT NULL DEFAULT 0,
          calls INTEGER NOT NULL DEFAULT 0)""", []),
]


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _public_row(d: dict | None) -> dict | None:
    if not d:
        return None
    d = dict(d)
    d.pop("owner", None)  # the owner hash never leaves the store
    raw = d.get("glance")
    try:
        g = json.loads(raw) if raw else None
        d["glance"] = g if isinstance(g, dict) else None  # NULL/invalid => None: never invent values
    except ValueError:
        d["glance"] = None
    return d


class Store:
    def __init__(self, backend):
        self.b = backend

    @property
    def kind(self) -> str:
        return self.b.kind

    def init(self) -> None:
        self.b.prepare()
        self.b.run(TABLES, write=True)
        # Older databases (before glance / sessions) lack columns: add them, leaving old rows neutral.
        try:
            cols = {r["name"] for r in self.b.run([("PRAGMA table_info(analyses)", [])])[0]}
        except StoreError:
            if self.b.kind != "turso":
                raise
            cols = {"glance", "owner"}  # a hosted database is created fresh by TABLES above
        alters = []
        if "glance" not in cols:
            alters.append(("ALTER TABLE analyses ADD COLUMN glance TEXT", []))
        if "owner" not in cols:
            alters.append(("ALTER TABLE analyses ADD COLUMN owner TEXT NOT NULL DEFAULT ''", []))
        if alters:
            self.b.run(alters, write=True)
        self.b.run([("CREATE INDEX IF NOT EXISTS idx_analyses_owner ON analyses(owner, created_at DESC)", [])],
                   write=True)

    @staticmethod
    def _scope(owner: str | None) -> tuple[str, list]:
        return ("", []) if owner is None else (" AND owner=?", [owner])

    def get_by_submission(self, owner: str | None, submission_id: str) -> dict | None:
        sc, args = self._scope(owner)
        rows = self.b.run([(f"SELECT * FROM analyses WHERE submission_id=?{sc}", [submission_id, *args])])[0]
        return _public_row(rows[0]) if rows else None

    def insert_analysis(self, owner: str | None, submission_id: str, title: str, narrative: str,
                        source_type: str, glance: dict | None = None) -> dict:
        """Idempotent per (owner, submission_id): a retry returns the original row."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        sc, args = self._scope(owner)
        res = self.b.run([
            ("INSERT OR IGNORE INTO analyses(submission_id,title,narrative,source_type,created_at,glance,owner) "
             "VALUES(?,?,?,?,?,?,?)",
             [submission_id, title, narrative, source_type, now,
              json.dumps(glance, ensure_ascii=False) if glance is not None else None, owner or ""]),
            (f"SELECT * FROM analyses WHERE submission_id=?{sc}", [submission_id, *args]),
        ], write=True)
        rows = res[1]
        if not rows:
            raise StoreError("conflict")  # id already used by another owner: refuse, never expose theirs
        return _public_row(rows[0])

    def list_analyses(self, owner: str | None, q: str = "", limit: int = 50, offset: int = 0) -> list[dict]:
        limit, offset = max(1, min(int(limit), 200)), max(0, int(offset))
        sc, args = self._scope(owner)
        sql = f"SELECT id,title,narrative,source_type,created_at FROM analyses WHERE 1=1{sc}"
        q = q.strip()
        if q:
            sql += " AND (title LIKE ? ESCAPE '\\' OR narrative LIKE ? ESCAPE '\\')"
            args += [_like(q), _like(q)]
        sql += " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?"
        return [_public_row(r) for r in self.b.run([(sql, [*args, limit, offset])])[0]]

    def get_analysis(self, owner: str | None, analysis_id: int) -> dict | None:
        sc, args = self._scope(owner)
        rows = self.b.run([(f"SELECT * FROM analyses WHERE id=?{sc}", [int(analysis_id), *args])])[0]
        return _public_row(rows[0]) if rows else None

    # -- retention -------------------------------------------------------
    def purge_older_than(self, days: int) -> None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        self.b.run([("DELETE FROM analyses WHERE created_at < ?", [cutoff])], write=True)

    def trim_owner(self, owner: str, keep: int) -> None:
        self.b.run([("DELETE FROM analyses WHERE owner=? AND id NOT IN "
                     "(SELECT id FROM analyses WHERE owner=? ORDER BY created_at DESC, id DESC LIMIT ?)",
                     [owner, owner, keep])], write=True)

    # -- usage budget ----------------------------------------------------
    def usage(self, day: str) -> dict:
        today, total = self.b.run([
            ("SELECT analyses, calls FROM usage WHERE day=?", [day]),
            ("SELECT COALESCE(SUM(calls),0) AS calls FROM usage", []),
        ], write=False)
        return {"analyses": int(today[0]["analyses"]) if today else 0,
                "calls": int(today[0]["calls"]) if today else 0,
                "total_calls": int(total[0]["calls"]) if total else 0}

    def usage_add(self, day: str, analyses: int, calls: int) -> None:
        self.b.run([("INSERT INTO usage(day,analyses,calls) VALUES(?,?,?) ON CONFLICT(day) DO UPDATE SET "
                     "analyses=analyses+excluded.analyses, calls=calls+excluded.calls", [day, analyses, calls])],
                   write=True)


def sqlite_store(path: Path) -> Store:
    return Store(SqliteBackend(path))


def turso_store(url: str, token: str, client: httpx.Client | None = None) -> Store:
    return Store(TursoBackend(url, token, client))
