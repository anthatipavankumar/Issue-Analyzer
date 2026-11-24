"""Optional helper: list models this key can use and make ONE tiny call with the configured model.
Never prints the key.   .venv\\Scripts\\python.exe -m app.check_model"""
from __future__ import annotations

import asyncio

from google import genai

from .config import LIMITS, config_problem, load_settings
from .gemini import GeminiAdapter


def main() -> None:
    s = load_settings()
    problem = config_problem(s)
    if problem:
        raise SystemExit(problem)
    client = genai.Client(api_key=s.api_key)
    names = []
    try:
        for m in client.models.list():
            if "generateContent" in (m.supported_actions or []):
                names.append(m.name.removeprefix("models/"))
    except Exception as e:
        raise SystemExit(f"Could not list models ({type(e).__name__}). Check the key and the connection.")
    print(f"{len(names)} models support generateContent for this key.")
    print("Configured model listed:", s.model in names)
    for n in sorted(names)[:40]:
        print("  ", n)
    if s.model not in names:
        raise SystemExit("Configured GEMINI_MODEL is not in the list. Choose one above and update .env.")

    async def ping():
        a = GeminiAdapter(s.api_key, s.model, LIMITS)
        return await a._call(lambda: a.client.aio.models.generate_content(model=s.model, contents="Reply with: ok"))

    try:
        asyncio.run(ping())
        print("One tiny call succeeded: the model answers and quota is available right now.")
    except Exception as e:
        print("Tiny call failed:", getattr(e, "code", type(e).__name__), getattr(e, "message", ""))


if __name__ == "__main__":
    main()
