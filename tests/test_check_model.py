"""Offline checks for safe, bounded provider diagnostics."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from google.genai import errors as gerrors

from app import check_model as C


def client():
    c = Mock()
    c.models.list.return_value = [SimpleNamespace(name="models/test-model", supported_actions=["generateContent"])]
    return c


def test_list_only_does_not_generate():
    c = client()
    C.check(c, "test-model", True)
    c.models.generate_content.assert_not_called()


def test_failed_ping_is_one_call_and_prints_only_safe_fields(capsys):
    c = client()
    c.models.generate_content.side_effect = gerrors.ServerError(503, {
        "error": {"status": "UNAVAILABLE", "message": "SECRET-KEY AND SOURCE CONTENT"}})
    with pytest.raises(SystemExit) as exit_info:
        C.check(c, "test-model", False)
    assert exit_info.value.code == 1
    c.models.generate_content.assert_called_once_with(model="test-model", contents="Reply with: ok")
    output = capsys.readouterr().out
    assert '"http_status": 503' in output and '"provider_status": "UNAVAILABLE"' in output
    assert "SECRET" not in output and "SOURCE CONTENT" not in output


def test_model_listing_failure_does_not_generate_or_leak(capsys):
    c = client()
    c.models.list.side_effect = gerrors.ClientError(403, {"error": {"message": "SECRET"}})
    with pytest.raises(SystemExit):
        C.check(c, "test-model", False)
    c.models.generate_content.assert_not_called()
    assert "SECRET" not in capsys.readouterr().out


def test_main_disables_sdk_retries_and_closes_client(monkeypatch):
    c = client()
    factory = Mock(return_value=c)
    monkeypatch.setattr(C.genai, "Client", factory)
    monkeypatch.setattr(C, "load_settings", lambda: SimpleNamespace(api_key="test-key", model="test-model"))
    monkeypatch.setattr(C, "config_problem", lambda _: None)
    monkeypatch.setattr("sys.argv", ["check_model", "--list-only"])
    C.main()
    options = factory.call_args.kwargs["http_options"]
    assert options.retry_options.attempts == 1 and options.timeout == 30000
    c.close.assert_called_once()
    c.models.generate_content.assert_not_called()
