#!/usr/bin/env python3
"""
Deterministic evidence citation and completed A/B comparison builder.

Uses only records available on or before as_of.
Never reads ground-truth output files and contains no hardcoded case or ad ID literals.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, List, Set

import loader


def build_evidence_refs(
    store: loader.DatasetStore,
    req: Dict[str, str],
    metric_rows_with_meta: List[Dict[str, Any]],
    allocations: List[Dict[str, Any]],
    comparisons: List[Dict[str, Any]],
) -> List[Dict[str, str]]:
    cid = req["case_id"]
    as_of = req["as_of"]
    refs: List[Dict[str, str]] = []
    seen: Set[str] = set()

    def _add(source_id: str, detail: str) -> None:
        if source_id and source_id not in seen:
            seen.add(source_id)
            refs.append({"source_id": source_id, "detail": detail})

    _add(
        cid,
        f"Objective {req['objective']} for {req['success_event']}; budget ${req['budget_usd']}, "
        f"cutoff {as_of}, limit {req['secondary_metric']} {req['secondary_operator']} {req['secondary_limit_pct']}%.",
    )

    for sc in store.get_eligible_scopes(cid):
        cap_txt = f"${sc['max_spend_usd']}" if sc.get("max_spend_usd") is not None else "uncapped"
        _add(sc["scope_id"], f"Eligible scope in {sc.get('region') or sc.get('country')}; cap {cap_txt}.")

    for comp in comparisons:
        comp_id = comp.get("comparison_id")
        if comp_id:
            _add(comp_id, f"Completed A/B comparison reported by {as_of}.")

    for row in metric_rows_with_meta:
        sid = row["scope"]["scope_id"]
        aid = row["ad_variant_id"]
        meta = row.get("_meta") or {}
        if meta.get("outcome_report_id"):
            for rid in str(meta["outcome_report_id"]).split(","):
                _add(rid, f"Outcome report for {aid} in {sid} (outcomes={row['qualifying_outcomes']}).")
        if meta.get("secondary_report_id"):
            for rid in str(meta["secondary_report_id"]).split(","):
                sec = row["secondary"]
                if sec["status"] == "pending":
                    _add(rid, f"{sec['name']} pending at cutoff {as_of}.")
                elif sec["status"] == "confirmed":
                    _add(
                        rid,
                        f"{sec['name']} = {meta.get('secondary_numerator')}/{meta.get('secondary_denominator')} "
                        f"({sec['value']}%, meets_limit={sec['meets_limit']}).",
                    )
                else:
                    _add(rid, f"{sec['name']} unavailable at cutoff {as_of}.")

        lim = loader.select_active_ad_limit(store.ad_limits_by_key.get((sid, aid), []), as_of)
        if lim is not None:
            _add(lim["limit_id"], f"Active ad limit for {aid} in {sid}: max_spend_usd=${lim['max_spend_usd']}.")

    for a in allocations:
        sid = a["scope"]["scope_id"]
        aid = a["ad_variant_id"]
        for row in metric_rows_with_meta:
            if row["scope"]["scope_id"] == sid and row["ad_variant_id"] == aid:
                for did in (row.get("_meta") or {}).get("delivery_ids", []):
                    _add(did, f"Delivery for funded {aid} in {sid} (${row['spend_usd']} observed spend).")

    return refs


def build_completed_comparisons(
    store: loader.DatasetStore,
    req: Dict[str, str],
    metric_rows_with_meta: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Build analyzed comparisons_json entries for completed A/B tests with reported_on <= as_of."""
    as_of = req["as_of"]
    deliv_to_metric: Dict[str, Dict[str, Any]] = {}
    for row in metric_rows_with_meta:
        for did in (row.get("_meta") or {}).get("delivery_ids", []):
            deliv_to_metric[did] = row

    comp_rows: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for did in deliv_to_metric:
        for ab in loader.filter_reported_on_le(store.ab_tests_by_delivery.get(did, []), as_of):
            comp_rows[ab["comparison_id"]].append(ab)

    results: List[Dict[str, Any]] = []
    for comp_id in sorted(comp_rows.keys()):
        items = sorted(comp_rows[comp_id], key=lambda x: (x["arm_id"], x["delivery_id"]))
        arms = sorted({x["arm_id"] for x in items})
        if len(arms) < 2:
            continue

        arm_summaries = []
        for x in items:
            m = deliv_to_metric.get(x["delivery_id"])
            if not m:
                continue
            p = m["primary"]
            s = m["secondary"]
            arm_summaries.append(
                f"{x['arm_id']} ({m['ad_variant_id']}): {p['name']}={p['value']} {p['unit']} ({p['status']}), "
                f"{s['name']}={s['value']}% (meets_limit={s['meets_limit']}, status={s['status']})"
            )

        varied_raw = [x.get("changed_element", "").strip() for x in items if x.get("changed_element")]
        fixed_raw = [x.get("held_fixed", "").strip() for x in items if x.get("held_fixed")]

        results.append({
            "status": "analyzed",
            "comparison_id": comp_id,
            "arms": arms,
            "varied": [varied_raw[0][:200]] if varied_raw else [],
            "held_fixed": [fixed_raw[0][:200]] if fixed_raw else [],
            "finding": "; ".join(arm_summaries) + ".",
        })
    return results
