"""TEST-ONLY: hosted-mode UI check on localhost with the scripted FakeProvider and a temp database.
Not real model output. Run:  .venv\\Scripts\\python.exe tests\\smoke_public.py   (port 8798)"""
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import uvicorn  # noqa: E402

from app.config import Deploy, Settings, public_limits  # noqa: E402
from app.main import create_app  # noqa: E402
from fakes import FakeProvider  # noqa: E402

data = Path(tempfile.mkdtemp(prefix="issue-analyzer-public-smoke-"))
print(f"*** TEST-ONLY hosted-mode smoke server, FAKE provider, http://127.0.0.1:8798, temp data {data} ***", flush=True)
dep = Deploy(public=True, retention_days=7, budget_daily_analyses=30, budget_daily_model_calls=250,
             budget_total_model_calls=2500, rate_analyses_per_session_hour=8, rate_analyses_per_ip_hour=20,
             rate_reads_per_ip_minute=90, max_concurrent=2)
app = create_app(data_dir=data, provider_factory=lambda s: FakeProvider(delay=1.0),
                 settings_loader=lambda: Settings("test-key-not-real", "test-model"), deploy=dep,
                 limits=public_limits())
uvicorn.run(app, host="127.0.0.1", port=8798, log_level="warning", access_log=False)
