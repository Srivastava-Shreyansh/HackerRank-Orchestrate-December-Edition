#!/usr/bin/env python3
"""
Independent Evaluator for HackerRank Orchestrate December 2026 ("Are the Campaigns Working?").

CRITICAL DESIGN RULE:
- This evaluator is 100% self-contained using Python stdlib ONLY.
- It reads dataset/ CSVs and SQLite databases directly in read-only mode (?mode=ro).
- It MUST NOT import loader, metrics, allocator, verifier, constraints, creative, evidence, or media_inspector.
- It emits one verdict per scored case_id (Evidence, Reasoning, Decision) to evaluation.md.
- Failures are reported honestly without mutating or tuning around agent mistakes.
"""

from __future__ import annotations

import csv
import json
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict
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

FULL_BLOCK_RE = re.compile(
    r"(book at most one complete block[^.]*\.|no partial blocks\.|book just one [^.]*block[^.]*\.)",
    re.IGNORECASE,
)
MIN_OUT_RE = re.compile(
    r"(require at least (\d+) confirmed outcomes[^.]*\.|at least (\d+) qualifying outcomes[^.]*\.)",
    re.IGNORECASE,
)


def _ro_rows(db_path: str, table: str) -> List[Dict[str, Any]]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(f'SELECT * FROM "{table}"').fetchall()]
    finally:
        conn.close()


def _r2(v: Any) -> Any:
    if v is None or isinstance(v, bool):
        return v
    return round(float(v), 2)


def _strict_eq(a: Any, b: Any, numeric: bool = False) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if numeric:
        return _r2(a) == _r2(b)
    return a == b


class IndependentWorld:
    def __init__(self, dataset_dir: str = "dataset") -> None:
        self.scopes_by_id: Dict[str, Dict[str, Any]] = {}
        self.scopes_by_case: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for r in _ro_rows(os.path.join(dataset_dir, "case_scopes.sqlite"), "case_scopes"):
            self.scopes_by_id[r["scope_id"]] = r
            self.scopes_by_case[r["case_id"]].append(r)

        self.deliv_by_id: Dict[str, Dict[str, Any]] = {}
        self.deliv_by_scope: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for r in _ro_rows(os.path.join(dataset_dir, "delivery_report.sqlite"), "delivery_report"):
            self.deliv_by_id[r["delivery_id"]] = r
            self.deliv_by_scope[r["scope_id"]].append(r)

        self.ads_by_id: Dict[str, Dict[str, Any]] = {
            r["ad_id"]: r for r in _ro_rows(os.path.join(dataset_dir, "ads.sqlite"), "ads")
        }

        self.outcomes_by_deliv: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        self.outcomes_by_id: Dict[str, Dict[str, Any]] = {}
        for r in _ro_rows(os.path.join(dataset_dir, "outcome_reports.sqlite"), "outcome_reports"):
            self.outcomes_by_deliv[r["delivery_id"]].append(r)
            self.outcomes_by_id[r["report_id"]] = r

        self.secondary_by_deliv: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        self.secondary_by_id: Dict[str, Dict[str, Any]] = {}
        for r in _ro_rows(os.path.join(dataset_dir, "secondary_reports.sqlite"), "secondary_reports"):
            self.secondary_by_deliv[r["delivery_id"]].append(r)
            self.secondary_by_id[r["report_id"]] = r

        self.limits_by_key: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
        self.limits_by_id: Dict[str, Dict[str, Any]] = {}
        for r in _ro_rows(os.path.join(dataset_dir, "ad_limits.sqlite"), "ad_limits"):
            self.limits_by_key[(r["scope_id"], r["ad_id"])].append(r)
            self.limits_by_id[r["limit_id"]] = r

        self.ab_by_comp: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for r in _ro_rows(os.path.join(dataset_dir, "ab_tests.sqlite"), "ab_tests"):
            self.ab_by_comp[r["comparison_id"]].append(r)

        self.vid_by_id: Dict[str, Dict[str, Any]] = {
            r["segment_report_id"]: r
            for r in _ro_rows(os.path.join(dataset_dir, "video_segment_metrics.sqlite"), "video_segment_metrics")
        }

    def active_limit(self, scope_id: str, ad_id: str, as_of: str) -> Optional[Dict[str, Any]]:
        rows = [
            r for r in self.limits_by_key.get((scope_id, ad_id), [])
            if (r["reported_on"] and str(r["reported_on"]) <= as_of)
            and (not r["effective_on"] or str(r["effective_on"]) <= as_of)
            and r["max_spend_usd"] is not None
        ]
        if not rows:
            return None
        return max(rows, key=lambda r: (str(r["reported_on"]), str(r["effective_on"] or ""), str(r["limit_id"])))

    def recompute_metrics(self, req: Dict[str, str]) -> Dict[Tuple[str, str], Dict[str, Any]]:
        cid = req["case_id"]
        as_of = req["as_of"]
        obj = req["objective"]
        ev = req["success_event"]
        sec_m = req["secondary_metric"]
        sec_op = req["secondary_operator"]
        sec_lim = float(req["secondary_limit_pct"])
        ov = float(req["outcome_value_usd"]) if req.get("outcome_value_usd") not in (None, "") else None
        inc = float(req["incentive_cost_usd"]) if req.get("incentive_cost_usd") not in (None, "") else 0.0

        out: Dict[Tuple[str, str], Dict[str, Any]] = {}
        elig_scopes = [s for s in self.scopes_by_case.get(cid, []) if s.get("eligible") == 1]

        for sc in elig_scopes:
            sid = sc["scope_id"]
            by_ad: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
            for d in self.deliv_by_scope.get(sid, []):
                by_ad[d["ad_id"]].append(d)

            for aid, delivs in by_ad.items():
                spend = sum(float(d["spend_usd"]) for d in delivs)
                q_sum = 0
                out_st = "confirmed"
                sn_sum = 0
                sd_sum = 0
                sec_st = "confirmed"

                for d in delivs:
                    did = d["delivery_id"]
                    oc = [
                        r for r in self.outcomes_by_deliv.get(did, [])
                        if r.get("event") == ev and r.get("reported_on") and str(r["reported_on"]) <= as_of
                    ]
                    if not oc:
                        if out_st != "pending":
                            out_st = "unavailable"
                    else:
                        best = max(oc, key=lambda r: (str(r["reported_on"]), str(r["report_id"])))
                        if best["count"] is None or (best.get("settles_on") and str(best["settles_on"]) > as_of):
                            out_st = "pending"
                        else:
                            q_sum += int(best["count"])

                    sc_rows = [
                        r for r in self.secondary_by_deliv.get(did, [])
                        if r.get("metric") == sec_m and r.get("reported_on") and str(r["reported_on"]) <= as_of
                    ]
                    if not sc_rows:
                        if sec_st != "pending":
                            sec_st = "unavailable"
                    else:
                        best_s = max(sc_rows, key=lambda r: (str(r["reported_on"]), str(r["report_id"])))
                        if (
                            best_s["numerator"] is None
                            or best_s["denominator"] is None
                            or (best_s.get("settles_on") and str(best_s["settles_on"]) > as_of)
                        ):
                            sec_st = "pending"
                        elif int(best_s["denominator"]) <= 0:
                            if sec_st != "pending":
                                sec_st = "unavailable"
                        else:
                            sn_sum += int(best_s["numerator"])
                            sd_sum += int(best_s["denominator"])

                q_out = q_sum if out_st == "confirmed" else None
                if obj == "cost_per_outcome":
                    pv = round(spend / q_out, 2) if (out_st == "confirmed" and q_out and q_out > 0) else None
                    pst = "unavailable" if (out_st == "confirmed" and q_out == 0) else out_st
                elif obj == "max_confirmed_outcomes":
                    pv = q_out if out_st == "confirmed" else None
                    pst = out_st
                elif obj == "net_value":
                    if out_st == "confirmed" and q_out is not None and ov is not None:
                        pv = round(q_out * (ov - inc) - spend, 2)
                        pst = "confirmed"
                    else:
                        pv = None
                        pst = out_st if ov is not None else "unavailable"
                else:
                    pv, pst = None, "unavailable"

                if sec_st == "confirmed" and sd_sum > 0:
                    raw_pct = (100.0 * sn_sum) / sd_sum
                    sv = round(raw_pct, 2)
                    meets = (raw_pct <= sec_lim) if sec_op == "<=" else (raw_pct >= sec_lim)
                else:
                    sv, meets = None, None
                    if sec_st == "confirmed":
                        sec_st = "unavailable"

                out[(aid, sid)] = {
                    "primary_value": pv,
                    "primary_status": pst,
                    "secondary_value": sv,
                    "secondary_status": sec_st,
                    "meets_limit": meets,
                    "qualifying_outcomes": q_out,
                    "spend_usd": round(spend, 2),
                }
        return out


def evaluate_case(world: IndependentWorld, req: Dict[str, str], row: Optional[Dict[str, str]]) -> Dict[str, Any]:
    cid = req["case_id"]
    as_of = req["as_of"]
    budget = round(float(req["budget_usd"]), 2)
    q = req["question"]

    ev_errs: List[str] = []
    rs_errs: List[str] = []
    dc_errs: List[str] = []

    if row is None:
        return {
            "case_id": cid,
            "evidence": "FAIL",
            "reasoning": "FAIL",
            "decision": "FAIL",
            "overall": "FAIL",
            "notes": "missing prediction row",
        }

    # Parse JSON columns safely
    parsed: Dict[str, List[Dict[str, Any]]] = {}
    for col in (
        "allocations_json",
        "decision_metrics_json",
        "creative_recommendations_json",
        "comparisons_json",
        "evidence_refs_json",
    ):
        try:
            val = json.loads(row.get(col, ""))
            if not isinstance(val, list):
                raise ValueError(f"{col} is not a JSON array")
            parsed[col] = val
        except Exception as exc:
            rs_errs.append(f"bad_json({col}): {exc}")
            parsed[col] = []

    # 1. EVIDENCE checks (source_id existence + reported_on <= as_of)
    refs = parsed["evidence_refs_json"]
    if not refs:
        ev_errs.append("empty evidence_refs_json")
    for ref in refs:
        sid = str(ref.get("source_id", ""))
        if sid == cid:
            continue
        if sid in world.scopes_by_id:
            if world.scopes_by_id[sid]["case_id"] != cid:
                ev_errs.append(f"foreign scope cited: {sid}")
            continue
        if sid in world.deliv_by_id:
            continue
        if sid in world.ads_by_id:
            continue
        if sid in world.outcomes_by_id:
            rep = world.outcomes_by_id[sid]
            if rep.get("reported_on") and str(rep["reported_on"]) > as_of:
                ev_errs.append(f"future outcome cited: {sid} reported_on={rep['reported_on']} > {as_of}")
            continue
        if sid in world.secondary_by_id:
            rep = world.secondary_by_id[sid]
            if rep.get("reported_on") and str(rep["reported_on"]) > as_of:
                ev_errs.append(f"future secondary cited: {sid} reported_on={rep['reported_on']} > {as_of}")
            continue
        if sid in world.limits_by_id:
            rep = world.limits_by_id[sid]
            if rep.get("reported_on") and str(rep["reported_on"]) > as_of:
                ev_errs.append(f"future ad_limit cited: {sid} reported_on={rep['reported_on']} > {as_of}")
            continue
        if sid in world.ab_by_comp:
            if any(str(x.get("reported_on") or "") > as_of for x in world.ab_by_comp[sid]):
                ev_errs.append(f"future ab_test cited: {sid}")
            continue
        if sid in world.vid_by_id:
            rep = world.vid_by_id[sid]
            if rep.get("reported_on") and str(rep["reported_on"]) > as_of:
                ev_errs.append(f"future video_segment cited: {sid}")
            continue
        ev_errs.append(f"unknown source_id: {sid}")

    # 2. REASONING checks (recompute metrics from raw DBs + proposed test arithmetic)
    truth = world.recompute_metrics(req)
    pred_metrics: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for m in parsed["decision_metrics_json"]:
        k = (str(m.get("ad_variant_id", "")), str((m.get("scope") or {}).get("scope_id", "")))
        pred_metrics[k] = m
        sc = world.scopes_by_id.get(k[1])
        if not sc or sc.get("eligible") != 1 or sc.get("case_id") != cid:
            dc_errs.append(f"ineligible_metric_scope:{k[1]}")

    for k, tr in truth.items():
        if k not in pred_metrics:
            rs_errs.append(f"missing_metric_row:{k}")
            continue
        pm = pred_metrics[k]
        p_prim = pm.get("primary") or {}
        p_sec = pm.get("secondary") or {}
        if not _strict_eq(p_prim.get("value"), tr["primary_value"], numeric=True):
            rs_errs.append(f"primary_value_mismatch:{k} exp={tr['primary_value']!r} got={p_prim.get('value')!r}")
        if p_prim.get("status") != tr["primary_status"]:
            rs_errs.append(f"primary_status_mismatch:{k} exp={tr['primary_status']!r} got={p_prim.get('status')!r}")
        if not _strict_eq(p_sec.get("value"), tr["secondary_value"], numeric=True):
            rs_errs.append(f"secondary_value_mismatch:{k} exp={tr['secondary_value']!r} got={p_sec.get('value')!r}")
        if p_sec.get("status") != tr["secondary_status"]:
            rs_errs.append(f"secondary_status_mismatch:{k} exp={tr['secondary_status']!r} got={p_sec.get('status')!r}")
        if not _strict_eq(p_sec.get("meets_limit"), tr["meets_limit"]):
            rs_errs.append(f"meets_limit_mismatch:{k} exp={tr['meets_limit']!r} got={p_sec.get('meets_limit')!r}")

    for k in pred_metrics:
        if k not in truth:
            rs_errs.append(f"extra_metric_row:{k}")

    # Check completed ab_tests reported_on <= as_of & proposed-test budget arithmetic
    for comp in parsed["comparisons_json"]:
        if comp.get("status") == "analyzed":
            comp_id = comp.get("comparison_id")
            if comp_id not in world.ab_by_comp:
                rs_errs.append(f"unknown_ab_test:{comp_id}")
            elif any(str(x.get("reported_on") or "") > as_of for x in world.ab_by_comp[comp_id]):
                rs_errs.append(f"future_ab_test:{comp_id}")
        elif comp.get("status") == "proposed":
            if "estimated_cost_usd" in comp and "available_for_test_usd" in comp and "fits_budget" in comp:
                exp_fit = float(comp["estimated_cost_usd"]) <= float(comp["available_for_test_usd"])
                if comp["fits_budget"] is not exp_fit:
                    rs_errs.append(f"proposed_test_fits_budget_wrong:{comp['fits_budget']}!={exp_fit}")

    # 3. DECISION checks (eligibility, caps, ad_limits, secondary limit, budget, question constraints)
    try:
        unalloc = round(float(row.get("unallocated_budget_usd", "")), 2)
    except Exception:
        unalloc = -1.0
        dc_errs.append("invalid unallocated_budget_usd")

    if unalloc < 0:
        dc_errs.append(f"negative_unallocated:{unalloc}")

    allocs = parsed["allocations_json"]
    scope_totals: Dict[str, float] = defaultdict(float)
    total_alloc = 0.0
    seen_alloc: Set[Tuple[str, str]] = set()

    for a in allocs:
        aid = str(a.get("ad_variant_id", ""))
        sid = str((a.get("scope") or {}).get("scope_id", ""))
        amt = round(float(a.get("allocation_usd", 0.0)), 2)
        if (aid, sid) in seen_alloc:
            dc_errs.append(f"duplicate_alloc:{(aid, sid)}")
        seen_alloc.add((aid, sid))
        if amt < 0:
            dc_errs.append(f"negative_alloc:{(aid, sid)}={amt}")
        total_alloc += amt
        scope_totals[sid] += amt

        sc = world.scopes_by_id.get(sid)
        if not sc or sc.get("eligible") != 1 or sc.get("case_id") != cid:
            dc_errs.append(f"ineligible_alloc_scope:{sid}")

        lim = world.active_limit(sid, aid, as_of)
        if lim is not None:
            if lim.get("remaining_capacity") == 0:
                dc_errs.append(f"blocked_remaining_capacity:{(aid, sid)}")
            if amt > round(float(lim["max_spend_usd"]), 2):
                dc_errs.append(f"ad_limit_breach:{(aid, sid)} {amt}>{lim['max_spend_usd']}")

        tr = truth.get((aid, sid))
        if tr is None:
            dc_errs.append(f"unverified_funded_ad:{(aid, sid)}")
        else:
            if tr["primary_status"] != "confirmed":
                dc_errs.append(f"funded_non_confirmed_primary:{(aid, sid)}")
            if tr["secondary_status"] != "confirmed" or tr["meets_limit"] is not True:
                dc_errs.append(f"funded_failing_or_pending_secondary:{(aid, sid)}")
            if req["objective"] == "net_value" and (tr["primary_value"] is None or tr["primary_value"] <= 0):
                dc_errs.append(f"funded_non_positive_net_value:{(aid, sid)}")

    for sid, spent in scope_totals.items():
        sc = world.scopes_by_id.get(sid)
        if sc and sc.get("max_spend_usd") is not None and round(spent, 2) > round(float(sc["max_spend_usd"]), 2):
            dc_errs.append(f"scope_cap_breach:{sid} {round(spent,2)}>{sc['max_spend_usd']}")

    if round(total_alloc + unalloc, 2) != budget:
        dc_errs.append(f"budget_mismatch:{round(total_alloc + unalloc, 2)}!={budget}")

    # Question-level constraints checked independently
    if FULL_BLOCK_RE.search(q):
        if len(allocs) > 1:
            dc_errs.append(f"full_block_only_violation:funded {len(allocs)} ads (max 1)")
        elif len(allocs) == 1:
            a = allocs[0]
            lim = world.active_limit(str(a["scope"]["scope_id"]), str(a["ad_variant_id"]), as_of)
            if lim is None or round(float(a["allocation_usd"]), 2) != round(float(lim["max_spend_usd"]), 2):
                dc_errs.append(f"full_block_partial_fill:{a}")

    m_min = MIN_OUT_RE.search(q)
    if m_min:
        n_req = int(m_min.group(2) or m_min.group(3))
        for a in allocs:
            tr = truth.get((str(a["ad_variant_id"]), str(a["scope"]["scope_id"])))
            if tr and (tr["qualifying_outcomes"] is None or tr["qualifying_outcomes"] < n_req):
                dc_errs.append(f"min_outcomes_violation:{a} < {n_req}")

    ev_v = "PASS" if not ev_errs else "FAIL"
    rs_v = "PASS" if not rs_errs else "FAIL"
    dc_v = "PASS" if not dc_errs else "FAIL"
    overall = "PASS" if (ev_v == "PASS" and rs_v == "PASS" and dc_v == "PASS") else "FAIL"
    all_notes = ev_errs + rs_errs + dc_errs
    return {
        "case_id": cid,
        "evidence": ev_v,
        "reasoning": rs_v,
        "decision": dc_v,
        "overall": overall,
        "notes": "; ".join(all_notes) if all_notes else "All independent checks passed.",
    }


def evaluate_file(
    pred_csv: str = "output.csv",
    requests_csv: str = "dataset/marketing_requests.csv",
    dataset_dir: str = "dataset",
    report_md: Optional[str] = "code/evaluation/evaluation.md",
) -> Dict[str, Any]:
    world = IndependentWorld(dataset_dir)
    with open(requests_csv, "r", encoding="utf-8", newline="") as f:
        reqs = list(csv.DictReader(f))
    with open(pred_csv, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        header_ok = list(reader.fieldnames or []) == EXPECTED_HEADER
        pred_map = {}
        dup_ids: Set[str] = set()
        for r in reader:
            cid = r.get("case_id", "")
            if cid in pred_map:
                dup_ids.add(cid)
            pred_map[cid] = r

    verdicts: List[Dict[str, Any]] = []
    counts = Counter()
    for req in reqs:
        cid = req["case_id"]
        v = evaluate_case(world, req, pred_map.get(cid))
        if cid in dup_ids:
            v["decision"] = "FAIL"
            v["overall"] = "FAIL"
            v["notes"] = f"duplicate case_id; {v['notes']}"
        verdicts.append(v)
        counts[v["overall"]] += 1

    ev_pass = sum(1 for v in verdicts if v["evidence"] == "PASS")
    rs_pass = sum(1 for v in verdicts if v["reasoning"] == "PASS")
    dc_pass = sum(1 for v in verdicts if v["decision"] == "PASS")

    if report_md:
        os.makedirs(os.path.dirname(report_md), exist_ok=True)
        lines = [
            "# Independent Evaluation Report",
            "",
            f"- **Predictions Evaluated:** `{pred_csv}`",
            f"- **Requests:** `{requests_csv}` ({len(reqs)} cases)",
            f"- **Header Exact Match:** `{header_ok}`",
            f"- **Overall Verdicts:** **`{counts['PASS']} PASS`** / **`{counts['FAIL']} FAIL`**",
            f"- **Evidence PASS:** `{ev_pass}/{len(reqs)}`",
            f"- **Reasoning PASS:** `{rs_pass}/{len(reqs)}`",
            f"- **Decision PASS:** `{dc_pass}/{len(reqs)}`",
            "",
            "## Independence Guarantee",
            "This evaluator (`code/evaluation/main.py`) uses Python stdlib ONLY and reads all SQLite databases and CSVs directly in read-only mode (`?mode=ro`). It does not import any agent module.",
            "",
            "## Known Honest Limitations",
            "- Prose semantics in `rationale`, creative wording quality, and conditional free-text rules inside `ad_limits.reason` (beyond `max_spend_usd`, `remaining_capacity`, and dates) are not scored automatically by this deterministic evaluator.",
            "- `creative_recommendations_json` and `comparisons_json` wording are verified for structural/budget/cutoff validity, not subjective marketing copy quality.",
            "",
            "## Per-Case Verdicts",
            "",
            "| case_id | Evidence | Reasoning | Decision | Overall | Notes |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for v in verdicts:
            note_clean = v["notes"].replace("|", "/").replace("\n", " ")[:180]
            lines.append(
                f"| `{v['case_id']}` | `{v['evidence']}` | `{v['reasoning']}` | `{v['decision']}` | `{v['overall']}` | {note_clean} |"
            )
        with open(report_md, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")

    return {
        "header_ok": header_ok,
        "total_cases": len(reqs),
        "pass": counts["PASS"],
        "fail": counts["FAIL"],
        "evidence_pass": ev_pass,
        "reasoning_pass": rs_pass,
        "decision_pass": dc_pass,
        "verdicts": verdicts,
    }


if __name__ == "__main__":
    pred = sys.argv[1] if len(sys.argv) > 1 else "output.csv"
    reqs = sys.argv[2] if len(sys.argv) > 2 else "dataset/marketing_requests.csv"
    out_md = sys.argv[3] if len(sys.argv) > 3 else "code/evaluation/evaluation.md"
    summary = evaluate_file(pred, reqs, "dataset", out_md)
    print(json.dumps({k: v for k, v in summary.items() if k != "verdicts"}, indent=2))
