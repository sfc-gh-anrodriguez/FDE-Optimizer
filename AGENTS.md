## Repository Layout, Git, Documentation & Work Logs
- **Git Remote (Empty Repo — Full Control):** `https://github.com/sfc-gh-anrodriguez/FDE-Optimizer.git` is a completely empty repository that we control in full. Use `main` as the primary branch, commit incrementally after every verified milestone, and NEVER commit binary files.
- **Dedicated Folder for All New Files:** Place ALL newly created files inside `solution/` so reviewers can immediately distinguish our work from the starter bundle:
  - `solution/optimizer/` — optimizer source code
  - `solution/evaluator/` — evaluator source code
  - `solution/tests/` — unit tests and evaluator self-verification suite
  - `solution/scripts/` — benchmarking and pre-submission audit scripts
  - `solution/docs/` — `ARCHITECTURE.md`, `TESTING_GUIDE.md`, `PLAN.md`, `AI_USAGE.md`, `BENCHMARKS.md`
  - `solution/logs/` — `conversation_log.txt` (record of prompts and assistant replies) and `terminal_logs.txt` (record of shell commands and outputs)
- **Root Directory Hygiene & Zero Collisions with Starter Files:** Do NOT modify or overwrite `docs/README.md` or any original documentation file. At the repo root, only add or touch: `.gitignore`, `AGENTS.md`, `START_HERE.md`, and thin executable wrappers `./optimize` and `./evaluate` delegating to `solution/`.
- **Living Documentation:** Keep `START_HERE.md`, `solution/docs/ARCHITECTURE.md`, and `solution/docs/TESTING_GUIDE.md` updated at the end of every phase.
- **Conversation & Terminal Logging:** At the end of every turn/phase, append:
  1. The user prompt and your final written reply (with phase header and timestamp) to `solution/logs/conversation_log.txt`.
  2. All key terminal commands run during that phase and their stdout/stderr outputs to `solution/logs/terminal_logs.txt`.