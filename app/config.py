"""Configuration: private settings from .env and ALL processing limits in one place."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = ROOT / "data"
STATIC_DIR = ROOT / "static"
ENV_PATH = ROOT / ".env"
DEFAULT_PORT = 8765


@dataclass(frozen=True)
class Limits:
    """Centralized, documented limits (also listed in README.md)."""

    max_upload_bytes: int = 10 * 1024 * 1024  # 10 MiB, enforced while streaming the body
    max_pdf_pages: int = 100
    max_xlsx_sheets: int = 50
    max_xlsx_cells: int = 500_000
    max_xlsx_rows: int = 50_000
    max_csv_rows: int = 50_000
    max_zip_uncompressed_bytes: int = 100 * 1024 * 1024  # decompressed XLSX size
    max_image_pixels: int = 25_000_000
    max_total_chars: int = 600_000  # all extracted/transcribed text
    max_chunks: int = 60
    max_model_calls: int = 150  # per analysis, including retries of malformed output
    chunk_chars: int = 12_000
    short_source_chars: int = 2_000  # one complete chunk may return facts and a validated draft together
    overlap_segments: int = 3
    segment_max_chars: int = 3_000  # larger messages are split, never truncated
    min_page_text_chars: int = 40  # below this a PDF page is read visually
    image_page_text_chars: int = 150  # a page with images and less text is read visually
    consolidation_batch: int = 60
    call_timeout_s: float = 90.0
    analysis_deadline_s: float = 900.0
    max_attempts: int = 3  # per model call for transient failures
    backoff_cap_s: float = 30.0
    retry_delay_cap_s: float = 60.0  # provider retry guidance longer than this => fail
    parallel_visual_calls: int = 2
    busy_wait_s: float = 1.0
    heartbeat_s: float = 10.0  # keep the progress stream alive through proxies


LIMITS = Limits()


@dataclass(frozen=True)
class Settings:
    api_key: str
    model: str


def load_settings(env_path: Path = ENV_PATH) -> Settings:
    values = dotenv_values(env_path) if env_path.exists() else {}
    key = (values.get("GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY") or "").strip()
    model = (values.get("GEMINI_MODEL") or os.environ.get("GEMINI_MODEL") or "").strip()
    return Settings(api_key=key, model=model)


def config_problem(s: Settings, public: bool = False) -> str | None:
    """Plain-language setup problem, or None. Never includes the key. Hosted mode hides setup details."""
    if public and (not s.api_key or not s.model):
        return "This test server is not fully set up yet. Please tell the person who invited you."
    k = s.api_key
    if not k or "PASTE" in k.upper() or k.lower().startswith("your"):
        return "GEMINI_API_KEY is missing. Add it to the .env file in the project folder and restart the app."
    if not s.model or "VERIFIED" in s.model.upper() or s.model.lower().startswith("your"):
        return "GEMINI_MODEL is missing. Add a model id to the .env file in the project folder and restart the app."
    return None


# ---------------------------------------------------------------- public (hosted) mode

def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name) or default)
    except ValueError:
        return default


@dataclass(frozen=True)
class Deploy:
    """Hosted-test settings. Everything is off/unbounded for the local app (PUBLIC_MODE unset)."""

    public: bool = False
    retention_days: int = 7                 # saved analyses are deleted after this many days
    max_history_per_session: int = 30       # oldest saved analyses beyond this are deleted
    session_max_age_s: int = 7 * 86400
    rate_analyses_per_session_hour: int = 8
    rate_analyses_per_ip_hour: int = 20
    rate_reads_per_ip_minute: int = 90
    budget_daily_analyses: int = 0          # 0 = unlimited (local)
    budget_daily_model_calls: int = 0
    budget_total_model_calls: int = 0
    max_concurrent: int = 1
    allowed_hosts: tuple[str, ...] = ()
    turso_url: str = ""
    turso_token: str = ""


def load_deploy() -> Deploy:
    """Read hosted-mode settings from the process environment (hosting secrets), never from files."""
    if _env("PUBLIC_MODE").lower() not in ("1", "true", "yes"):
        return Deploy()
    hosts = [h.strip() for h in _env("ALLOWED_HOSTS").split(",") if h.strip()]
    if _env("RENDER_EXTERNAL_HOSTNAME"):
        hosts.append(_env("RENDER_EXTERNAL_HOSTNAME"))
    return Deploy(
        public=True,
        retention_days=_env_int("HISTORY_RETENTION_DAYS", 7),
        max_history_per_session=_env_int("MAX_HISTORY_PER_SESSION", 30),
        session_max_age_s=_env_int("HISTORY_RETENTION_DAYS", 7) * 86400,
        rate_analyses_per_session_hour=_env_int("RATE_ANALYSES_PER_SESSION_HOUR", 8),
        rate_analyses_per_ip_hour=_env_int("RATE_ANALYSES_PER_IP_HOUR", 20),
        rate_reads_per_ip_minute=_env_int("RATE_READS_PER_IP_MINUTE", 90),
        budget_daily_analyses=_env_int("BUDGET_DAILY_ANALYSES", 30),
        budget_daily_model_calls=_env_int("BUDGET_DAILY_MODEL_CALLS", 250),
        budget_total_model_calls=_env_int("BUDGET_TOTAL_MODEL_CALLS", 2500),
        max_concurrent=max(1, _env_int("MAX_CONCURRENT_ANALYSES", 2)),
        allowed_hosts=tuple(hosts),
        turso_url=_env("TURSO_DATABASE_URL"),
        turso_token=_env("TURSO_AUTH_TOKEN"),
    )


def public_limits(base: Limits = LIMITS) -> Limits:
    """Tighter processing limits for a small invitation-only test (smaller than the local defaults)."""
    from dataclasses import replace

    return replace(
        base,
        max_upload_bytes=5 * 1024 * 1024,
        max_pdf_pages=20,
        max_xlsx_sheets=10,
        max_xlsx_rows=5_000,
        max_xlsx_cells=50_000,
        max_csv_rows=5_000,
        max_zip_uncompressed_bytes=25 * 1024 * 1024,
        max_image_pixels=16_000_000,
        max_total_chars=120_000,
        max_chunks=12,
        max_model_calls=40,
        analysis_deadline_s=300.0,
        busy_wait_s=20.0,
    )
