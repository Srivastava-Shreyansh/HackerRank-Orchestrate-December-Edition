#!/usr/bin/env python3
"""
Deterministic rules-only campaign budget allocator (no LLM).

Policy:
- Eligible scopes only (eligible == 1).
- Fundable ads only:
  * primary status == 'confirmed' and primary value is not None
  * secondary status == 'confirmed' and meets_limit is True (pending/unavailable = NOT fundable)
  * for net_value: net_value > 0 (never fund negative/zero net value)
  * active ad_limit (reported_on <= as_of and effective_on <= as_of) allows > 0 spend
    and remaining_capacity is not 0
- Ranking (Global Greedy across all eligible scopes):
  1. Primary metric:
     - cost_per_outcome: lower value wins
     - max_confirmed_outcomes: higher value wins
     - net_value: higher (net_value / observed spend_usd) wins (reported metric stays unchanged)
  2. Larger safety margin on secondary limit:
     - '<=': limit - secondary_value
     - '>=': secondary_value - limit
  3. Larger secondary reviewed sample size (denominator)
  4. Alphabetical ad_id, then scope_id
- Spill allowed: after an ad hits its ad_limit, remaining scope cap can spill to the next passing ad.
- Leftover budget stays unallocated (never forced onto weak, pending, or failing ads).
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

import loader
import metrics


def _secondary_margin(sec: Dict[str, Any], raw_num: Optional[int], raw_den: Optional[int]) -> float:
    limit = float(sec["limit"])
    if raw_num is not None and raw_den is not None and raw_den > 0:
        val = (100.0 * raw_num) / raw_den
    else:
        val = float(sec["value"])
    op = sec.get("operator")
    if op == "<=":
        return limit - val
    if op == ">=":
        return val - limit
    return 0.0


def _primary_sort_key(objective: str, row: Dict[str, Any]) -> float:
    val = float(row["primary"]["value"])
    if objective == "cost_per_outcome":
        return val  # lower is better
    if objective == "max_confirmed_outcomes":
        return -val  # higher is better
    if objective == "net_value":
        spend = float(row.get("spend_usd") or 0.0)
        roi = (val / spend) if spend > 0 else float("-inf")
        return -roi  # higher ROI (net_value / observed spend) is better
    return float("inf")


def allocate_case(
    store: loader.DatasetStore,
    req: Dict[str, str],
    metric_rows: Optional[List[Dict[str, Any]]] = None,
    constraints: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], float, List[Dict[str, Any]]]:
    """
    Compute deterministic allocations for a single request.

    Optional validated constraints dict supports:
    - min_confirmed_outcomes (int | None)
    - full_block_only (bool)
    - max_funded_ads (int | None)
    - reserve_usd (float >= 0)

    Returns:
      (allocations_json_list, unallocated_budget_usd, public_decision_metrics_list)
    """
    if metric_rows is None:
        metric_rows = metrics.compute_case_metrics(store, req)

    c = constraints or {}
    min_outcomes = c.get("min_confirmed_outcomes")
    full_block_only = bool(c.get("full_block_only", False))
    max_funded_ads = c.get("max_funded_ads")
    reserve_usd = round(float(c.get("reserve_usd") or 0.0), 2)

    as_of = req["as_of"]
    objective = req["objective"]
    total_budget = round(float(req["budget_usd"]), 2)
    spendable_budget = round(max(0.0, total_budget - reserve_usd), 2)
    reserved_held = round(total_budget - spendable_budget, 2)

    # Track remaining scope caps (None means no explicit scope cap)
    scope_remaining: Dict[str, Optional[float]] = {}
    for sc in store.get_eligible_scopes(req["case_id"]):
        cap = sc.get("max_spend_usd")
        scope_remaining[sc["scope_id"]] = round(float(cap), 2) if cap is not None else None

    # Build fundable candidate pool
    candidates: List[Tuple[Tuple[float, float, int, str, str], Dict[str, Any], Optional[float]]] = []
    for row in metric_rows:
        sid = row["scope"]["scope_id"]
        aid = row["ad_variant_id"]
        prim = row["primary"]
        sec = row["secondary"]
        meta = row.get("_meta") or {}

        # Must be eligible scope
        if sid not in scope_remaining:
            continue
        # Zero-cap scope cannot receive any dollars
        if scope_remaining[sid] is not None and scope_remaining[sid] <= 0.0:
            continue
        # Must have confirmed primary metric
        if prim.get("status") != "confirmed" or prim.get("value") is None:
            continue
        # Pending / unavailable / failing secondary = NOT fundable
        if sec.get("status") != "confirmed" or sec.get("meets_limit") is not True:
            continue
        # Never fund negative or zero net_value
        if objective == "net_value" and float(prim["value"]) <= 0.0:
            continue
        # Question constraint: minimum confirmed outcomes
        if min_outcomes is not None:
            qo = row.get("qualifying_outcomes")
            if qo is None or int(qo) < int(min_outcomes):
                continue

        # Resolve active ad limit <= as_of (both reported_on and effective_on)
        active_lim = loader.select_active_ad_limit(
            store.ad_limits_by_key.get((sid, aid), []),
            as_of,
        )
        ad_cap: Optional[float] = None
        if active_lim is not None:
            if active_lim.get("remaining_capacity") == 0:
                continue
            ad_cap = round(float(active_lim["max_spend_usd"]), 2)
            if ad_cap <= 0.0:
                continue

        # full_block_only requires an explicit indivisible block quote that fits budget & scope cap
        if full_block_only:
            if ad_cap is None or ad_cap > spendable_budget:
                continue
            if scope_remaining[sid] is not None and ad_cap > scope_remaining[sid]:
                continue

        # Deterministic ranking key
        margin = _secondary_margin(sec, meta.get("secondary_numerator"), meta.get("secondary_denominator"))
        sample_size = int(meta.get("secondary_denominator") or 0)
        if full_block_only and objective == "max_confirmed_outcomes" and ad_cap is not None:
            spend = float(row.get("spend_usd") or 0.0)
            qo = float(row.get("qualifying_outcomes") or 0.0)
            projected = math.floor((ad_cap / spend) * qo) if spend > 0 else -1
            primary_key = -float(projected)
        else:
            primary_key = _primary_sort_key(objective, row)

        sort_key = (
            primary_key,
            -margin,
            -sample_size,
            aid,
            sid,
        )
        candidates.append((sort_key, row, ad_cap))

    candidates.sort(key=lambda item: item[0])

    budget_remaining = spendable_budget
    allocations: List[Dict[str, Any]] = []
    for _, row, ad_cap in candidates:
        if budget_remaining <= 0.0:
            break
        if max_funded_ads is not None and len(allocations) >= int(max_funded_ads):
            break
        sid = row["scope"]["scope_id"]
        aid = row["ad_variant_id"]
        sc_cap = scope_remaining[sid]
        if sc_cap is not None and sc_cap <= 0.0:
            continue

        if full_block_only:
            # Exact complete block only — never partial fill
            if ad_cap is None or ad_cap > budget_remaining:
                continue
            if sc_cap is not None and ad_cap > sc_cap:
                continue
            alloc = round(ad_cap, 2)
        else:
            # Maximum allowed for this (scope, ad)
            caps = [budget_remaining]
            if sc_cap is not None:
                caps.append(sc_cap)
            if ad_cap is not None:
                caps.append(ad_cap)
            alloc = round(min(caps), 2)

        if alloc <= 0.0:
            continue

        allocations.append({
            "ad_variant_id": aid,
            "scope": {"scope_id": sid},
            "allocation_usd": int(alloc) if alloc.is_integer() else alloc,
        })
        budget_remaining = round(budget_remaining - alloc, 2)
        if sc_cap is not None:
            scope_remaining[sid] = round(sc_cap - alloc, 2)

    total_unalloc = round(budget_remaining + reserved_held, 2)
    unallocated = int(total_unalloc) if total_unalloc.is_integer() else total_unalloc

    # Strip internal _meta before emitting public decision_metrics_json
    public_metrics = [
        {k: v for k, v in r.items() if k != "_meta"}
        for r in metric_rows
    ]
    return allocations, unallocated, public_metrics
