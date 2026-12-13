# Are the Campaigns Working? — Campaign Budget Allocation Agent

**HackerRank Orchestrate — December 2026**

A deterministic-first, evidence-grounded campaign budget allocation agent with cached multimodal creative inspection and a fully independent stdlib-only evaluator.

## Quick Start (One Command to Reproduce `output.csv`)

**Requirements:** Python 3.10+ (uses **Python standard library only** — zero `pip install` required).

From the **extracted `code.zip` directory** (with `dataset/` placed beside `main.py`):

```bash
python3 main.py
```

*(If running from the repository root where the code sits inside `code/`, run `python3 code/main.py` instead.)*

This regenerates:
- `output.csv` (working directory root — 500 rows, UTF-8, LF line endings, compact single-line JSON)
- `evaluation/traces.jsonl` (500 scored agent traces, one per `case_id`)
- `evaluation/usage_report.md` (runtime token & cost summary from the persistent log)

To run the independent evaluator and regenerate `evaluation/evaluation.md`:

```bash
python3 evaluation/main.py output.csv dataset/marketing_requests.csv evaluation/evaluation.md
```

To run the full unit test suite (36 tests across all modules):

```bash
python3 -m unittest discover -s tests -p "test_*.py" -v
```

To score against the 37 public sample cases:

```bash
python3 code/main.py dataset/sample_marketing_requests.csv sample_pred.csv
python3 code/scorer.py sample_pred.csv
```

Optional: to refresh the multimodal media cache (`code/cache/media_cache.json`) from scratch, set `GEMINI_API_KEY` in your environment (never commit `.env`) and run:

```bash
python3 code/run_media_batch.py
```

---

## Architecture

1. **`code/loader.py`** — Read-only SQLite (`?mode=ro`) and CSV loader. Enforces `reported_on <= as_of` for outcomes, secondary reports, A/B tests, and video segments, and `reported_on <= as_of AND effective_on <= as_of` for `ad_limits`.
2. **`code/constraints.py`** — Extracts allocation-changing constraints (`full_block_only`, `max_funded_ads`, `min_confirmed_outcomes`, `worst_case_bound`, `per_ad_contribution_override`, `reserve_usd`) with strict schema validation and exact `source_quote` substring checking, cached by `sha256(question)`.
3. **`code/metrics.py`** — Deterministic computation of `cost_per_outcome`, `max_confirmed_outcomes`, `net_value`, and secondary metric `%` (`<=` / `>=`). Strictly separates `pending` (`null`), `unavailable` (`null`, e.g., zero denominator), and confirmed `0`. Uses Python `round(x, 2)`.
4. **`code/allocator.py`** — Deterministic Global Greedy allocator across `eligible == 1` scopes:
   - Rejects `pending`, `unavailable`, failing secondary limits, zero-cap scopes, blocked `ad_limits` (`remaining_capacity == 0`), and non-positive `net_value`.
   - Ranks by best primary metric (`net_value / observed spend_usd` for `net_value`, keeping reported `net_value` unchanged) → largest safety margin on secondary limit → largest secondary denominator → `ad_id` → `scope_id`.
   - Spills remaining scope cap into the next passing ad after an `ad_limit`.
   - Enforces `full_block_only` (single indivisible block ranked by `floor((block_usd / spend_usd) * qualifying_outcomes)` desc) and `min_confirmed_outcomes`.
5. **`code/verifier.py`** — Independent pre-write hard-rule checker (eligibility, `meets_limit`, `net_value > 0`, scope caps, active `ad_limits`, non-negative amounts, duplicate keys, exact budget reconciliation).
6. **`code/media_inspector.py`** — Lazy Gemini (`gemini-3.1-flash-lite`) multimodal inspector for `.jpg` images, `.mp4` videos, and newline-separated carousel frame lists (`split_media_paths()` preserves frame order). Enforces native `responseSchema` + local validation, retries once then flags, caches by `sha256(file_bytes)`, and logs real API tokens to `code/cache/usage_log.jsonl`.
7. **`code/creative.py` & `code/evidence.py`** — All facts, costs, dates, and `fits_budget` checks come from code. Creative recommendations cite only cached media observations or `video_segment_metrics` report IDs. Completed A/B tests (`ab_tests.sqlite`, `reported_on <= as_of`) are emitted with `status: "analyzed"`.
8. **`code/evaluation/main.py`** — Fully independent stdlib-only evaluator (zero imports from any agent module, verified by AST unit test). Re-reads all SQLite databases and CSVs directly in `?mode=ro` and writes one verdict per scored `case_id` (`Evidence`, `Reasoning`, `Decision`) to `code/evaluation/evaluation.md`.

---

## Why Allocation Constraints Use the Deterministic Extractor (Not `gemini-3.1-flash-lite`)

We tested live `gemini-3.1-flash-lite` constraint extraction on a 10-case smoke test (with native `responseSchema`, `temperature=0.0`). Although JSON schema validity reached `10/10`, **5 of 10 cases produced semantic false positives** that would have broken allocations:

| Case | False-Positive LLM Output | Actual Meaning in Question |
| --- | --- | --- |
| `case_37` | `min_confirmed_outcomes: 1` | *"Use the **first** paid app order..."* (event definition, not a threshold) |
| `case_46` | `min_confirmed_outcomes: 1` | *"its **first** announcement..."* (event definition, not a threshold) |
| `case_48` | `min_confirmed_outcomes: 1` | *"Count **one** attended demo..."* (event definition, not a threshold) |
| `case_44` | `reserve_usd: 125.0`, `full_block_only: true` | Total `$125` campaign budget misread as money to withhold |
| `case_36` | `full_block_only: true`, `max_funded_ads: 1` | *"one more $125 block"* misread as an indivisible single-block cap |

We therefore kept deterministic extraction for numeric/allocation constraints (verified `37/37` on samples, `10/10` exact `full_block_only` fixes on the 500 scored requests, `0` false positives) and used `gemini-3.1-flash-lite` strictly where multimodal reasoning shines: inspecting the 74 unique images, videos, and carousel frames (`74/74 ok`, `0 failed`, `0 low_confidence`).

*(Also note: `gemini-2.5-flash` and `gemini-2.5-flash-lite` both returned `HTTP 404` on `:generateContent` for this API key, so `gemini-3.1-flash-lite` was used.)*

---

## Verification Summary

| Check | Result |
| --- | --- |
| Strict sample scorer (`code/scorer.py`, 37 samples) | **`37 / 37 (100.00%)`** headline (`allocations` 37/37, `unallocated` 37/37, `budget` 37/37, `metrics` 270/270 rows, `2970/2970` fields) |
| Comparisons key P/R/F1 (37 samples) | **`1.0000 / 0.8889 / 0.9412`** |
| Creative recs key P/R/F1 (37 samples) | **`0.1667 / 0.1429 / 0.1538`** *(see limitation below)* |
| Independent evaluator (`evaluation/main.py`, 500 cases) | **`500 PASS / 0 FAIL`** (`Evidence 500/500`, `Reasoning 500/500`, `Decision 500/500`) |
| Unit tests (`code/tests/test_*.py`) | All passing (includes broken fixtures, future-report leak proof, multi-path carousel test, AST zero-import evaluator test, `min_confirmed_outcomes` filter test) |
| Media coverage (`code/run_media_batch.py`) | **`74 / 74 ok`**, `0 failed`, `0 missing`, `0 low_confidence` |
| Scored agent traces (`code/evaluation/traces.jsonl`) | **`500 / 500`** unique `case_id`s |
| Runtime API cost (final scored run) | **`$0.000000`** (cached free tier) |

## Reproducibility, Cost & Known Limitations

- **Determinism:** With the shipped `code/cache/media_cache.json`, `python3 code/main.py` is 100% deterministic and offline (0 external API calls).
- **Nondeterminism:** Only re-running `code/run_media_batch.py` from scratch invokes `gemini-3.1-flash-lite` (`temperature=0.0`).
- **Known limitations:**
  - **Creative recommendation key P/R (`0.1667 / 0.1429 / 0.1538` on 37 samples):** Strict exact-key matching on `(ad_variant_id, element)` penalizes free-text wording differences (e.g., `delivery copy` vs `visual creative` on `case_33`, `opening shot` vs `video opening` on `case_34`, `second sentence of the copy` vs `visual creative` on `case_636`). Real creative gaps remain on `case_30` (picked `ad_135` instead of `ad_137`) and `case_32` (missed carousel comparison `cup count` on `ad_102`).
  - Free-text conditional trafficking/crop/finance notes inside `ad_limits.reason` (beyond `max_spend_usd`, `remaining_capacity`, and dates), per-ad contribution overrides in prose (`case_36`, `case_44`, etc.), and subjective copy quality are not automatically parsed/scored; `case_189` is explicitly flagged for its mixed pending-audit phrasing (we safely deferred the pending ad and funded the confirmed passing alternative).
