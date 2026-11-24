"""TEST-ONLY stand-in for Turso's HTTP /v2/pipeline endpoint, backed by in-memory SQLite.
It exercises our client and SQL, but it is NOT Turso: real-service behaviour is verified separately."""
import json
import sqlite3
import threading

import httpx

TOKEN = "test-turso-token-not-real"


class FakeTurso:
    def __init__(self):
        self.db = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        self.lock = threading.Lock()
        self.requests = 0
        self.fail = False  # simulate an outage

    @staticmethod
    def _val(a):
        t = a["type"]
        return None if t == "null" else int(a["value"]) if t == "integer" else a["value"]

    @staticmethod
    def _out(v):
        if v is None:
            return {"type": "null"}
        if isinstance(v, int):
            return {"type": "integer", "value": str(v)}
        return {"type": "text", "value": str(v)}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        if self.fail:
            raise httpx.ConnectError("down", request=request)
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, json={"error": "unauthorized"})
        assert request.url.path == "/v2/pipeline"
        results = []
        with self.lock:
            for r in json.loads(request.content)["requests"]:
                if r["type"] == "close":
                    results.append({"type": "ok", "response": {"type": "close"}})
                    continue
                st = r["stmt"]
                try:
                    cur = self.db.execute(st["sql"], [self._val(a) for a in st.get("args", [])])
                    cols = [{"name": d[0]} for d in (cur.description or [])]
                    rows = [[self._out(v) for v in row] for row in cur.fetchall()] if cur.description else []
                    results.append({"type": "ok", "response": {"type": "execute", "result": {
                        "cols": cols, "rows": rows, "affected_row_count": cur.rowcount, "last_insert_rowid": None}}})
                except sqlite3.Error as e:
                    results.append({"type": "error", "error": {"message": str(e)}})
        return httpx.Response(200, json={"baton": None, "base_url": None, "results": results})

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))
