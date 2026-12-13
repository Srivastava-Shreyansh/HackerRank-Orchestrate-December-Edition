#!/usr/bin/env python3
"""
Strict sample scorer for HackerRank Orchestrate December 2026 ("Are the Campaigns Working?").

Headline metric:
  cases_passed = X / N
  overall_score = 0.0 if header fails else round(cases_passed / N, 4)

A case passes ONLY if:
- No duplicate case_id in CSV
- All 5 *_json columns parse as JSON arrays of objects
- Exact match on allocations_json (ad_variant_id, scope_id, round(allocation_usd, 2))
- Exact match on unallocated_budget_usd after round(x, 2)
- Exact match on decision_metrics_json (row set + all primary & secondary fields, exact round(x, 2), strict None vs 0 vs bool)
- Zero hard-rule violations:
  * ineligible scope in allocations or decision_metrics (eligible != 1)
  * scope cap breach (sum(allocs in scope) > max_spend_usd)
  * ad-limit breach (allocation > active ad_limits.max_spend_usd with reported_on <= as_of and effective_on <= as_of)
  * budget mismatch (sum(allocs) + unallocated != budget_usd)
  * null vs 0 error

Field accuracy and row P/R/F1 are reported strictly as DIAGNOSTICS.
"""

from __future__ import annotations

import csv
import json
import os
import sqlite3
import sys
from collections import defaultdict
from typing import Any, Dict, List, Optional, Set, Tuple

EXPECTED_HEADER = [
    "case_id",
    "allocations_json",
    "unallocated_budget_usd",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
    "rationale",
]

JSON_COLUMNS = [
    "allocations_json",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
]

PRIMARY_FIELDS = ("name", "value", "unit", "status")
SECONDARY_FIELDS = ("name", "value", "unit", "status", "operator", "limit", "meets_limit")

UNSCORED_COLUMNS = {
    "creative_recommendations_json": "Key-presence (ad_variant_id, element) P/R/F1 only; prose/reference/timestamp/media grounding checked in Step 7 evaluator.",
    "comparisons_json": "Key-presence (status, comparison_id) P/R/F1 only; finding, varied, held_fixed, decision_rule, cost/deadline feasibility checked in Step 7 evaluator.",
    "evidence_refs_json": "JSON array-of-objects validity only; source_id existence, as_of cutoff, and claim support checked in Step 7 evaluator.",
    "rationale": "Not scored by deterministic scorer (free text); checked in Step 7 evaluator.",
}


def _r2(val: Any) -> Any:
    """Round real numeric values (excluding bool) to 2 decimal places."""
    if isinstance(val, bool) or val is None:
        return val
    if isinstance(val, (int, float)):
        return round(float(val), 2)
    try:
        return round(float(val), 2)
    except (TypeError, ValueError):
        return val


def _strict_eq(a: Any, b: Any, is_numeric: bool = False) -> bool:
    """Strict equality preserving bool vs int and None vs 0."""
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if is_numeric:
        ra, rb = _r2(a), _r2(b)
        if type(ra) is float and type(rb) is float:
            return ra == rb
        return ra == rb
    return a == b


def _parse_json_list(raw: str) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
    if raw is None or raw.strip() == "":
        return None, "empty JSON cell"
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, f"invalid JSON: {exc}"
    if not isinstance(parsed, list):
        return None, f"expected JSON array, got {type(parsed).__name__}"
    for idx, item in enumerate(parsed):
        if not isinstance(item, dict):
            return None, f"element {idx} is {type(item).__name__}, expected object"
    return parsed, None


def _key_for_item(item: Dict[str, Any]) -> Tuple[str, str]:
    ad_id = str(item.get("ad_variant_id", ""))
    scope = item.get("scope")
    scope_id = str(scope.get("scope_id", "")) if isinstance(scope, dict) else ""
    return (ad_id, scope_id)


def _load_csv_by_case(path: str) -> Tuple[List[str], Dict[str, Dict[str, str]], Set[str], List[str]]:
    issues: List[str] = []
    dup_case_ids: Set[str] = set()
    with open(path, mode="r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = list(reader.fieldnames or [])
        by_case: Dict[str, Dict[str, str]] = {}
        for line_no, row in enumerate(reader, start=2):
            cid = row.get("case_id", "")
            if not cid:
                issues.append(f"line {line_no}: blank case_id")
                continue
            if cid in by_case:
                dup_case_ids.add(cid)
                issues.append(f"line {line_no}: duplicate case_id {cid}")
            by_case[cid] = row
    return fieldnames, by_case, dup_case_ids, issues


def _load_scopes(scopes_db_path: str) -> Dict[str, Dict[str, Any]]:
    conn = sqlite3.connect(f"file:{scopes_db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.execute("SELECT scope_id, case_id, eligible, max_spend_usd FROM case_scopes")
        return {row["scope_id"]: dict(row) for row in cur.fetchall()}
    finally:
        conn.close()


def _load_ad_limits(ad_limits_db_path: str) -> Dict[Tuple[str, str], List[Dict[str, Any]]]:
    conn = sqlite3.connect(f"file:{ad_limits_db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.execute(
            "SELECT limit_id, scope_id, ad_id, max_spend_usd, remaining_capacity, effective_on, reported_on, reason "
            "FROM ad_limits ORDER BY reported_on, effective_on, limit_id"
        )
        out: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
        for row in cur.fetchall():
            out[(row["scope_id"], row["ad_id"])].append(dict(row))
        return out
    finally:
        conn.close()


def _active_ad_limit_usd(
    limits_map: Dict[Tuple[str, str], List[Dict[str, Any]]],
    scope_id: str,
    ad_id: str,
    as_of: Optional[str],
) -> Optional[float]:
    """Return latest reported/effective ad_limit max_spend_usd <= as_of for (scope_id, ad_id)."""
    rows = limits_map.get((scope_id, ad_id), [])
    eligible_rows = []
    for r in rows:
        if as_of:
            if r["reported_on"] and r["reported_on"] > as_of:
                continue
            if r["effective_on"] and r["effective_on"] > as_of:
                continue
        if r["max_spend_usd"] is not None:
            eligible_rows.append(r)
    if not eligible_rows:
        return None
    # Latest by (reported_on, effective_on, limit_id)
    best = max(eligible_rows, key=lambda x: (x["reported_on"] or "", x["effective_on"] or "", x["limit_id"] or ""))
    return float(best["max_spend_usd"])


def _prf(tp: int, pred_total: int, gold_total: int) -> Dict[str, Any]:
    precision = (tp / pred_total) if pred_total > 0 else (1.0 if gold_total == 0 else 0.0)
    recall = (tp / gold_total) if gold_total > 0 else (1.0 if pred_total == 0 else 0.0)
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    return {
        "tp": tp,
        "pred_total": pred_total,
        "gold_total": gold_total,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
    }


def score_predictions(
    pred_path: str,
    gold_path: str = "dataset/sample_output.csv",
    requests_path: Optional[str] = "dataset/sample_marketing_requests.csv",
    scopes_db_path: Optional[str] = "dataset/case_scopes.sqlite",
    ad_limits_db_path: Optional[str] = "dataset/ad_limits.sqlite",
) -> Dict[str, Any]:
    pred_header, pred_rows, pred_dup_ids, pred_csv_issues = _load_csv_by_case(pred_path)
    gold_header, gold_rows, gold_dup_ids, gold_csv_issues = _load_csv_by_case(gold_path)

    if gold_csv_issues or gold_dup_ids:
        raise ValueError(f"Gold CSV has structural issues: {gold_csv_issues}")

    req_meta: Dict[str, Dict[str, str]] = {}
    if requests_path and os.path.exists(requests_path):
        _, req_rows, _, _ = _load_csv_by_case(requests_path)
        req_meta = req_rows

    scopes_map: Dict[str, Dict[str, Any]] = {}
    if scopes_db_path and os.path.exists(scopes_db_path):
        scopes_map = _load_scopes(scopes_db_path)

    ad_limits_map: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    if ad_limits_db_path and os.path.exists(ad_limits_db_path):
        ad_limits_map = _load_ad_limits(ad_limits_db_path)

    mismatches_by_cause: Dict[str, List[str]] = defaultdict(list)
    hard_fail_reasons: Dict[str, List[str]] = defaultdict(list)

    header_ok = pred_header == EXPECTED_HEADER
    if not header_ok:
        mismatches_by_cause["bad_header"].append(f"expected={EXPECTED_HEADER} got={pred_header}")
    for iss in pred_csv_issues:
        mismatches_by_cause["csv_structure"].append(iss)
    if len(pred_rows) == 0:
        mismatches_by_cause["empty_output"].append("prediction CSV contains 0 data rows")

    gold_ids = set(gold_rows.keys())
    pred_ids = set(pred_rows.keys())
    extra_case_ids = sorted(pred_ids - gold_ids)
    missing_case_ids = sorted(gold_ids - pred_ids)

    for cid in extra_case_ids:
        mismatches_by_cause["extra_case"].append(cid)
    for cid in sorted(pred_dup_ids):
        mismatches_by_cause["duplicate_case_id"].append(cid)

    # Diagnostic counters
    alloc_tp = 0
    alloc_pred_total = 0
    alloc_gold_total = 0
    alloc_exact_cases = 0
    unalloc_exact_cases = 0
    budget_ok_cases = 0
    budget_checked_cases = 0
    metric_row_tp = 0
    metric_row_pred_total = 0
    metric_row_gold_total = 0
    metric_field_correct = 0
    metric_field_total = 0
    metric_field_breakdown: Dict[str, List[int]] = defaultdict(lambda: [0, 0])
    metric_exact_cases = 0
    comp_tp = 0
    comp_pred_total = 0
    comp_gold_total = 0
    creative_tp = 0
    creative_pred_total = 0
    creative_gold_total = 0
    valid_json_cases = 0

    cases_passed = 0
    per_case_score: Dict[str, int] = {}

    for cid in sorted(gold_ids):
        gold = gold_rows[cid]
        req = req_meta.get(cid, {})
        budget_val = float(req["budget_usd"]) if req.get("budget_usd") not in (None, "") else None
        as_of = req.get("as_of")

        g_alloc_list, g_alloc_err = _parse_json_list(gold["allocations_json"])
        g_metric_list, g_metric_err = _parse_json_list(gold["decision_metrics_json"])
        g_creative_list, _ = _parse_json_list(gold["creative_recommendations_json"])
        g_comp_list, _ = _parse_json_list(gold["comparisons_json"])
        if g_alloc_err or g_metric_err:
            raise ValueError(f"Invalid gold JSON in {cid}: {g_alloc_err or g_metric_err}")

        g_alloc_map = {_key_for_item(x): x.get("allocation_usd") for x in g_alloc_list}
        g_metric_map = {_key_for_item(x): x for x in g_metric_list}
        g_comp_keys = {(str(x.get("status", "")), str(x.get("comparison_id"))) for x in (g_comp_list or [])}
        g_creative_keys = {(str(x.get("ad_variant_id")), str(x.get("element", ""))) for x in (g_creative_list or [])}

        alloc_gold_total += len(g_alloc_map)
        metric_row_gold_total += len(g_metric_map)
        comp_gold_total += len(g_comp_keys)
        creative_gold_total += len(g_creative_keys)

        g_fields_per_row = len(PRIMARY_FIELDS) + len(SECONDARY_FIELDS)

        if cid not in pred_rows:
            mismatches_by_cause["missing_case"].append(cid)
            hard_fail_reasons[cid].append("missing_case")
            metric_field_total += len(g_metric_map) * g_fields_per_row
            for f in PRIMARY_FIELDS:
                metric_field_breakdown[f"primary.{f}"][1] += len(g_metric_map)
            for f in SECONDARY_FIELDS:
                metric_field_breakdown[f"secondary.{f}"][1] += len(g_metric_map)
            if budget_val is not None:
                budget_checked_cases += 1
            per_case_score[cid] = 0
            continue

        pred = pred_rows[cid]
        case_hard_fail = False

        if cid in pred_dup_ids:
            case_hard_fail = True
            hard_fail_reasons[cid].append("duplicate_case_id")

        # Validate all JSON columns
        case_json_ok = True
        parsed_pred: Dict[str, List[Dict[str, Any]]] = {}
        for col in JSON_COLUMNS:
            plist, perr = _parse_json_list(pred.get(col, ""))
            if perr is not None:
                case_json_ok = False
                case_hard_fail = True
                mismatches_by_cause["invalid_json"].append(f"{cid}.{col}: {perr}")
                hard_fail_reasons[cid].append(f"invalid_json:{col}")
                parsed_pred[col] = []
            else:
                parsed_pred[col] = plist or []
        if case_json_ok:
            valid_json_cases += 1

        # 1. allocations_json + hard rules (eligibility, scope cap, ad limit)
        p_alloc_list = parsed_pred["allocations_json"]
        p_alloc_map: Dict[Tuple[str, str], Any] = {}
        dup_alloc = False
        scope_spend_totals: Dict[str, float] = defaultdict(float)

        for item in p_alloc_list:
            k = _key_for_item(item)
            ad_id, scope_id = k
            amt = _r2(item.get("allocation_usd"))
            if k in p_alloc_map:
                dup_alloc = True
                case_hard_fail = True
                mismatches_by_cause["duplicate_alloc_key"].append(f"{cid}:{k}")
                hard_fail_reasons[cid].append(f"duplicate_alloc_key:{k}")
            p_alloc_map[k] = item.get("allocation_usd")

            if isinstance(amt, float):
                scope_spend_totals[scope_id] += amt
                if amt < 0:
                    case_hard_fail = True
                    mismatches_by_cause["negative_alloc"].append(f"{cid}:{k} got={amt}")
                    hard_fail_reasons[cid].append(f"negative_alloc:{k}")

            # Eligibility check on allocated scope
            if scopes_map:
                sc = scopes_map.get(scope_id)
                if not sc or sc.get("eligible") != 1:
                    case_hard_fail = True
                    mismatches_by_cause["ineligible_scope_alloc"].append(
                        f"{cid}:{k} eligible={sc.get('eligible') if sc else 'UNKNOWN'}"
                    )
                    hard_fail_reasons[cid].append(f"ineligible_scope_alloc:{scope_id}")

            # Ad-limit check
            if ad_limits_map and isinstance(amt, float):
                lim_usd = _active_ad_limit_usd(ad_limits_map, scope_id, ad_id, as_of)
                if lim_usd is not None and amt > round(lim_usd, 2):
                    case_hard_fail = True
                    mismatches_by_cause["ad_limit_breach"].append(
                        f"{cid}:{k} alloc={amt} > ad_limit={round(lim_usd, 2)}"
                    )
                    hard_fail_reasons[cid].append(f"ad_limit_breach:{k}")

        # Scope cap check
        if scopes_map:
            for scope_id, spent in scope_spend_totals.items():
                sc = scopes_map.get(scope_id)
                if sc and sc.get("max_spend_usd") is not None:
                    cap = round(float(sc["max_spend_usd"]), 2)
                    if round(spent, 2) > cap:
                        case_hard_fail = True
                        mismatches_by_cause["scope_cap_breach"].append(
                            f"{cid}:{scope_id} spent={round(spent, 2)} > cap={cap}"
                        )
                        hard_fail_reasons[cid].append(f"scope_cap_breach:{scope_id}")

        alloc_pred_total += len(p_alloc_list)
        case_alloc_ok = not dup_alloc and len(p_alloc_list) == len(g_alloc_map)

        for k, g_amt in g_alloc_map.items():
            if k not in p_alloc_map:
                case_alloc_ok = False
                mismatches_by_cause["missing_alloc"].append(f"{cid}:{k} expected={g_amt}")
            else:
                alloc_tp += 1
                if not _strict_eq(p_alloc_map[k], g_amt, is_numeric=True):
                    case_alloc_ok = False
                    mismatches_by_cause["wrong_alloc_amount"].append(
                        f"{cid}:{k} expected={_r2(g_amt)} got={_r2(p_alloc_map[k])}"
                    )
        for k in p_alloc_map:
            if k not in g_alloc_map:
                case_alloc_ok = False
                mismatches_by_cause["extra_alloc"].append(f"{cid}:{k} got={p_alloc_map[k]}")
        if case_alloc_ok:
            alloc_exact_cases += 1

        # 2. unallocated_budget_usd & budget reconciliation
        g_unalloc = _r2(gold["unallocated_budget_usd"])
        p_unalloc_raw = pred.get("unallocated_budget_usd")
        p_unalloc = _r2(p_unalloc_raw)
        unalloc_ok = isinstance(p_unalloc, float) and _strict_eq(p_unalloc, g_unalloc, is_numeric=True)
        if unalloc_ok:
            unalloc_exact_cases += 1
        else:
            mismatches_by_cause["wrong_unallocated"].append(f"{cid}: expected={g_unalloc} got={p_unalloc_raw}")

        if budget_val is not None:
            budget_checked_cases += 1
            alloc_sum = 0.0
            alloc_numeric_ok = True
            for item in p_alloc_list:
                amt = _r2(item.get("allocation_usd"))
                if not isinstance(amt, float):
                    alloc_numeric_ok = False
                else:
                    alloc_sum += amt
            if alloc_numeric_ok and isinstance(p_unalloc, float):
                total = round(alloc_sum + p_unalloc, 2)
                b_exp = round(budget_val, 2)
                if total == b_exp:
                    budget_ok_cases += 1
                else:
                    case_hard_fail = True
                    mismatches_by_cause["budget_mismatch"].append(
                        f"{cid}: allocs({round(alloc_sum,2)})+unalloc({p_unalloc})={total} != budget({b_exp})"
                    )
                    hard_fail_reasons[cid].append("budget_mismatch")
            else:
                case_hard_fail = True
                mismatches_by_cause["budget_mismatch"].append(f"{cid}: non-numeric allocation or unallocated value")
                hard_fail_reasons[cid].append("budget_mismatch")

        # 3. decision_metrics_json
        p_metric_list = parsed_pred["decision_metrics_json"]
        p_metric_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
        dup_metric = False
        for item in p_metric_list:
            k = _key_for_item(item)
            if k in p_metric_map:
                dup_metric = True
                case_hard_fail = True
                mismatches_by_cause["duplicate_metric_key"].append(f"{cid}:{k}")
                hard_fail_reasons[cid].append(f"duplicate_metric_key:{k}")
            p_metric_map[k] = item
            if scopes_map:
                sc = scopes_map.get(k[1])
                if not sc or sc.get("eligible") != 1:
                    case_hard_fail = True
                    mismatches_by_cause["ineligible_scope_metric"].append(
                        f"{cid}:{k} eligible={sc.get('eligible') if sc else 'UNKNOWN'}"
                    )
                    hard_fail_reasons[cid].append(f"ineligible_scope_metric:{k[1]}")

        metric_row_pred_total += len(p_metric_list)
        case_metric_ok = not dup_metric and len(p_metric_list) == len(g_metric_map)

        for k, g_row in g_metric_map.items():
            g_prim = g_row.get("primary") or {}
            g_sec = g_row.get("secondary") or {}
            if k not in p_metric_map:
                case_metric_ok = False
                mismatches_by_cause["missing_metric_row"].append(f"{cid}:{k}")
                for f in PRIMARY_FIELDS:
                    metric_field_total += 1
                    metric_field_breakdown[f"primary.{f}"][1] += 1
                for f in SECONDARY_FIELDS:
                    metric_field_total += 1
                    metric_field_breakdown[f"secondary.{f}"][1] += 1
                continue

            metric_row_tp += 1
            p_row = p_metric_map[k]
            p_prim = p_row.get("primary") or {}
            p_sec = p_row.get("secondary") or {}

            for f in PRIMARY_FIELDS:
                metric_field_total += 1
                metric_field_breakdown[f"primary.{f}"][1] += 1
                gv, pv = g_prim.get(f), p_prim.get(f)
                if _strict_eq(pv, gv, is_numeric=(f == "value")):
                    metric_field_correct += 1
                    metric_field_breakdown[f"primary.{f}"][0] += 1
                else:
                    case_metric_ok = False
                    if {gv, pv} in ({None, 0}, {None, 0.0}):
                        cause = "null_vs_zero_mismatch"
                        case_hard_fail = True
                        hard_fail_reasons[cid].append(f"null_vs_zero:{k}.primary.{f}")
                    else:
                        cause = "wrong_metric_field"
                    mismatches_by_cause[cause].append(f"{cid}:{k}.primary.{f} expected={gv!r} got={pv!r}")

            for f in SECONDARY_FIELDS:
                metric_field_total += 1
                metric_field_breakdown[f"secondary.{f}"][1] += 1
                gv, pv = g_sec.get(f), p_sec.get(f)
                if _strict_eq(pv, gv, is_numeric=(f in ("value", "limit"))):
                    metric_field_correct += 1
                    metric_field_breakdown[f"secondary.{f}"][0] += 1
                else:
                    case_metric_ok = False
                    if {gv, pv} in ({None, 0}, {None, 0.0}):
                        cause = "null_vs_zero_mismatch"
                        case_hard_fail = True
                        hard_fail_reasons[cid].append(f"null_vs_zero:{k}.secondary.{f}")
                    elif f == "meets_limit":
                        cause = "flipped_meets_limit"
                    else:
                        cause = "wrong_metric_field"
                    mismatches_by_cause[cause].append(f"{cid}:{k}.secondary.{f} expected={gv!r} got={pv!r}")

        for k in p_metric_map:
            if k not in g_metric_map:
                case_metric_ok = False
                mismatches_by_cause["extra_metric_row"].append(f"{cid}:{k}")

        if case_metric_ok:
            metric_exact_cases += 1

        # Diagnostic-only auxiliary checks
        p_comp_keys = {(str(x.get("status", "")), str(x.get("comparison_id"))) for x in parsed_pred["comparisons_json"]}
        comp_pred_total += len(p_comp_keys)
        comp_tp += len(p_comp_keys & g_comp_keys)
        if p_comp_keys != g_comp_keys:
            mismatches_by_cause["comparison_mismatch"].append(
                f"{cid}: expected={sorted(g_comp_keys)} got={sorted(p_comp_keys)}"
            )

        p_creative_keys = {(str(x.get("ad_variant_id")), str(x.get("element", ""))) for x in parsed_pred["creative_recommendations_json"]}
        creative_pred_total += len(p_creative_keys)
        creative_tp += len(p_creative_keys & g_creative_keys)
        if p_creative_keys != g_creative_keys:
            mismatches_by_cause["creative_mismatch"].append(
                f"{cid}: expected={sorted(g_creative_keys)} got={sorted(p_creative_keys)}"
            )

        passed = header_ok and not case_hard_fail and case_alloc_ok and unalloc_ok and case_metric_ok
        per_case_score[cid] = 1 if passed else 0
        if passed:
            cases_passed += 1

    total_cases = len(gold_ids)
    alloc_prf = _prf(alloc_tp, alloc_pred_total, alloc_gold_total)
    metric_row_prf = _prf(metric_row_tp, metric_row_pred_total, metric_row_gold_total)
    comp_prf = _prf(comp_tp, comp_pred_total, comp_gold_total)
    creative_prf = _prf(creative_tp, creative_pred_total, creative_gold_total)
    field_acc = (metric_field_correct / metric_field_total) if metric_field_total else 0.0

    # HEADLINE score: exact strict pass rate (binary per case)
    overall_score = round(cases_passed / total_cases, 4) if (header_ok and total_cases > 0) else 0.0

    # DIAGNOSTIC weighted score (for debugging progress only, never headline)
    alloc_exact_rate = (alloc_exact_cases / total_cases) if total_cases else 0.0
    unalloc_exact_rate = (unalloc_exact_cases / total_cases) if total_cases else 0.0
    budget_ok_rate = (budget_ok_cases / budget_checked_cases) if budget_checked_cases else 0.0
    diagnostic_score = round(
        (
            0.25 * alloc_exact_rate
            + 0.15 * alloc_prf["f1"]
            + 0.15 * unalloc_exact_rate
            + 0.10 * budget_ok_rate
            + 0.15 * metric_row_prf["f1"]
            + 0.20 * field_acc
        ),
        4,
    ) if header_ok else 0.0

    return {
        "header_ok": header_ok,
        "gold_cases": total_cases,
        "pred_cases": len(pred_ids),
        "missing_cases": missing_case_ids,
        "extra_cases": extra_case_ids,
        "duplicate_case_ids": sorted(pred_dup_ids),
        "valid_json_cases": valid_json_cases,
        "cases_passed": cases_passed,
        "overall_score": overall_score,
        "per_case_score": per_case_score,
        "hard_fail_reasons": dict(hard_fail_reasons),
        "diagnostics": {
            "diagnostic_score": diagnostic_score,
            "allocations_exact_cases": alloc_exact_cases,
            "allocations_row_prf": alloc_prf,
            "unallocated_exact_cases": unalloc_exact_cases,
            "budget_reconciled_cases": f"{budget_ok_cases}/{budget_checked_cases}",
            "metrics_exact_cases": metric_exact_cases,
            "metrics_row_prf": metric_row_prf,
            "field_accuracy": round(field_acc, 4),
            "field_correct": metric_field_correct,
            "field_total": metric_field_total,
            "per_field": {
                k: {"correct": v[0], "total": v[1], "accuracy": round(v[0] / v[1], 4) if v[1] else 0.0}
                for k, v in sorted(metric_field_breakdown.items())
            },
            "comparisons_prf": comp_prf,
            "creative_recs_prf": creative_prf,
        },
        "unscored_columns": UNSCORED_COLUMNS,
        "mismatch_counts": {k: len(v) for k, v in sorted(mismatches_by_cause.items())},
        "mismatches": dict(mismatches_by_cause),
    }


def format_report(res: Dict[str, Any], max_examples_per_cause: int = 5) -> str:
    d = res["diagnostics"]
    lines = [
        "=" * 72,
        "STRICT SAMPLE SCORER REPORT",
        "=" * 72,
        f"HEADLINE cases_passed     : {res['cases_passed']} / {res['gold_cases']} ({res['overall_score']*100:.2f}%)",
        f"Header exact match        : {res['header_ok']}",
        f"Cases (pred / gold)       : {res['pred_cases']} / {res['gold_cases']} (missing={len(res['missing_cases'])}, extra={len(res['extra_cases'])}, dup={len(res['duplicate_case_ids'])})",
        f"Valid JSON cases          : {res['valid_json_cases']} / {res['gold_cases']}",
        "-" * 72,
        "DIAGNOSTICS ONLY (not headline):",
        f"  allocations exact cases : {d['allocations_exact_cases']} / {res['gold_cases']} (P/R/F1={d['allocations_row_prf']['precision']:.4f}/{d['allocations_row_prf']['recall']:.4f}/{d['allocations_row_prf']['f1']:.4f})",
        f"  unallocated exact cases : {d['unallocated_exact_cases']} / {res['gold_cases']}",
        f"  budget reconciled       : {d['budget_reconciled_cases']}",
        f"  metrics exact cases     : {d['metrics_exact_cases']} / {res['gold_cases']} (P/R/F1={d['metrics_row_prf']['precision']:.4f}/{d['metrics_row_prf']['recall']:.4f}/{d['metrics_row_prf']['f1']:.4f})",
        f"  field accuracy (diag)   : {d['field_correct']}/{d['field_total']} ({d['field_accuracy']*100:.2f}%)",
        f"  diagnostic_score        : {d['diagnostic_score']:.4f}",
        f"  comparisons key P/R/F1  : {d['comparisons_prf']['precision']:.4f}/{d['comparisons_prf']['recall']:.4f}/{d['comparisons_prf']['f1']:.4f}",
        f"  creative key P/R/F1     : {d['creative_recs_prf']['precision']:.4f}/{d['creative_recs_prf']['recall']:.4f}/{d['creative_recs_prf']['f1']:.4f}",
    ]
    if res["mismatch_counts"]:
        lines.append("-" * 72)
        lines.append("MISMATCHES BY CAUSE:")
        for cause, cnt in sorted(res["mismatch_counts"].items()):
            lines.append(f"  {cause}: {cnt}")
            for ex in res["mismatches"][cause][:max_examples_per_cause]:
                lines.append(f"    - {ex}")
    lines.append("=" * 72)
    return "\n".join(lines)


if __name__ == "__main__":
    pred = sys.argv[1] if len(sys.argv) > 1 else "dataset/sample_output.csv"
    result = score_predictions(pred)
    print(format_report(result))
