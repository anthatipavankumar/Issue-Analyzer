# Hosted test deployment (free tier)

Goal: friends test the app from a public HTTPS link using only a browser, at zero ongoing cost,
independently of your laptop. The local app keeps working exactly as before (hosted mode is off unless
`PUBLIC_MODE=1`).

**Status: prepared and tested locally; NOT yet deployed.** Deploying needs accounts that only you can create
and secrets only you should type. Steps are below.

## Chosen setup
| Piece | Service | Why |
|---|---|---|
| Web app (HTTPS link) | **Render, free web service**, deployed from a **private** GitHub repo | Permanent free plan, no Docker for you, supports private repos |
| Durable history | **Turso free database** (talked to over plain HTTPS, no extra package) | Render's free disk is wiped on restart; Render's free Postgres expires after 30 days |
| Model | Gemini API free tier, model from `GEMINI_MODEL` | No paid fallback exists in the code |

Compared and rejected: **Hugging Face Spaces** (free, sleeps after 48 h, but its disk is also not persistent
and a Space's source is public unless private, which would block your friends); both facts are from
Hugging Face's own docs.

## Honest limits (sources: Render and Turso official docs, checked 2026-11-24)
- **It sleeps.** Render stops a free web service after 15 minutes without traffic; the next visit takes about a
  minute to wake. Render may also restart it at any time. 750 free instance-hours per month per workspace; when used
  up the service is suspended until next month. **There is no free 24/7 uptime guarantee.**
- **Small machine:** 512 MB RAM, 0.1 CPU. Large PDFs/spreadsheets are capped (below) for that reason.
- **Disk is not durable on Render.** History therefore lives in **Turso**. Turso free plan (official pricing page):
  5 GB, 500 M row reads and 10 M row writes per month; if a quota is exceeded the database is blocked until the
  next period or an upgrade. A card is stated as not required by Turso's pricing page; Render's docs do not state
  whether signup needs a card. **Do not activate billing on either service**; tell me if either asks for a card.
- **Gemini free quota is small and can change or return 503 "high demand".** Analyses then fail with a clear
  message; nothing is saved and no paid fallback exists. Free-tier terms: Google may use submitted content to improve
  its products and human reviewers may read it, so testers must use synthetic data only (the app shows a notice).
- **Not verified yet** (needs the real accounts): Render's response timeout for a streaming request (the app sends a
  heartbeat every 10 s to keep it alive), and the exact Turso HTTP behaviour. Both are checked in "Verify" below.

## What the hosted mode does
- **Anonymous per-browser sessions.** First analysis sets an `HttpOnly`, `Secure`, `SameSite=Lax` cookie holding a
  random 256-bit token. Only its SHA-256 hash is stored. History and analysis endpoints are scoped to that hash by
  the backend; tokens never appear in URLs or responses. A request without a valid cookie sees an empty history;
  another visitor's record answers 404, same as a missing one. Clearing browser data loses access to your history.
- **Retention:** saved analyses are deleted after `HISTORY_RETENTION_DAYS` (default 7), at most
  `MAX_HISTORY_PER_SESSION` (default 30) per browser. Raw inputs are never stored; uploads are processed in memory,
  so there are no temporary files to clean up.
- **Limits (tighter than local):** upload 5 MiB, 20 PDF pages, 10 sheets / 5,000 rows, 16 MP images, 120,000 extracted
  characters, 12 text parts, 40 model calls per analysis, 5-minute deadline, 2 analyses at a time (others wait up
  to 20 s then see "busy"), 90 s per model call.
- **Rate limits:** 8 analyses per browser per hour, 20 per network address per hour, 90 history reads per address
  per minute (in memory; reset when the service restarts).
- **Usage budget (durable, stored in Turso):** new analyses stop when any of these is reached:
  `BUDGET_DAILY_ANALYSES` (30/day), `BUDGET_DAILY_MODEL_CALLS` (250/day), `BUDGET_TOTAL_MODEL_CALLS` (2500 total).
  Failed analyses still count the model calls they used. Change them in Render's environment settings.
  Gemini SDK retries are disabled; the adapter owns bounded retries, and every attempt counts against
  the per-analysis call limit and recorded usage. The overall analysis deadline also covers retry waits.
  One complete source up to 2,000 characters can return facts and a draft in one structured call;
  all existing source/status/narrative checks still apply. A rejected draft uses the existing bounded
  rewrite path. Images still need a separate transcription call, and longer sources retain full coverage.
- **Errors** are fixed plain-language messages: no paths, keys or provider payloads.

## Your steps (about 20 minutes)
1. **Private GitHub repository.** The local Git repository already exists on branch `master` with one commit
   (43 files; `.env`, `data/`, `.venv/`, databases, caches and the zip are excluded and were checked), and `origin`
   is set to `https://github.com/anthatipavankumar/Issue-Analyzer.git`. On 2026-11-24 this laptop's network
   (the Allsec web filter) blocks github.com, so the repository could not be created or pushed from here. From a
   network where GitHub works (home Wi-Fi/hotspot, or after IT allows it): create an **empty private** repository
   named `Issue-Analyzer` under your account (no README or licence), then in PowerShell:
   ```powershell
   cd "C:\Users\7030248\projects\Issue Analyzer"
   ```
   ```powershell
   git push -u origin master
   ```
   Never use `--force`, and do not turn off TLS verification to get around the filter.
2. **Turso database.** Sign up at turso.tech (free plan). Create a database, then copy its **URL**
   (`libsql://...turso.io`) and create a **database auth token**. Keep both private.
3. **Optional but recommended: check Turso from your laptop first.** Add two lines to your local `.env`
   (never to a tracked file): `TURSO_DATABASE_URL=...` and `TURSO_AUTH_TOKEN=...`, then run
   ```powershell
   .venv\Scripts\python.exe -m app.check_store
   ```
   It prints `OK` or the failure type, never the secrets. Remove nothing else from `.env`.
4. **Render.** Sign up at render.com. New > **Blueprint** > connect your GitHub account, allow Render access to
   **only** the private repo, and select it. Render reads `render.yaml` (plan is `free`). When prompted, enter the
   three secrets: `GEMINI_API_KEY` (use a fresh key, not one pasted in chat), `TURSO_DATABASE_URL`,
   `TURSO_AUTH_TOKEN`. Choose **Free** if asked about a plan; **stop and ask me if Render asks for a card or
   shows any price.** Apply. The first build takes a few minutes.
5. Open the `https://....onrender.com` link Render shows. Send me the link and I will run the live checks below.

## Verify (I will do this once you give me the link)
Page loads over HTTPS with the notice; one synthetic analysis; an image upload; history isolation (second
private window sees nothing of the first); a restart (Render dashboard > Manual deploy > restart) and history still
present for the same browser; budget counter changes; error message when the model is busy.
Mocked tests cannot establish any of that: they only check the code paths.

## Safe Gemini diagnosis
In Render, open **issue-analyzer-test > Logs** and select the time of the failed synthetic analysis.
Share only the `model call failed` / `model call succeeded` lines: `code`, `exception_class`,
`http_status`, `provider_status`, `stage`, `call` and `attempt`, plus the startup `deployment commit`
line. Stages distinguish image extraction, fact extraction, consolidation and summary generation.
Never share raw exception bodies, request payloads, keys or environment dumps.
Also confirm the deployed commit and only the `GEMINI_MODEL` value from Environment; the Blueprint
is a default, not proof of the deployed setting.

If a Render shell is available, run `python -m app.check_model --list-only` there first. It prints
the configured model, whether that key can list it, and redacted error metadata; it generates no content.
Only if a provider generation check is still needed, run `python -m app.check_model` once in that
same shell: it lists models and makes at most one tiny generation request, with SDK retries disabled.
Do not run it with a local `.env` to infer which key/model Render uses. A successful list check alone
does not prove generation quota or availability. Do not change the model or retry settings on a guess.

## Stop or remove it
- Pause: Render dashboard > the service > **Settings > Suspend Service** (or Delete Service). Deleting the
  Render service stops the public link immediately.
- Stop all spending of Gemini quota: delete or restrict the API key in Google AI Studio.
- Delete data: delete the Turso database in its dashboard.
- Remove the repo: delete the private GitHub repository.

## Changing things
Budgets, retention and limits are environment variables in Render (Service > Environment). Model:
`GEMINI_MODEL` (verify with `app.check_model` locally first; models can be overloaded or retired).
