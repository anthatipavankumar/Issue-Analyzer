"""Run: .venv\\Scripts\\python.exe -m app   (binds 127.0.0.1 on the first free port from 8765)."""
from __future__ import annotations

import logging
import os
import re
import socket

import uvicorn

from .config import DEFAULT_PORT, load_deploy


def free_port(start: int) -> int:
    for port in range(start, start + 50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue  # in use by something else: leave it alone, try the next one
            return port
    raise SystemExit(f"No free port found between {start} and {start + 49}.")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    if load_deploy().public:  # hosted: bind to the platform's PORT on all interfaces, trust its proxy headers
        commit = os.environ.get("RENDER_GIT_COMMIT", "")
        safe_commit = commit if re.fullmatch(r"[0-9a-fA-F]{40,64}", commit) else "unknown"
        logging.getLogger("issue_analyzer").info("deployment commit=%s", safe_commit)
        port = int(os.environ.get("PORT", "10000"))
        print(f"Issue Analyzer (hosted mode) listening on 0.0.0.0:{port}", flush=True)
        uvicorn.run("app.main:app", host="0.0.0.0", port=port, log_level="warning", access_log=False,
                    proxy_headers=True, forwarded_allow_ips="*", timeout_keep_alive=30, limit_concurrency=64)
        return
    port = free_port(int(os.environ.get("APP_PORT", DEFAULT_PORT)))
    print(f"Issue Analyzer: http://127.0.0.1:{port}  (Ctrl+C to stop)", flush=True)
    uvicorn.run("app.main:app", host="127.0.0.1", port=port, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
