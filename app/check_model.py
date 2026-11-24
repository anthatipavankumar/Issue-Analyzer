"""Optional helper: list models this key can use and make ONE tiny call with the configured model.
Never prints the key.   .venv\\Scripts\\python.exe -m app.check_model"""
from __future__ import annotations

import argparse
import json
import re

from google import genai
from google.genai import types

from .config import config_problem, load_settings
from .gemini import classify, diagnostic_fields


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list-only", action="store_true", help="Check model access without generating content")
    args = parser.parse_args()
    s = load_settings()
    problem = config_problem(s)
    if problem:
        raise SystemExit(problem)
    client = genai.Client(api_key=s.api_key, http_options=types.HttpOptions(
        timeout=30000, retry_options=types.HttpRetryOptions(attempts=1)))
    try:
        check(client, s.model, args.list_only)
    finally:
        client.close()


def report_failure(stage: str, e: Exception) -> None:
    error, _, _ = classify(e)
    print(json.dumps({"stage": stage, "category": error.code, **diagnostic_fields(e)}))


def check(client, model: str, list_only: bool) -> None:
    safe_model = model if re.fullmatch(r"(?:models/)?[A-Za-z0-9._-]{1,100}", model) else "<invalid identifier>"
    print("Configured model:", safe_model)
    names = []
    try:
        for m in client.models.list():
            if "generateContent" in (m.supported_actions or []):
                names.append(m.name.removeprefix("models/"))
    except Exception as e:
        report_failure("list_models", e)
        raise SystemExit(1) from None
    print(f"{len(names)} models support generateContent for this key.")
    print("Configured model listed:", model in names)
    for n in sorted(names)[:40]:
        print("  ", n)
    if model not in names:
        raise SystemExit("Configured GEMINI_MODEL is not in the list. Choose one above and update .env.")
    if list_only:
        return
    try:
        client.models.generate_content(model=model, contents="Reply with: ok")
        print("One tiny call succeeded: the model answers and quota is available right now.")
    except Exception as e:
        report_failure("generate_content", e)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
