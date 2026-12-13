# Lessons from HackerRank Orchestrate October 2026 ("Ghost Data Still Exists")

**October result:** Rank **#3241 / 4094** — Total **32.0 / 100**

| Component | Score | Max | % |
| --- | ---: | ---: | ---: |
| Code | 1.8 | 30 | 6.0% |
| Output | 19.2 | 30 | 64.0% |
| AI interview | 8.4 | 30 | 28.0% |
| Chat transcript | 2.6 | 10 | 26.0% |

**Sources inspected (read-only):**
- October repo: `C:\Users\shrey\OneDrive\Desktop\PnC\Web Development\MY_PROJECTS\HackerRank Orchestrate October'26`
- Transcript: `October'26/log.txt` (211 lines, 8 entries)
- Official contract: `October'26/problem_statement.md`, `October'26/README.md`, `October'26/AGENTS.md` (mirroring `github.com/interviewstreet/hackerrank-orchestrate-october26`, verified present via web search)
- **Could not inspect:**
  - `October'26/code.zip` — `PermissionError` / `Access is denied` in sandbox (contents inferred only from `scratch/package_submission.py`)
  - `October'26/.env` — exists on disk; contents intentionally not read (listed in `.gitignore:1`)
  - Official GitHub repo live pages beyond the local clone — only search summary retrieved

---

## Checklist Verdicts (`YES` / `NO` / `UNKNOWN`)

| # | Item | Verdict | Evidence (`file:line` or quote) |
| --- | --- | --- | --- |
| 1 | Coded before reading the full problem statement and data | **NO** *(partial caveat)* | `log.txt:21-23` read `problem_statement.md`, `README.md`, `AGENTS.md`, and CSVs in turn 1. **Caveat:** `dataset/deletion_rules.csv` was never loaded anywhere in `code/`, and PNG/PDF contents were not read by the pipeline. |
| 2 | No written architecture; design changed by patching | **YES** | No design/architecture doc exists in the repo (`ghost-data-master-plan.md` from `log.txt:24` is missing). Shipped `README.md` is the unmodified organizer template (`scratch/package_submission.py:9`). `code/audit.py:51-55` is an abandoned stub returning `("COMPLETE", [])`. `code/main.py:43-48` indexes `self.activities_by_res` and never uses it. |
| 3 | Rules hardcoded to sample IDs or sample answers | **YES** | `code/evidence.py:614-620`: `if "support_001" in text and "Priya Raman" in text:` hardcoding `support_001` / `priya.raman@gmail.com`. `code/main.py:222`: `best_ev = matched_records[0]["file_id"] if matched_records else "evidence_54"`, leaking `"evidence_54"` into `output.csv:2,4,8,14,19,21,22,24,30`. |
| 4 | Evidence files / images / PDFs ignored or only partly read | **YES** | `dataset/evidence/` has 94 files (24 `.sql`, 4 `.pdf`, 11 `.png`, 26 `.log`, 28 `.json`, 1 `.txt`). `code/evidence.py:40-47` has **no `.png` handler** (11/11 images ignored). `_parse_pdf()` (`code/evidence.py:601-624`) only checks the single hardcoded `"support_001"` / `"Priya Raman"` match. |
| 5 | LLM output used without schema validation | **NO** *(N/A at runtime)* | Zero LLM calls exist anywhere in `code/*.py` (`test_gemini.py` is standalone and `.gitignore`d). Instead, `code/intent.py:11-32` uses 14 regexes defaulting to `True`, while `evaluation/usage_report.md:34-42` mixes coding-agent IDE tokens into the production run table. |
| 6 | LLM doing arithmetic or date logic that code should do | **NO** *(N/A at runtime)* | No LLM runs in `code/main.py`. Instead, Python code implemented flawed date/correlation logic: `code/main.py:110-116` matches *any* `account_service` activity within ±43,200 s (12 h) of `reported_at` without checking `user_id` or `audit_at`. |
| 7 | No evaluator, or an evaluator that only checked the output format | **YES** | `scratch/validate_output.py:1-56` checks only CSV schema/enums/step numbers. `code/evaluation/main.py:68-77` **skips all 15/32 cases** whose step counts differ when computing `field_accuracy`, reporting a misleading `99.6%` while exact sequence accuracy is `46.9%` (15/32). |
| 8 | Claimed "done / fixed / verified" without running anything | **YES** | `evaluation/evaluation_report.md:100-115` claims Custom Case 3 (`"Je ne souhaite pas supprimer mon compte"`) passes `intent.py`, but `code/intent.py:21-22` only matches `r"ne supprimez pas"` and `r"pas de suppression"` — it returns `True` (deletion). `evaluation_report.md:139` claims a "120-minute window", whereas `code/main.py:114` uses `43200` s (720 min / 12 h). `log.txt:112` claims `"99.6% field accuracy"` and `"ready-to-submit"`. |
| 9 | Missed edge cases: missing values, pending vs zero, date cutoffs, conflicting records | **YES** | Unresolved user silently returns `NOT_APPLICABLE` (`code/main.py:65-67`). Non-matching `request_text` defaults to deletion (`code/intent.py:32`). `audit_at` cutoff bypassed (`code/main.py:110-116`, `code/evidence.py:280`). First-seen `resource_id` wins on conflicts (`code/main.py:134-138`). Errors swallowed with `except Exception: pass` (`code/evidence.py:141,232,265,409,598,621,623`). Fabricated `account_NNN` from `user_id` digits (`code/main.py:120-124`). |
| 10 | No tests, poor README, not reproducible, secrets in files | **YES** | Zero unit tests in `code/`. Packaged `README.md` is the unmodified organizer template (`scratch/package_submission.py:9`). Package name `code/` shadows Python stdlib `code` module (`code/main.py:20-23`). Secrets check: `.env` exists and is in `.gitignore:1`; no secrets found in `code/*.py`, `test_gemini.py`, or `log.txt`. |
| 11 | `log.txt` incomplete or written after the fact | **YES** | Entire build, debugging, evaluation, reporting, and packaging collapsed into one turn (`log.txt:106-130`, `23:57:54` → `00:44:04`). Turns 4 & 5 repeat the identical prompt (`log.txt:84,109`). Zero intermediate debugging, design trade-offs, or failure logs. |
| 12 | My own prompts were vague ("fix it", "continue") with no decision or check from me | **YES** | Turn 1 (`log.txt:15`): delegated everything (`"as I don't have much knowledge..."`). Turns 4 & 5 (`log.txt:84,109`): `"ABsolutely flashyyy, lessgoo, and acquire the throne of 1st Prize....!!!!!!"` — no spec, no decision, no verification gate. |

---

## Things Antigravity Did Wrong

| Mistake | Evidence | Score Hurt | Concrete Rule for December | How We Will Verify the Rule |
| --- | --- | --- | --- | --- |
| Hardcoded sample answer and fallback evidence ID | `code/evidence.py:614-620` (`support_001` / `Priya Raman`); `code/main.py:222` (`"evidence_54"` in `output.csv:2,4,8,14,19,21,22,24,30`) | **Code** (1.8/30), **Output** (19.2/30) | Never hardcode any sample ID, name, email, or fallback `evidence_id`. If evidence is missing, emit an explicit error/flag, never a fake ID. | Grep `code/` for sample IDs/emails and add a test asserting no hardcoded fallback IDs exist. |
| Ignored 11 PNGs, 3/4 PDFs, and `deletion_rules.csv` | `code/evidence.py:40-47` (no `.png` branch), `code/evidence.py:601-624` (PDF hardcoded), `deletion_rules.csv` never opened | **Code**, **Output** | Before coding, list every input file and extension; build an inventory asserting 100% of required input files and policy CSVs are actually parsed and referenced. | Run a startup/test assertion reporting parsed count vs total count for every file type. |
| Broken evaluator hid 15/32 failures | `code/evaluation/main.py:68-77` skips mismatched-length cases, reporting fake `99.6%` vs `46.9%` exact sequence | **Code**, **AI interview** (8.4/30) | Evaluator must penalize missing/extra steps and mismatched lengths (0 credit for skipped items) and report per-field precision/recall/F1 over **all** cases. | Run evaluator on a deliberately broken fixture (wrong length, wrong field) and confirm score drops as expected. |
| Unverified / false claims in reports | `evaluation_report.md:100-115` (Custom Case 3 fails `code/intent.py:21-22`); `evaluation_report.md:139` (120 min vs `43200` s in `code/main.py:114`) | **Code**, **AI interview** | Every custom test case and metric claimed in `evaluation.md` must be produced by running a real script and pasting its actual output — never hand-written prose. | Store runnable tests in `code/tests/` and regenerate report metrics directly from test execution output. |
| Misleading `usage_report.md` (IDE tokens mixed with runtime) | `evaluation/usage_report.md:34-42` lists `24 interactive sessions / 524,660 tokens` for a zero-LLM batch script | **Code**, **AI interview** | Track only real runtime API calls, tokens, and costs emitted by the solution itself during the final scored run; clearly separate dev/IDE usage from runtime usage. | Emit a JSON/log usage counter from the runtime wrapper and generate `evaluation/usage_report.md` from that log. |
| Silent `except Exception: pass` and bad fallbacks | `code/evidence.py:141,232,265,409,598,621,623`; `code/main.py:65-67,110-124` (unrelated user ±12 h, fabricated `account_NNN`) | **Code**, **Output** | Fail loud or log structured warnings on parse errors; never match unrelated records by time proximity alone; never fabricate resource IDs. | Run tests with malformed/missing inputs and assert structured error counts are surfaced and `audit_at` cutoff is strictly enforced. |
| Abandoned stub, unused index, stdlib shadowing, template README | `code/audit.py:51-55`; `code/main.py:43-48`; `from code.identity import ...` shadows stdlib `code`; `scratch/package_submission.py:9` packs organizer README | **Code** (1.8/30) | Write a real architecture doc and custom `README.md` (setup, architecture, run command, limitations). Remove dead files and never shadow stdlib module names. | Inspect `code.zip` listing before upload; run the README command in a clean directory/venv to confirm it reproduces `output.csv`. |
| Collapsed development `log.txt` | `log.txt:106-130` compresses the entire build into one summary entry | **Chat transcript** (2.6/10) | Log every real engineering step, design decision, bug found, test result, and failure — append-only, live per turn, with exact `tool=` and `model=`. | Check `log.txt` after every session for timestamped entries, real decisions, and zero placeholder text. |

---

## Things I Did Wrong

| Mistake | Evidence | Score Hurt | Concrete Rule for December | How We Will Verify the Rule |
| --- | --- | --- | --- | --- |
| Zero technical direction or acceptance criteria | `log.txt:15` (full blind delegation); `log.txt:84,109` (`"ABsolutely flashyyy, lessgoo..."` repeated twice) | **Chat transcript** (2.6/10), **Code** | Every prompt must state the goal, constraints, expected artifact, and what check proves it is done. No cheerleading prompts. | Self-check every prompt before sending: does it name (a) what to build/check, (b) what NOT to do, and (c) how to verify? |
| Never reviewed code, diffs, or evaluator flaws | `code/evaluation/main.py` skipped 15/32 cases; `code/evidence.py:614` hardcoded `support_001`; 11 PNGs ignored — never questioned | **Code**, **Output**, **AI interview** | Before approving any step, require Antigravity to show (1) exact files changed, (2) raw test/eval output, and (3) what is **still broken or unimplemented**. | Never move to packaging/submission until every metric discrepancy (like 99.6% vs 46.9%) is explained in plain English. |
| Did not understand the system enough for the AI interview | AI interview **8.4/30 (28%)**; submitted a 0-LLM regex script without knowing why | **AI interview** (8.4/30) | After each module is built, ask for a 5-line plain-English walkthrough (inputs → logic → failure modes → trade-offs) and write my own summary in notes. | Before submission, do a mock 5-question interview covering architecture, edge cases, evaluator design, failures, and cost. |
| Asked irrelevant tool questions instead of auditing the agent | `log.txt:194` (asked about `impeccable` frontend skill for a backend Python agent) | **Chat transcript** (2.6/10) | Spend review turns inspecting actual outputs, edge cases, logs, and rubric items — not tangential tooling. | Map each session back to the published rubric (Code, Output, AI interview, Transcript). |

---

## Top 5 Rules for December 2026

1. **No fake shortcuts, no silent skips:** Every required input file, policy rule, and edge case must be parsed and handled; zero hardcoded sample IDs, zero fake fallback IDs, and zero silent `except: pass`.
2. **Real evaluator first, before tuning:** Build a strict evaluator that scores **all** cases (including length mismatches, `as_of` cutoffs, constraints, and evidence citations) and verify it fails on a broken fixture.
3. **Every claim backed by a real run:** Reports (`evaluation/evaluation.md`, `evaluation/usage_report.md`), custom test cases, and README commands must come straight from executed code and logged runtime stats — never prose written by hand.
4. **Ship a clean, documented, reproducible `code/`:** Write a real architecture plan before coding, write a custom `README.md`, delete dead stubs, add unit tests, and run from a clean command without shadowing stdlib names.
5. **Drive the session like an engineer (for both Code and AI Interview):** Replace vague prompts with explicit specs and review gates; ask for raw outputs and plain-English trade-offs on every turn so `log.txt` is rich and you can defend every design choice live.
