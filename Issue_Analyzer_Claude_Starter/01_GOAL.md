# Prompt 1 — Goal

Read CLAUDE.md in this selected folder and treat it as the project contract. Confirm the actual working directory and that it is the separate issue-analyzer-prerelease project. If the selected folder is the old customer-issue-analyzer repository, stop before writes and ask the user to select the new folder.

Our goal is a useful pre-release that takes one English customer-support source, understands the issues and outputs a concise, accurate narrative for a senior reviewer. The interface has Analyze, Summary and persistent local History, matching the user's approved white-and-blue preview. Inputs can be typed/pasted text or one TXT, PNG/JPG, PDF, CSV or XLSX up to 10 MiB. Include scanned PDFs. The summary naturally includes available customer/order/product details, actions already taken and latest status, without separate information boxes. No suggestions or evidence panels.

This is a fresh application with no authentication, Docker or old enterprise infrastructure. Accuracy takes priority over summarization speed. Complete source coverage and reconciliation of chronological corrections matter more than retrieving a few similar chunks. No model guarantees perfect accuracy. Network/model quota and unreadable input must yield truthful failures.

For this step only, inspect existing files and return a concise understanding of the goal, scope boundaries and acceptance criteria, plus genuine blockers if any. Do not install dependencies or implement yet. Do not ask questions already answered in CLAUDE.md. I will send the plan prompt next.
