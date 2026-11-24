"""Adapter error mapping and bounded retry (no network)."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from google.genai import errors as gerrors

import app.gemini as G
from app.config import LIMITS
from app.errors import AppError
from app.extract import Item
from app.pipeline import Pipeline
from app.schemas import ChunkFacts


def adapter():
    a = G.GeminiAdapter.__new__(G.GeminiAdapter)
    a.model = "m"
    a.limits = replace(LIMITS, call_timeout_s=1.0)
    a._before_attempt = None
    a._provider_calls = 0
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


@pytest.mark.parametrize("status,category", [
    (401, "UNAUTHENTICATED"), (403, "PERMISSION_DENIED"), (404, "NOT_FOUND"),
    (429, "RESOURCE_EXHAUSTED"), (400, "INVALID_ARGUMENT"),
    (500, "INTERNAL"), (503, "UNAVAILABLE"),
])
def test_failure_log_has_redacted_provider_metadata(status, category, caplog):
    exc = err(status)
    exc.status = category
    a = adapter()
    a.limits = replace(a.limits, max_attempts=1)

    async def make():
        raise exc

    with pytest.raises(AppError):
        call(a, make)
    assert f"http_status={status}" in caplog.text
    assert f"provider_status={category}" in caplog.text
    assert f"exception_class={type(exc).__name__}" in caplog.text
    assert "SECRET-PROVIDER-PAYLOAD" not in caplog.text


@pytest.mark.parametrize("exc", [err(503), httpx.ConnectError("SECRET-PAYLOAD"),
                                  asyncio.TimeoutError("SECRET-PAYLOAD"),
                                  TypeError("SECRET-PAYLOAD")])
def test_diagnostics_do_not_include_free_text(exc):
    exc.status = "SECRET-PAYLOAD"
    fields = G.diagnostic_fields(exc)
    assert fields["provider_status"] == "UNKNOWN"
    assert "SECRET" not in str(fields)


def test_adapter_disables_sdk_retries(monkeypatch):
    factory = Mock()
    monkeypatch.setattr(G.genai, "Client", factory)
    G.GeminiAdapter("test-key", "test-model", LIMITS)
    options = factory.call_args.kwargs["http_options"]
    assert options.retry_options.attempts == 1
    assert options.timeout == LIMITS.call_timeout_s * 1000


@pytest.mark.parametrize("budget", [2, 3])
def test_pipeline_counts_actual_attempts_and_enforces_budget(budget):
    a = adapter()
    attempts = []

    async def generate_content(**kwargs):
        attempts.append(1)
        if len(attempts) < 3:
            raise err(503)
        return SimpleNamespace(text='{"customer_name":"", "customer_id":"", "issues":[], '
                                    '"contradictions":[], "unsupplied_attachments":[], "no_issue":true}')

    a.client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))
    pipe = Pipeline(a, replace(LIMITS, max_model_calls=budget))
    if budget == 2:
        with pytest.raises(AppError) as caught:
            asyncio.run(pipe._json("system", "synthetic", ChunkFacts))
        assert caught.value.code == "over_budget"
    else:
        assert asyncio.run(pipe._json("system", "synthetic", ChunkFacts)).no_issue
    assert len(attempts) == pipe.calls == budget


def test_outer_deadline_cancels_attempt_without_retrying():
    a = adapter()
    pipe = Pipeline(a, LIMITS)
    attempts = []

    async def make():
        attempts.append(1)
        await asyncio.Event().wait()

    async def run():
        async with asyncio.timeout(0.01):
            await a._call(make)

    with pytest.raises(TimeoutError):
        asyncio.run(run())
    assert len(attempts) == pipe.calls == 1


def test_visual_attempts_are_counted_once_including_retries():
    a = adapter()
    attempts = []

    async def generate_content(**kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise err(503)
        return SimpleNamespace(text="Synthetic image transcription")

    a.client = SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))
    pipe = Pipeline(a, LIMITS)
    items = asyncio.run(pipe._resolve_visual([Item("visual", "Image 1", mime="image/png", data=b"synthetic")]))
    assert items[0].text == "Synthetic image transcription"
    assert len(attempts) == pipe.calls == 2


def test_failure_identifies_stage_and_global_attempt_without_repeating_success(caplog):
    a = adapter()
    pipe = Pipeline(a, LIMITS)
    successes = []

    async def transcribe():
        successes.append(1)
        return "synthetic transcript"

    async def extract():
        raise err(503)

    async def run():
        await a._call(transcribe, "image_extraction")
        await a._call(extract, "extraction")

    with caplog.at_level("INFO", logger="issue_analyzer.gemini"):
        with pytest.raises(AppError):
            asyncio.run(run())
    assert len(successes) == 1 and pipe.calls == 4
    assert "succeeded stage=image_extraction call=1 attempt=1" in caplog.text
    for call_number, attempt in ((2, 1), (3, 2), (4, 3)):
        assert f"stage=extraction call={call_number} attempt={attempt}" in caplog.text
    assert "SECRET-PROVIDER-PAYLOAD" not in caplog.text
