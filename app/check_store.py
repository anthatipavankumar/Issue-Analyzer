"""Optional helper: verify your Turso database credentials BEFORE deploying.

Put TURSO_DATABASE_URL and TURSO_AUTH_TOKEN in your local .env (git-ignored), then run:
    .venv\\Scripts\\python.exe -m app.check_store
It creates the tables, writes one throw-away row, reads it back, deletes it, and prints OK or the failure
type. It never prints the URL or the token."""
from __future__ import annotations

from dotenv import dotenv_values

from .config import ENV_PATH
from .store import StoreError, turso_store


def main() -> None:
    v = dotenv_values(ENV_PATH) if ENV_PATH.exists() else {}
    url, token = (v.get("TURSO_DATABASE_URL") or "").strip(), (v.get("TURSO_AUTH_TOKEN") or "").strip()
    if not url or not token or "PASTE" in (url + token).upper():
        raise SystemExit("TURSO_DATABASE_URL and TURSO_AUTH_TOKEN are not set in .env.")
    try:
        st = turso_store(url, token)
        st.init()
        row = st.insert_analysis("check-store-owner", "check-store-0001", "check", "check", "text", None)
        assert st.get_analysis("check-store-owner", row["id"])["title"] == "check"
        assert st.get_analysis("someone-else", row["id"]) is None  # owner scoping works
        st.b.run([("DELETE FROM analyses WHERE owner=?", ["check-store-owner"])], write=True)
        st.usage("2000-01-01")
        print("OK: Turso reachable, tables created, read/write/delete and owner scoping work.")
    except StoreError as e:
        raise SystemExit(f"FAILED: {e} (check the URL, the token, and that the database exists).")


if __name__ == "__main__":
    main()
