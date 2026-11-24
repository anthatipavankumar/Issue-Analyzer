"""FastAPI app: one same-origin server for the UI, the analysis stream and history.

Local mode (default): single user, unscoped history in a project-local SQLite file.
Hosted mode (PUBLIC_MODE=1): anonymous per-browser sessions scope every analysis and history call,
with rate limits, a durable usage budget, retention and tighter processing limits."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import sessions
from .config import (DEFAULT_DATA_DIR, LIMITS, STATIC_DIR, Deploy, Limits, Settings, config_problem, load_deploy,
                     load_settings, public_limits)
from .errors import AppError, app_error_handler
from .extract import SOURCE_TYPE, extract, from_text
from .pipeline import Pipeline
from .sessions import COOKIE, SlidingWindow, client_ip, new_token, owner_of, valid_token
from .store import Store, StoreError, sqlite_store, turso_store

log = logging.getLogger("issue_analyzer")

SUBMISSION_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
STORE_ERRORS = (StoreError, sqlite3.Error)


class SecurityHeaders:
    """Pure ASGI middleware (does not interfere with streaming or disconnect handling)."""

    def __init__(self, app, hsts: bool = False):
        self.app, self.hsts = app, hsts

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                h = MutableHeaders(scope=message)
                h["Content-Security-Policy"] = CSP
                h["X-Content-Type-Options"] = "nosniff"
                h["Referrer-Policy"] = "no-referrer"
                h["Cache-Control"] = "no-store" if scope["path"].startswith("/api") else "no-cache"
                if self.hsts:
                    h["Strict-Transport-Security"] = "max-age=31536000"
            await send(message)

        await self.app(scope, receive, send_wrapper)


def _line(obj: dict) -> bytes:
    return (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")


def _public(row: dict) -> dict:
    out = {k: row[k] for k in ("id", "title", "narrative", "source_type", "created_at")}
    out["glance"] = row.get("glance")  # None for records saved before this field existed
    return out


async def read_bounded(request: Request, limit: int) -> bytes:
    """Read the body while counting; abort as soon as the limit is exceeded."""
    too_large = AppError("too_large", f"The upload is larger than {limit // (1024 * 1024)} MiB.", 413)
    cl = request.headers.get("content-length")
    if cl and cl.isdigit() and int(cl) > limit:
        raise too_large
    buf = bytearray()
    async for part in request.stream():
        buf += part
        if len(buf) > limit:
            raise too_large
    return bytes(buf)


def create_app(
    data_dir: Path | None = None,
    provider_factory: Callable[[Settings], object] | None = None,
    settings_loader: Callable[[], Settings] | None = None,
    limits: Limits | None = None,
    deploy: Deploy | None = None,
    store: Store | None = None,
) -> FastAPI:
    deploy = deploy if deploy is not None else load_deploy()
    public = deploy.public
    limits = limits or (public_limits() if public else LIMITS)
    data_dir = Path(data_dir) if data_dir else DEFAULT_DATA_DIR
    load = settings_loader or load_settings

    if store is None:
        if public and deploy.turso_url and deploy.turso_token:
            store = turso_store(deploy.turso_url, deploy.turso_token)
        else:
            store = sqlite_store(data_dir / "history.sqlite3")
    state = {"ready": False, "last_purge": 0.0}

    def default_provider(s: Settings):
        from .gemini import GeminiAdapter  # imported lazily so history works without SDK problems

        return GeminiAdapter(s.api_key, s.model, limits)

    make_provider = provider_factory or default_provider

    app = FastAPI(title="Issue Analyzer", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_exception_handler(AppError, app_error_handler)

    @app.exception_handler(Exception)
    async def unexpected(_: Request, exc: Exception):
        log.error("unhandled error: %s", type(exc).__name__)  # type only: never content, paths or secrets
        return JSONResponse(AppError("internal", "Something went wrong.", 500, True).payload(), status_code=500)

    hosts = ["127.0.0.1", "localhost", "testserver", *deploy.allowed_hosts]
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts if (not public or deploy.allowed_hosts) else ["*"])
    app.add_middleware(SecurityHeaders, hsts=public)

    sem = asyncio.Semaphore(deploy.max_concurrent if public else 1)
    inflight: set[str] = set()
    tasks: set[asyncio.Task] = set()
    rl_session = SlidingWindow(deploy.rate_analyses_per_session_hour, 3600)
    rl_ip = SlidingWindow(deploy.rate_analyses_per_ip_hour, 3600)
    rl_read = SlidingWindow(deploy.rate_reads_per_ip_minute, 60)

    # ------------------------------------------------------------ storage helpers
    def init_store() -> bool:
        try:
            store.init()
            if public:
                store.purge_older_than(deploy.retention_days)
                state["last_purge"] = time.monotonic()
            state["ready"] = True
            log.info("history store ready: %s", store.kind)
        except STORE_ERRORS as e:
            state["ready"] = False
            log.error("history store not available: %s", type(e).__name__)
        return state["ready"]

    async def call_store(fn, *args, code="history_unavailable", msg="History could not be accessed right now."):
        if not state["ready"] and not await asyncio.to_thread(init_store):
            raise AppError(code, msg, 503, True)
        try:
            return await asyncio.to_thread(fn, *args)
        except STORE_ERRORS as e:
            log.error("store call failed: %s", type(e).__name__)
            raise AppError(code, msg, 503, True)

    init_store()

    # ------------------------------------------------------------ session / limits helpers
    def ip_of(request: Request) -> str:
        peer = request.client.host if request.client else None
        return client_ip(request.headers, peer) if public else (peer or "local")

    def read_owner(request: Request) -> tuple[bool, str | None]:
        """(has_scope, owner). Hosted mode without a valid session cookie sees nothing."""
        if not public:
            return True, None
        token = request.cookies.get(COOKIE)
        return (True, owner_of(token)) if valid_token(token) else (False, None)

    def limit_reads(request: Request) -> None:
        if public and not rl_read.allow(ip_of(request)):
            raise AppError("rate_limited", "Too many requests. Please wait a moment and try again.", 429, True)

    def today() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    async def check_budget() -> None:
        if not public:
            return
        u = await call_store(store.usage, today(), code="storage_unavailable",
                             msg="The test server is temporarily unavailable.")
        if ((deploy.budget_daily_analyses and u["analyses"] >= deploy.budget_daily_analyses)
                or (deploy.budget_daily_model_calls and u["calls"] >= deploy.budget_daily_model_calls)
                or (deploy.budget_total_model_calls and u["total_calls"] >= deploy.budget_total_model_calls)):
            raise AppError("budget_exhausted", "This test has used up its free usage budget, so new analyses are "
                           "paused. Please try again tomorrow or ask the person who invited you.", 503)

    # ------------------------------------------------------------ routes
    @app.get("/")
    async def index():
        return FileResponse(STATIC_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/api/health")
    async def health():
        problem = config_problem(load(), public)
        out = {
            "configured": problem is None,
            "problem": problem,
            "model": "" if (public or problem) else load().model,
            "public": public,
            "limits": {
                "max_upload_mib": limits.max_upload_bytes // (1024 * 1024),
                "max_pdf_pages": limits.max_pdf_pages,
                "max_total_chars": limits.max_total_chars,
            },
        }
        if public:
            out["retention_days"] = deploy.retention_days
            out["storage_ready"] = state["ready"]
            out["durable_history"] = store.kind == "turso"
        return out

    @app.get("/api/history")
    async def history(request: Request, q: str = "", limit: int = 50, offset: int = 0):
        limit_reads(request)
        scoped, owner = read_owner(request)
        if not scoped:
            return {"items": []}
        rows = await call_store(store.list_analyses, owner, q[:200], limit, offset)
        items = []
        for r in rows:
            r = dict(r)
            r["preview"] = " ".join(r.pop("narrative").split())[:170]
            items.append(r)
        return {"items": items}

    @app.get("/api/history/{analysis_id}")
    async def history_item(request: Request, analysis_id: int):
        limit_reads(request)
        scoped, owner = read_owner(request)
        row = await call_store(store.get_analysis, owner, analysis_id) if scoped else None
        if not row:  # same answer for "missing" and "belongs to someone else"
            raise AppError("not_found", "That saved analysis was not found.", 404)
        return _public(row)

    @app.post("/api/analyze")
    async def analyze(request: Request, submission_id: str = "", kind: str = "text", ext: str = ""):
        origin = request.headers.get("origin")
        if origin and origin.split("://", 1)[-1].split("/")[0] != request.headers.get("host"):
            raise AppError("forbidden", "Cross-origin requests are not allowed.", 403)
        if not SUBMISSION_RE.match(submission_id):
            raise AppError("validation", "A valid submission id is required.", 400)
        if kind not in ("text", "file"):
            raise AppError("validation", "Unknown source kind.", 400)

        problem = config_problem(load(), public)
        if problem:
            raise AppError("not_configured", problem, 503)

        # session: hosted mode derives the owner from an HttpOnly cookie (created on first analysis)
        token, owner, fresh = None, None, False
        if public:
            token = request.cookies.get(COOKIE)
            if not valid_token(token):
                token, fresh = new_token(), True
            owner = owner_of(token)
            if not rl_session.allow(owner) or not rl_ip.allow(ip_of(request)):
                raise AppError("rate_limited", "You have reached the hourly limit for this test. "
                               "Please try again later.", 429, True)
        if submission_id in inflight:
            raise AppError("busy", "This analysis is already running.", 409, True)
        await check_budget()

        data = await read_bounded(request, limits.max_upload_bytes)

        existing = await call_store(store.get_by_submission, owner, submission_id)
        if existing:  # idempotent retry: return what was saved, no model calls
            async def replay():
                yield _line({"type": "result", "analysis": _public(existing), "saved": True})
            resp = StreamingResponse(replay(), media_type="application/x-ndjson")
            _set_cookie(resp, request, token, fresh)
            return resp

        if kind == "text":
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                raise AppError("unreadable", "The text could not be decoded.", 422)
            items = await asyncio.to_thread(from_text, text, limits)
            source_type = "text"
        else:
            ext_clean = re.sub(r"[^a-z0-9]", "", ext.lower())[:8]
            items = await asyncio.to_thread(extract, ext_clean, data, limits)
            source_type = SOURCE_TYPE[ext_clean if ext_clean != "xls" else "txt"]
        del data
        if sum(len(i.text) for i in items) > limits.max_total_chars:
            raise AppError("over_budget", f"The text is longer than the {limits.max_total_chars:,}-character "
                           "limit of this release. Nothing was analyzed.", 413)

        async def stream():
            if submission_id in inflight:
                yield _line({"type": "error", **AppError("busy", "This analysis is already running.", 409, True).payload()})
                return
            inflight.add(submission_id)
            q: asyncio.Queue = asyncio.Queue()

            async def work():
                acquired = False
                pipe = None
                counted = False
                try:
                    try:
                        await asyncio.wait_for(sem.acquire(), limits.busy_wait_s)
                        acquired = True
                    except asyncio.TimeoutError:
                        raise AppError("busy", "Other analyses are running. Wait a moment and try again.", 429, True)
                    if public:  # reserve this analysis in the durable budget before spending any model calls
                        await check_budget()
                        await call_store(store.usage_add, today(), 1, 0, code="storage_unavailable",
                                         msg="The test server is temporarily unavailable.")
                        counted = True
                    provider = make_provider(load())
                    pipe = Pipeline(provider, limits, lambda s: q.put_nowait(("stage", s)))
                    async with asyncio.timeout(limits.analysis_deadline_s):
                        res = await pipe.run(items)
                    q.put_nowait(("stage", "Saving to history"))
                    try:
                        row = await asyncio.to_thread(store.insert_analysis, owner, submission_id, res.title,
                                                      res.narrative, source_type, res.glance)
                    except STORE_ERRORS as e:
                        log.error("save failed: %s", type(e).__name__)
                        raise AppError("save_failed", "The summary was produced but could not be saved to "
                                       "history. Try again.", 500, True)
                    if public:
                        await _housekeeping(owner)
                    q.put_nowait(("result", row))
                except AppError as e:
                    q.put_nowait(("error", e))
                except asyncio.CancelledError:
                    raise
                except TimeoutError:
                    q.put_nowait(("error", AppError("timeout", "The analysis took too long and was stopped. "
                                                    "Try a shorter source.", 504, True)))
                except Exception as e:  # never log content: type name only
                    log.error("unexpected failure: %s", type(e).__name__)
                    q.put_nowait(("error", AppError("internal", "Something went wrong while analyzing.", 500, True)))
                finally:
                    if acquired:
                        sem.release()
                    inflight.discard(submission_id)
                    if public and counted and pipe is not None and pipe.calls:
                        try:  # model calls actually made count against the budget, even on failure/cancel
                            await asyncio.shield(asyncio.to_thread(store.usage_add, today(), 0, pipe.calls))
                        except BaseException as e:  # noqa: BLE001 - task is ending; never mask the real outcome
                            log.error("usage update failed: %s", type(e).__name__)

            task = asyncio.create_task(work())
            tasks.add(task)
            task.add_done_callback(tasks.discard)
            try:
                yield _line({"type": "start"})
                while True:
                    try:
                        kind_, val = await asyncio.wait_for(q.get(), limits.heartbeat_s)
                    except asyncio.TimeoutError:
                        yield _line({"type": "ping"})  # keeps the connection alive through the host's proxy
                        continue
                    if kind_ == "stage":
                        yield _line({"type": "stage", "text": val})
                    elif kind_ == "result":
                        yield _line({"type": "result", "analysis": _public(val), "saved": True})
                        return
                    else:
                        yield _line({"type": "error", **val.payload()})
                        return
            finally:
                if not task.done():
                    task.cancel()  # client went away or aborted: nothing is saved

        resp = StreamingResponse(stream(), media_type="application/x-ndjson")
        _set_cookie(resp, request, token, fresh)
        return resp

    async def _housekeeping(owner: str | None) -> None:
        """Per-session cap and hourly retention purge. Best effort: never fails an analysis."""
        try:
            if owner:
                await asyncio.to_thread(store.trim_owner, owner, deploy.max_history_per_session)
            if time.monotonic() - state["last_purge"] > 3600:
                state["last_purge"] = time.monotonic()
                await asyncio.to_thread(store.purge_older_than, deploy.retention_days)
        except STORE_ERRORS as e:
            log.error("housekeeping failed: %s", type(e).__name__)

    def _set_cookie(resp, request: Request, token: str | None, fresh: bool) -> None:
        if not (public and token and fresh):
            return
        secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
        resp.set_cookie(COOKIE, token, max_age=deploy.session_max_age_s, httponly=True, samesite="lax",
                        secure=secure, path="/")

    return app


app = create_app()
