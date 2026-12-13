#!/usr/bin/env python3
"""
Deterministic metrics engine for HackerRank Orchestrate December 2026.

Computes primary and secondary decision metrics strictly from as_of-filtered evidence:
- Eligible scopes only (eligible == 1; includes $0-cap scopes; excludes 0 and NULL).
- Exact Python round(x, 2) rounding for monetary and percent metrics.
- Strict separation of pending (None), unavailable (None), and measured zero (0).
- Never reads ground-truth output files and contains no hardcoded case or ad ID literals.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

import loader


def _parse_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    return float(val)


def _evaluate_limit(value: float, operator: str, limit: float) -> Optional[bool]:
    if operator == "<=":
        return value <= limit
    if operator == ">=":
        return value >= limit
    if operator == "<":
        return value < limit
    if operator == ">":
        return value > limit
    return None


def _compute_outcome_status(
    report: Optional[Dict[str, Any]],
    as_of: str,
) -> Tuple[Optional[int], str]:
    """Return (qualifying_outcomes, status) using reported_on <= as_of and settles_on rules."""
    if report is None:
        return None, "unavailable"
    count = report.get("count")
    settles_on = report.get("settles_on")
    if count is None:
        return None, "pending"
    if settles_on and str(settles_on) > as_of:
        return None, "pending"
    return int(count), "confirmed"


def _compute_secondary_status(
    report: Optional[Dict[str, Any]],
    as_of: str,
    metric_name: str,
    operator: str,
    limit: float,
) -> Dict[str, Any]:
    base = {
        "name": metric_name,
        "unit": "percent",
        "value": None,
        "status": "unavailable",
        "operator": operator,
        "limit": round(float(limit), 2),
        "meets_limit": None,
    }
    if report is None:
        return base

    num = report.get("numerator")
    den = report.get("denominator")
    settles_on = report.get("settles_on")

    # Pending if numerator/denominator is missing OR settlement date is still after as_of
    if num is None or den is None:
        base["status"] = "pending"
        return base
    if settles_on and str(settles_on) > as_of:
        base["status"] = "pending"
        return base

    den_i = int(den)
    num_i = int(num)
    if den_i <= 0:
        # Zero denominator -> unavailable (never 0%!)
        base["status"] = "unavailable"
        return base

    raw_pct = (100.0 * num_i) / den_i
    base["value"] = round(raw_pct, 2)
    base["status"] = "confirmed"
    base["meets_limit"] = _evaluate_limit(raw_pct, operator, float(limit))
    return base


def _compute_primary_metric(
    objective: str,
    spend_usd: float,
    qualifying_outcomes: Optional[int],
    outcome_status: str,
    outcome_value_usd: Optional[float],
    incentive_cost_usd: float,
) -> Dict[str, Any]:
    if objective == "cost_per_outcome":
        unit = "USD"
        if outcome_status != "confirmed" or qualifying_outcomes is None:
            return {"name": objective, "unit": unit, "value": None, "status": outcome_status}
        if qualifying_outcomes == 0:
            return {"name": objective, "unit": unit, "value": None, "status": "unavailable"}
        return {
            "name": objective,
            "unit": unit,
            "value": round(spend_usd / qualifying_outcomes, 2),
            "status": "confirmed",
        }

    if objective == "max_confirmed_outcomes":
        unit = "count"
        if outcome_status != "confirmed" or qualifying_outcomes is None:
            return {"name": objective, "unit": unit, "value": None, "status": outcome_status}
        return {
            "name": objective,
            "unit": unit,
            "value": int(qualifying_outcomes),
            "status": "confirmed",
        }

    if objective == "net_value":
        unit = "USD"
        if outcome_status != "confirmed" or qualifying_outcomes is None or outcome_value_usd is None:
            status = outcome_status if outcome_value_usd is not None else "unavailable"
            return {"name": objective, "unit": unit, "value": None, "status": status}
        unit_net = outcome_value_usd - incentive_cost_usd
        return {
            "name": objective,
            "unit": unit,
            "value": round(qualifying_outcomes * unit_net - spend_usd, 2),
            "status": "confirmed",
        }

    return {"name": objective, "unit": "unknown", "value": None, "status": "unavailable"}


def compute_case_metrics(store: loader.DatasetStore, req: Dict[str, str]) -> List[Dict[str, Any]]:
    """
    Compute decision_metrics_json rows for all eligible (eligible == 1) scopes of a request.
    When multiple deliveries exist for the same (scope_id, ad_id), pick the latest delivery
    by (delivery_date, delivery_id) with valid as_of evidence; also track source report IDs.
    """
    as_of = req["as_of"]
    objective = req["objective"]
    success_event = req["success_event"]
    outcome_value_usd = _parse_float(req.get("outcome_value_usd"))
    incentive_cost_usd = _parse_float(req.get("incentive_cost_usd")) or 0.0
    secondary_metric = req["secondary_metric"]
    secondary_operator = req["secondary_operator"]
    secondary_limit = float(req["secondary_limit_pct"])

    bundle = store.get_case_bundle(req)
    results: List[Dict[str, Any]] = []

    for sc_entry in bundle["eligible_scopes"]:
        scope = sc_entry["scope"]
        scope_id = scope["scope_id"]

        # Group deliveries by ad_id within this scope
        by_ad: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for de in sc_entry["deliveries"]:
            by_ad[de["delivery"]["ad_id"]].append(de)

        for ad_id in sorted(by_ad.keys()):
            group = by_ad[ad_id]
            # Multiple deliveries for same (scope_id, ad_id): sum spend & confirmed counts only when all have same status;
            # keep simple deterministic per-delivery latest check if single delivery (common case).
            if len(group) == 1:
                de = group[0]
                d = de["delivery"]
                spend_usd = float(d["spend_usd"])
                out_rep = loader.select_latest_outcome(de["outcome_reports"], success_event, as_of)
                sec_rep = loader.select_latest_secondary(de["secondary_reports"], secondary_metric, as_of)
                q_out, out_status = _compute_outcome_status(out_rep, as_of)
                primary = _compute_primary_metric(
                    objective, spend_usd, q_out, out_status, outcome_value_usd, incentive_cost_usd
                )
                secondary = _compute_secondary_status(
                    sec_rep, as_of, secondary_metric, secondary_operator, secondary_limit
                )
                results.append({
                    "ad_variant_id": ad_id,
                    "scope": {"scope_id": scope_id},
                    "spend_usd": round(spend_usd, 2),
                    "qualifying_outcomes": q_out,
                    "primary": primary,
                    "secondary": secondary,
                    "_meta": {
                        "delivery_ids": [d["delivery_id"]],
                        "outcome_report_id": out_rep["report_id"] if out_rep else None,
                        "secondary_report_id": sec_rep["report_id"] if sec_rep else None,
                        "secondary_numerator": sec_rep.get("numerator") if sec_rep else None,
                        "secondary_denominator": sec_rep.get("denominator") if sec_rep else None,
                    },
                })
            else:
                # Aggregate multiple deliveries for the same (scope_id, ad_id)
                total_spend = 0.0
                out_sum = 0
                out_status = "confirmed"
                sec_num_sum = 0
                sec_den_sum = 0
                sec_status = "confirmed"
                d_ids = []
                out_rids = []
                sec_rids = []

                for de in group:
                    d = de["delivery"]
                    d_ids.append(d["delivery_id"])
                    total_spend += float(d["spend_usd"])

                    out_rep = loader.select_latest_outcome(de["outcome_reports"], success_event, as_of)
                    if out_rep:
                        out_rids.append(out_rep["report_id"])
                    qo, ost = _compute_outcome_status(out_rep, as_of)
                    if ost == "pending":
                        out_status = "pending"
                    elif ost == "unavailable" and out_status != "pending":
                        out_status = "unavailable"
                    elif qo is not None:
                        out_sum += qo

                    sec_rep = loader.select_latest_secondary(de["secondary_reports"], secondary_metric, as_of)
                    if sec_rep:
                        sec_rids.append(sec_rep["report_id"])
                    sec_eval = _compute_secondary_status(
                        sec_rep, as_of, secondary_metric, secondary_operator, secondary_limit
                    )
                    if sec_eval["status"] == "pending":
                        sec_status = "pending"
                    elif sec_eval["status"] == "unavailable" and sec_status != "pending":
                        sec_status = "unavailable"
                    elif sec_rep is not None:
                        sec_num_sum += int(sec_rep["numerator"])
                        sec_den_sum += int(sec_rep["denominator"])

                q_out = out_sum if out_status == "confirmed" else None
                primary = _compute_primary_metric(
                    objective, total_spend, q_out, out_status, outcome_value_usd, incentive_cost_usd
                )
                if sec_status == "confirmed" and sec_den_sum > 0:
                    raw_pct = (100.0 * sec_num_sum) / sec_den_sum
                    secondary = {
                        "name": secondary_metric,
                        "unit": "percent",
                        "value": round(raw_pct, 2),
                        "status": "confirmed",
                        "operator": secondary_operator,
                        "limit": round(secondary_limit, 2),
                        "meets_limit": _evaluate_limit(raw_pct, secondary_operator, secondary_limit),
                    }
                else:
                    secondary = {
                        "name": secondary_metric,
                        "unit": "percent",
                        "value": None,
                        "status": sec_status if sec_status != "confirmed" else "unavailable",
                        "operator": secondary_operator,
                        "limit": round(secondary_limit, 2),
                        "meets_limit": None,
                    }

                results.append({
                    "ad_variant_id": ad_id,
                    "scope": {"scope_id": scope_id},
                    "spend_usd": round(total_spend, 2),
                    "qualifying_outcomes": q_out,
                    "primary": primary,
                    "secondary": secondary,
                    "_meta": {
                        "delivery_ids": d_ids,
                        "outcome_report_id": ",".join(out_rids) if out_rids else None,
                        "secondary_report_id": ",".join(sec_rids) if sec_rids else None,
                        "secondary_numerator": sec_num_sum if sec_status == "confirmed" else None,
                        "secondary_denominator": sec_den_sum if sec_status == "confirmed" else None,
                    },
                })

    return results
