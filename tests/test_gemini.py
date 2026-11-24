"""Adapter error mapping and bounded retry (no network)."""
import asyncio
from dataclasses import replace

import httpx
import pytest
from google.genai import errors as gerrors

import app.gemini as G
from app.config import LIMITS
from app.errors import AppError


def adapter():
    a = G.GeminiAdapter.__new__(G.GeminiAdapter)
    a.model = "m"
    a.limits = replace(LIMITS, call_timeout_s=1.0)
    return a


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    slept = []

    async def fake(s):
        slept.append(s)

    monkeypatch.setattr(G.asyncio, "sleep", fake)
    return slept


def err(code, payload="SECRET-PROVIDER-PAYLOAD", details=None):
    body = {"error": {"code": code, "message": payload, "details": details or []}}
    return gerrors.ClientError(code, body) if code < 500 else gerrors.ServerError(code, body)


def call(a, make):
    return asyncio.run(a._call(make))


def test_mapping_hides_provider_payload():
    for exc, code in [(err(401), "invalid_key"), (err(403), "invalid_key"), (err(404), "model_unavailable"),
                      (err(429), "quota_exhausted"), (err(503), "provider_unavailable"),
                      (err(400), "provider_error"), (httpx.ConnectError("boom"), "network"),
                      (asyncio.TimeoutError(), "timeout")]:
        e, _, _ = G.classify(exc)
        assert e.code == code and "SECRET" not in e.message and "boom" not in e.message


def test_transient_error_retries_then_succeeds(no_sleep):
    n = {"i": 0}

    async def make():
        n["i"] += 1
        if n["i"] < 3:
            raise err(503)
        return "ok"
    assert call(adapter(), make) == "ok" and n["i"] == 3 and len(no_sleep) == 2


def test_retries_are_bounded():
    n = {"i": 0}

    async def make():
        n["i"] += 1
        raise err(503)
    with pytest.raises(AppError) as e:
        call(adapter(), make)
    assert n["i"] == 3 and e.value.code == "provider_unavailable"


def test_daily_quota_and_auth_fail_immediately():
    for exc, code in [(err(429, "Quota exceeded PerDay limit"), "quota_exhausted"), (err(401), "invalid_key"),
                      (err(404), "model_unavailable")]:
        n = {"i": 0}

        async def make(exc=exc):
            n["i"] += 1
            raise exc
        with pytest.raises(AppError) as e:
            call(adapter(), make)
        assert n["i"] == 1 and e.value.code == code


def test_provider_retry_delay_is_honoured_when_short_and_refused_when_long(no_sleep):
    short = err(429, details=[{"retryDelay": "7s"}])
    n = {"i": 0}

    async def make():
        n["i"] += 1
        if n["i"] == 1:
            raise short
        return "ok"
    assert call(adapter(), make) == "ok" and 7 <= no_sleep[0] < 9

    async def make_long():
        raise err(429, details=[{"retryDelay": "600s"}])
    with pytest.raises(AppError) as e:
        call(adapter(), make_long)
    assert e.value.code == "quota_exhausted"
