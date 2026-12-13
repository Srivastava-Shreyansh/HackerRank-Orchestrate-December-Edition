#!/usr/bin/env python3
"""
Independent hard-rule verifier for campaign plans.

Checks every plan BEFORE writing output.csv:
- Budget reconciliation: round(sum(allocs) + unallocated, 2) == round(budget_usd, 2)
- Non-negative amounts
- No duplicate (ad_variant_id, scope_id) allocations
- Every allocated scope has eligible == 1 and belongs to the request's case_id
- Sum of allocations per scope <= scope.max_spend_usd (when present)
- Every allocation <= active ad_limit.max_spend_usd (reported_on <= as_of and effective_on <= as_of)
  and active ad_limit remaining_capacity != 0
- Every funded ad has confirmed primary, confirmed secondary, meets_limit is True,
  and net_value > 0 when objective == 'net_value'
- Every decision_metrics_json row belongs to an eligible == 1 scope
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, List, Tuple

import loader


def verify_plan(
    store: loader.DatasetStore,
    req: Dict[str, str],
    allocations: List[Dict[str, Any]],
    unallocated_usd: float,
    public_metrics: List[Dict[str, Any]],
) -> List[str]:
    """Return a list of violation strings (empty list means valid)."""
    errors: List[str] = []
    cid = req["case_id"]
    as_of = req["as_of"]
    objective = req["objective"]
    budget = round(float(req["budget_usd"]), 2)

    if unallocated_usd < 0:
        errors.append(f"{cid}: negative unallocated_budget_usd={unallocated_usd}")

    metrics_by_key: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for m in public_metrics:
        aid = m.get("ad_variant_id", "")
        sid = (m.get("scope") or {}).get("scope_id", "")
        sc = store.scopes_by_id.get(sid)
        if not sc or sc.get("case_id") != cid or sc.get("eligible") != 1:
            errors.append(f"{cid}: decision_metrics row for ineligible/foreign scope {sid}")
        metrics_by_key[(aid, sid)] = m

    seen_allocs = set()
    scope_totals: Dict[str, float] = defaultdict(float)
    total_alloc = 0.0

    for a in allocations:
        aid = a.get("ad_variant_id", "")
        sid = (a.get("scope") or {}).get("scope_id", "")
        amt = round(float(a.get("allocation_usd", 0.0)), 2)

        if (aid, sid) in seen_allocs:
            errors.append(f"{cid}: duplicate allocation for ({aid}, {sid})")
        seen_allocs.add((aid, sid))

        if amt < 0:
            errors.append(f"{cid}: negative allocation {amt} for ({aid}, {sid})")
        total_alloc += amt
        scope_totals[sid] += amt

        sc = store.scopes_by_id.get(sid)
        if not sc or sc.get("case_id") != cid or sc.get("eligible") != 1:
            errors.append(f"{cid}: allocation to ineligible/foreign scope {sid} ({aid})")

        lim = loader.select_active_ad_limit(store.ad_limits_by_key.get((sid, aid), []), as_of)
        if lim is not None:
            if lim.get("remaining_capacity") == 0:
                errors.append(f"{cid}: allocation to blocked ad_limit ({aid}, {sid}) remaining_capacity=0")
            lim_usd = round(float(lim["max_spend_usd"]), 2)
            if amt > lim_usd:
                errors.append(f"{cid}: allocation {amt} > ad_limit {lim_usd} for ({aid}, {sid})")

        mrow = metrics_by_key.get((aid, sid))
        if mrow is None:
            errors.append(f"{cid}: funded ({aid}, {sid}) missing from decision_metrics_json")
        else:
            prim = mrow.get("primary") or {}
            sec = mrow.get("secondary") or {}
            if prim.get("status") != "confirmed" or prim.get("value") is None:
                errors.append(f"{cid}: funded ({aid}, {sid}) has non-confirmed primary={prim}")
            if sec.get("status") != "confirmed" or sec.get("meets_limit") is not True:
                errors.append(f"{cid}: funded ({aid}, {sid}) does not pass secondary limit: {sec}")
            if objective == "net_value" and (prim.get("value") is None or float(prim["value"]) <= 0.0):
                errors.append(f"{cid}: funded ({aid}, {sid}) has non-positive net_value={prim.get('value')}")

    for sid, spent in scope_totals.items():
        sc = store.scopes_by_id.get(sid)
        if sc and sc.get("max_spend_usd") is not None:
            cap = round(float(sc["max_spend_usd"]), 2)
            if round(spent, 2) > cap:
                errors.append(f"{cid}: scope {sid} spent {round(spent, 2)} > cap {cap}")

    reconciled = round(total_alloc + float(unallocated_usd), 2)
    if reconciled != budget:
        errors.append(f"{cid}: budget mismatch alloc({round(total_alloc, 2)})+unalloc({unallocated_usd})={reconciled} != {budget}")

    return errors
