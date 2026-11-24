# Prompt 2 — Plan

Read CLAUDE.md and 01_GOAL.md. Produce a short implementation plan for the complete approved pre-release, then save it to PLAN.md. This is planning only. Do not install packages or implement yet.

Use a single FastAPI server serving vanilla HTML/CSS/JavaScript, SQLite history and a small Gemini adapter. Python 3.12 is already installed on the user's Windows machine. Avoid requiring Node, Docker, Postgres, separate workers, local OCR binaries or an embeddings/vector database service. Select minimal parsing dependencies and the current official Google GenAI SDK. Check provider structured-output/vision/file limits using official documentation. Model name is configurable and must be verified against available free quota before live testing.

Plan a minimal folder structure, same-origin API, persistent history schema, validation/error contract and one-server Windows startup. Explain how analysis runs without freezing history requests and how request cancellation, bounded concurrency, network timeouts, duplicate submission and temporary files are handled within this small architecture. Avoid an unnecessary durable job queue. If a hard provider/budget limit prevents a source from being processed in full, fail clearly.

Include per-format extraction for TXT, CSV, all XLSX sheets, images and scanned/mixed PDFs, the 10 MiB upload gate and centralized expanded-content safety limits. Preserve timestamps and speaker/source order. Detail full-coverage chunking, bounded hierarchical consolidation, per-issue status reconciliation, internal provenance and structured response validation. Semantic retrieval may supplement processing but cannot omit source regions. Explain how extraction uncertainty will avoid unsupported facts in the final narrative.

Map implementation stages to focused acceptance checks. Include one synthetic long conversation with decisive facts at the beginning, middle and end, a later correction, a pending refund wrongly assumed paid and two different product statuses. Include UI persistence, malicious source instructions, malformed output, quota handling and unreadable files. Real semantic evaluation requires reviewing actual model output against fixtures. Mocked tests alone cannot establish accuracy.

Provide the exact minimal private configuration the user must enter. Use a placeholder key and model name until verified. No live sends yet. Report any unresolved tradeoffs and choose practical defaults consistent with CLAUDE.md. The user will next send 03_IMPLEMENTATION.md to authorize execution of the plan.
