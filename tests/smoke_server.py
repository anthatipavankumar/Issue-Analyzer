"""TEST-ONLY server for the browser smoke pass. It uses the scripted FakeProvider and a TEMP data
directory, so nothing here is real model output and nothing touches the project's history.
Run:  .venv\\Scripts\\python.exe tests\\smoke_server.py"""
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import uvicorn  # noqa: E402

from app.config import LIMITS, Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from fakes import FakeProvider  # noqa: E402

PORT = 8799
data = Path(tempfile.mkdtemp(prefix="issue-analyzer-smoke-"))
from app.store import sqlite_store  # noqa: E402

_st = sqlite_store(data / "history.sqlite3")
_st.init()
_st.insert_analysis(None, "old-smoke-0001", "Older record (no glance data)",
                    "TEST-ONLY seeded older record saved before the At a glance panel existed.", "text", None)
print(f"*** TEST-ONLY FAKE PROVIDER on http://127.0.0.1:{PORT} -- temp data dir {data} ***", flush=True)
app = create_app(data_dir=data, provider_factory=lambda s: FakeProvider(delay=1.5),
                 settings_loader=lambda: Settings("test-key-not-real", "test-model"), limits=LIMITS)
uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning", access_log=False)
