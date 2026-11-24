import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import LIMITS, Settings  # noqa: E402
from app.main import create_app  # noqa: E402

TEST_SETTINGS = Settings("test-key-not-real", "test-model")


def small_limits(**kw):
    return replace(LIMITS, chunk_chars=1200, **kw)


def make_client(tmp_path, provider, limits=None, settings=TEST_SETTINGS):
    app = create_app(data_dir=tmp_path, provider_factory=lambda s: provider,
                     settings_loader=lambda: settings, limits=limits or small_limits())
    return TestClient(app)


def events(resp):
    return [json.loads(x) for x in resp.text.splitlines() if x.strip()]


def post_text(client, text, sid="11111111-aaaa-bbbb-cccc-000000000001"):
    return client.post(f"/api/analyze?submission_id={sid}&kind=text", content=text.encode("utf-8"),
                       headers={"content-type": "text/plain; charset=utf-8"})


def post_file(client, data, ext, sid="11111111-aaaa-bbbb-cccc-000000000002"):
    return client.post(f"/api/analyze?submission_id={sid}&kind=file&ext={ext}", content=data,
                       headers={"content-type": "application/octet-stream"})


@pytest.fixture
def tmp_data(tmp_path):
    return tmp_path / "data"
