"""Anonymous browser sessions for the hosted test.

The browser holds a random unguessable token in an HttpOnly cookie (never in a URL or response body).
The database only ever sees a SHA-256 of it (the "owner"), so a database leak cannot be replayed as a
session. The backend derives the owner on every history/analysis request; clients cannot supply one."""
from __future__ import annotations

import hashlib
import re
import secrets
import time
from collections import defaultdict, deque

COOKIE = "ia_session"
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{43}$")  # token_urlsafe(32)


def new_token() -> str:
    return secrets.token_urlsafe(32)


def valid_token(token: str | None) -> bool:
    return bool(token) and bool(_TOKEN.match(token))


def owner_of(token: str) -> str:
    return hashlib.sha256(("ia-session-v1:" + token).encode()).hexdigest()


class SlidingWindow:
    """In-memory limiter: at most `limit` hits per `window_s` per key (resets on restart; that is fine
    for a small test, the durable usage budget is the hard cap)."""

    def __init__(self, limit: int, window_s: float):
        self.limit, self.window = limit, window_s
        self.hits: dict[str, deque] = defaultdict(deque)

    def allow(self, key: str, now: float | None = None) -> bool:
        if self.limit <= 0:
            return True
        now = time.monotonic() if now is None else now
        q = self.hits[key]
        while q and now - q[0] > self.window:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        if len(self.hits) > 5000:  # bound memory
            for k in [k for k, v in self.hits.items() if not v or now - v[-1] > self.window][:2500]:
                self.hits.pop(k, None)
        return True


def client_ip(headers, peer: str | None) -> str:
    """Behind the host's proxy the real peer is the LAST X-Forwarded-For entry (appended by the proxy);
    earlier entries are client-supplied. Falls back to the socket peer."""
    xff = headers.get("x-forwarded-for", "")
    if xff:
        last = xff.split(",")[-1].strip()
        if last:
            return last
    return peer or "unknown"
