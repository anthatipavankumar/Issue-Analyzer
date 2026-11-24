# Issue Analyzer (pre-release)

Local app that turns one English customer-support source into a concise narrative for a reviewer.
FastAPI + plain HTML/CSS/JS + SQLite + Google Gemini (free tier). Runs only on `127.0.0.1`.
Accuracy is checked, not guaranteed, and the Gemini free tier has limited and changing quota.

## Setup (fresh Windows PowerShell, Python 3.12)
Run each command from the project folder, one at a time:

```powershell
cd "C:\Users\7030248\projects\Issue Analyzer"
```
```powershell
py -3.12 -m venv .venv
```
```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt
```
```powershell
Copy-Item .env.example .env
```
Then open `.env` in an editor and set the two fields yourself (never paste the key into chat):

| Field | Meaning |
|---|---|
| `GEMINI_API_KEY` | Your key from Google AI Studio (free tier) |
| `GEMINI_MODEL` | A model id available to your key with free quota |

Verify the model and quota before real use (lists models for your key, makes one tiny call, never prints the key):
```powershell
.venv\Scripts\python.exe -m app.check_model
```

## Run
```powershell
.venv\Scripts\python.exe -m app
```
It prints the URL, normally `http://127.0.0.1:8765`. If that port is taken by another program it uses the next
free one (up to 8814) and leaves the other program alone. Stop with Ctrl+C. Without a valid `.env` the app still
starts and History works; Analyze shows a setup message.

## Tests (development)
```powershell
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```
```powershell
.venv\Scripts\python.exe -m pytest -q
```
Tests use synthetic fixtures and a scripted test-only provider: they verify mechanics, not real model accuracy.
`tests\smoke_server.py` starts a test-only fake-provider server on port 8799 with a temp data folder, for UI checks.

## Supported inputs
One source per analysis: pasted/typed text, or one file: TXT, PNG, JPG/JPEG, PDF (including scans), CSV, XLSX.
Legacy `.xls` is rejected. File type is checked against the real file content, not just the extension.

## Data location
History: `data\history.sqlite3` (project-local, git-ignored, survives restarts). Only the title, narrative, source
type, timestamp and a submission id are stored. Raw input is not stored and no temporary input files are written
(uploads are held in memory only). Logs contain counts and error codes, never content or keys.

## Limits (all in `app\config.py`)
| Limit | Value |
|---|---|
| Upload / pasted text | 10 MiB, enforced while reading the request |
| PDF pages | 100 |
| XLSX | 50 sheets, 50,000 non-empty rows, 500,000 cells, 100 MiB decompressed |
| CSV rows | 50,000 |
| Image size | 25 megapixels |
| Extracted text | 600,000 characters |
| Model calls per analysis | 150 (at most 60 text parts of ~12,000 characters, 3-segment overlap) |
| Per-call timeout / overall deadline | 90 s / 15 min |
| Retries | 3 attempts for transient errors with capped backoff; one retry for malformed output |

A source over any limit fails clearly before a summary is produced; nothing is truncated. A source within these
limits can still exceed your Gemini free quota; the app then reports the quota problem and saves nothing.

## Hosted test (friends, public HTTPS link)
See `DEPLOY.md`: Render free web service + Turso free database, per-browser anonymous sessions, rate limits and a usage budget. The local app is unchanged unless `PUBLIC_MODE=1` is set.

## Summary screen
An "At a glance" panel (Customer, Product, Issue) sits above the narrative. Values come only from the analysis; missing ones show "Not provided". Records saved before this panel existed show the narrative only.

## How it works (short)
Every part of the source is processed. Each part yields structured facts (claims with who/state/positions).
Facts are merged, grouped across parts, and reconciled in code (a later explicit correction supersedes an
earlier claim; requested, promised, approved, dispatched, paid and completed stay distinct). The narrative is
written from those facts only, then checked in code (identifiers, amounts and status words must be supported)
before it is saved. Source text is treated as untrusted data and never as instructions.
