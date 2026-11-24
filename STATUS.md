# STATUS

## Bounded Gemini retry fix (2026-11-24)
User confirmed deployed model `gemini-3.5-flash-lite`, local/deployed key equality, and Render errors HTTP 503 UNAVAILABLE / 504 DEADLINE_EXCEEDED on `/v1`. Two bounded direct checks (one attempt each, no SDK retries) succeeded on `/v1`: minimal request in 1.27 s; application extraction prompt + ChunkFacts schema + JSON mode + temperature 0 in 1.86 s with schema validation. No demonstrated model/API/schema incompatibility; no model or billing change. Installed google-genai 3.6.1 defaults to `/v1`, consistent with Google's November API-version documentation.
Confirmed retry/accounting bug: SDK defaults to five attempts inside the adapter's three-attempt loop, while the pipeline counted only logical calls. Disabled SDK retries; added per-attempt pipeline reservations for text and vision, rejecting before the call limit is exceeded. Recorded usage includes failed/retried attempts; outer analysis deadline and adapter retry settings remain unchanged. Offline Gemini/pipeline/public/diagnostic checks: 64 passed; pip check passed. Deployment verification follows this checkpoint.

## Gemini failure diagnosis (2026-11-24)
Live text and PNG checks returned `provider_unavailable`; this maps to Google SDK APIError HTTP 5xx, but previous logs hide the precise status and category. Added allowlisted provider status, numeric HTTP status and exception class to failure logs without messages, details or request content. `app.check_model --list-only` checks model listing without generation; the default helper now makes at most one tiny generation request with SDK retries disabled and emits safe failure metadata. Application model, retries and request schema unchanged. Render settings/logs require a connected Render account or safe user-supplied output; deployed model/key access and the exact server error remain unconfirmed. No provider call made during this diagnosis. Saved-history isolation/persistence and deployed diagnostic verification remain pending.

## Production dependency fix (2026-11-24)
Moved the existing `httpx==0.28.1` pin from development requirements into production requirements; both `app/gemini.py` and `app/store.py` import it. No other dependency pins or application behavior changed.
Verified in a clean temporary Python 3.12.10 environment with only `requirements.txt` installed: imports of `app.gemini`, `app.store`, `app.main`, `app.__main__`, `app.extract` and `app.pipeline` passed with pytest absent; `pip check` passed. After installing only `pytest==9.2.0` as the test runner, `python -m pytest -q --tb=short --basetemp=<temporary test directory> tests/test_gemini.py tests/test_public.py` passed (21 tests); `pip check` passed again. Checks used a temporary source copy, without the original `.env`, database or `.venv`. Render deployment has not been checked.

Updated: 2026-11-24. Built in `C:\Users\7030248\projects\Issue Analyzer` (user override of the path in CLAUDE.md). No git repo; nothing committed. Old customer-issue-analyzer project not present and untouched.

## Implemented
Backend (`app/`): config + central limits, errors, SQLite history (idempotent insert), extractors (TXT, CSV, XLSX all sheets, PNG/JPG, PDF text + scanned/mixed pages), Gemini adapter (bounded retry, error mapping), pipeline (chunking with overlap, per-chunk structured facts, coverage check, hierarchical grouping, supersession, compose + validation), FastAPI routes with NDJSON progress stream, `python -m app` (127.0.0.1, first free port from 8765), `python -m app.check_model`.
UI (`static/`): 3 screens per the approved preview, mode exclusivity with confirm dialogs, cancel, real stage text, history search, reduced-motion, narrow layout.
Deviations from PLAN.md: no `start.ps1` (README gives commands); uploads are raw-body requests (no multipart) read in memory, so no temp files exist to clean up.

## Verified
- `.venv\Scripts\python.exe -m pytest -q` -> 39 passed (synthetic fixtures + TEST-ONLY scripted provider: mechanics only).
- Browser smoke (built-in browser, test-only fake provider server on temp data): paste -> loading card with stage text -> summary with "Saved to history" -> History list + search no-match -> source-switch confirm dialog keeps draft -> 375 px layout. Real app on 8765 shows the setup banner and disabled Analyze (no key configured).

## Live check (2026-11-24, user-authorized, synthetic fixture only)
gemini-3.8-flash: 503 high demand on every attempt. gemini-3.5-flash-lite (one-run override, .env untouched): intermittent 503s, one run failed, one produced a validated 95-word narrative: headphones dispatched (TRK-55102), monitor refund pending not paid, IDs/amount verbatim, injection ignored; the pickup correction was reported as a customer/agent disagreement (17 vs 18 November) rather than resolved. Single run, not a statistical accuracy claim.
After the correction fix (stronger extraction prompt + `infer_corrections` safety net: needs a correction cue AND the replaced value named and found in an earlier same-issue claim): one live rerun on gemini-3.5-flash-lite gave a 106-word narrative reporting the pickup as corrected to 18 November (17 November no longer shown), refund still pending, other checks unchanged. 41 tests pass.

## At a glance panel (added on user request; supersedes CLAUDE.md's "no separate entity boxes")
Customer / Product / Issue rows above the narrative. Customer = verified name (+ID), Products = names copied from the source and kept per issue, Issue = one validated sentence (IDs, amounts and brand/model-like names must appear in the source; each issue's product must be named). Stored as JSON in `analyses.glance` (migrated in place; older rows stay NULL and the panel is hidden, nothing invented). 49 tests pass; browser-checked with the fake-provider server (multi-product, "Not provided", older record). One live run on gemini-3.5-flash-lite produced the correct panel for the synthetic fixture.

## No-issue conversations (user sample: thanks-only chat between Anu and Vikram)
Fixes: extraction schema gained `is_problem` (pleasantries/"everything works" are never issues; such issues are discarded in code); no-issue result now returns glance {customer: name, products: [], issue: "No issues found."} and a narrative naming the customer; customer name falls back to an explicit "Customer - Name:" / "Customer (Name):" speaker label when the model returns none (ambiguous labels are not guessed); minimum narrative length lowered 20 -> 8 words so short valid summaries are not rejected. Fixture: tests/fixtures/thanks_no_issue.txt. 54 tests pass. Live run of the sample on gemini-3.5-flash-lite (the .env model): customer "Anu", issue "No issues found.". The exact original failure message was not captured, so the root cause is inferred (spurious issue or over-strict validation), not reproduced.

## Hosted test deployment (prepared, NOT deployed)
Host: Render free web service (private GitHub repo) + Turso free DB (durable history over HTTPS). Code: `app/store.py` (one SQL layer, SQLite or Turso backend), `app/sessions.py`, public-mode config/limits in `app/config.py`, `app/main.py` (cookie sessions, rate limits, durable usage budget, retention, heartbeat), `render.yaml`, `.python-version`, `DEPLOY.md`, `app/check_store.py`. 70 tests pass (new: tests/test_public.py with a TEST-ONLY Turso stand-in: isolation, cookies, rate limits, budget, retention, outage handling, secret scan). Hosted-mode UI notice checked in the browser with the fake provider. Local git repo on master with one commit (43 files; secrets, DBs, venv, caches excluded and checked); origin set to github.com/anthatipavankumar/Issue-Analyzer but NOT created or pushed (this network web filter blocks github.com, gh CLI absent, account not confirmed). Waiting on the user: create the empty private repo and `git push -u origin master` from an unblocked network, Turso DB, Render Blueprint with 3 secrets (see DEPLOY.md). Not verified: real Turso protocol behaviour, Render streaming timeouts, live HTTPS URL.

## NOT verified
- Repeatability of live results, multi-chunk live runs, live image/scanned-PDF transcription. Model id `gemini-3.8-flash` (from the user, unverified; check with `app.check_model`). Free quota. Upload through the browser file picker/drag-drop (API path tested only). Visual check of reduced-motion.

## Next (historical)
1. User saves key + model in `.env` privately, restarts the app, confirms.
2. Run `.venv\Scripts\python.exe -m app.check_model`.
3. One synthetic live run with `tests\builders.long_conversation()` text; review narrative against the fixture (headphones dispatched; monitor refund pending not paid; pickup 18 November; injection ignored; IDs/amount verbatim).
