#!/usr/bin/env python3
"""
Read-only data loader for HackerRank Orchestrate December 2026 ("Are the Campaigns Working?").

Opens all SQLite databases strictly in read-only URI mode (?mode=ro).
Never reads ground-truth output files and contains no hardcoded case or ad ID literals.
"""

from __future__ import annotations

import csv
import os
import sqlite3
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple


def _connect_ro(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _read_table(db_path: str, table: str) -> List[Dict[str, Any]]:
    conn = _connect_ro(db_path)
    try:
        cur = conn.execute(f'SELECT * FROM "{table}"')
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def load_requests(csv_path: str) -> List[Dict[str, str]]:
    with open(csv_path, mode="r", encoding="utf-8", newline="") as f:
        return [dict(r) for r in csv.DictReader(f)]


def filter_reported_on_le(rows: List[Dict[str, Any]], as_of: str) -> List[Dict[str, Any]]:
    """Keep only records published on or before as_of."""
    return [r for r in rows if r.get("reported_on") and str(r["reported_on"]) <= as_of]


def select_latest_outcome(
    rows: List[Dict[str, Any]],
    event: str,
    as_of: str,
) -> Optional[Dict[str, Any]]:
    """
    Pick the latest outcome report for `event` with reported_on <= as_of.
    If multiple reports exist on or before as_of for the same (delivery_id, event),
    the latest by (reported_on, report_id) wins.
    """
    candidates = [
        r for r in filter_reported_on_le(rows, as_of)
        if r.get("event") == event
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda r: (str(r.get("reported_on") or ""), str(r.get("report_id") or "")))


def select_latest_secondary(
    rows: List[Dict[str, Any]],
    metric: str,
    as_of: str,
) -> Optional[Dict[str, Any]]:
    """
    Pick the latest secondary report for `metric` with reported_on <= as_of.
    If multiple reports exist on or before as_of for the same (delivery_id, metric),
    the latest by (reported_on, report_id) wins.
    """
    candidates = [
        r for r in filter_reported_on_le(rows, as_of)
        if r.get("metric") == metric
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda r: (str(r.get("reported_on") or ""), str(r.get("report_id") or "")))


def select_active_ad_limit(
    rows: List[Dict[str, Any]],
    as_of: str,
) -> Optional[Dict[str, Any]]:
    """
    Pick the latest active ad limit row with reported_on <= as_of and effective_on <= as_of.
    """
    candidates = [
        r for r in filter_reported_on_le(rows, as_of)
        if (not r.get("effective_on") or str(r["effective_on"]) <= as_of)
        and r.get("max_spend_usd") is not None
    ]
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda r: (
            str(r.get("reported_on") or ""),
            str(r.get("effective_on") or ""),
            str(r.get("limit_id") or ""),
        ),
    )


class DatasetStore:
    """In-memory indexed read-only view of dataset/."""

    def __init__(self, dataset_dir: str = "dataset") -> None:
        self.dataset_dir = dataset_dir

        self.scopes_by_case: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        self.scopes_by_id: Dict[str, Dict[str, Any]] = {}
        for r in _read_table(os.path.join(dataset_dir, "case_scopes.sqlite"), "case_scopes"):
            self.scopes_by_case[r["case_id"]].append(r)
            self.scopes_by_id[r["scope_id"]] = r

        self.deliveries_by_scope: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        self.deliveries_by_id: Dict[str, Dict[str, Any]] = {}
        for r in _read_table(os.path.join(dataset_dir, "delivery_report.sqlite"), "delivery_report"):
            self.deliveries_by_scope[r["scope_id"]].append(r)
            self.deliveries_by_id[r["delivery_id"]] = r

        self.ads_by_id: Dict[str, Dict[str, Any]] = {
            r["ad_id"]: r for r in _read_table(os.path.join(dataset_dir, "ads.sqlite"), "ads")
        }

        self.outcomes_by_delivery: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for r in _read_table(os.path.join(dataset_dir, "outcome_reports.sqlite"), "outcome_reports"):
            self.outcomes_by_delivery[r["delivery_id"]].append(r)

        self.secondary_by_delivery: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for r in _read_table(os.path.join(dataset_dir, "secondary_reports.sqlite"), "secondary_reports"):
            self.secondary_by_delivery[r["delivery_id"]].append(r)

        self.ad_limits_by_key: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
        for r in _read_table(os.path.join(dataset_dir, "ad_limits.sqlite"), "ad_limits"):
            self.ad_limits_by_key[(r["scope_id"], r["ad_id"])].append(r)

        self.ab_tests_by_delivery: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        self.ab_tests_by_comparison: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for r in _read_table(os.path.join(dataset_dir, "ab_tests.sqlite"), "ab_tests"):
            self.ab_tests_by_delivery[r["delivery_id"]].append(r)
            self.ab_tests_by_comparison[r["comparison_id"]].append(r)

        self.video_segments_by_delivery: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for r in _read_table(os.path.join(dataset_dir, "video_segment_metrics.sqlite"), "video_segment_metrics"):
            self.video_segments_by_delivery[r["delivery_id"]].append(r)

    def get_eligible_scopes(self, case_id: str) -> List[Dict[str, Any]]:
        """Return scopes where eligible == 1 (includes $0-cap scopes; excludes 0 and NULL)."""
        return sorted(
            [s for s in self.scopes_by_case.get(case_id, []) if s.get("eligible") == 1],
            key=lambda s: s["scope_id"],
        )

    def get_case_bundle(self, req: Dict[str, str]) -> Dict[str, Any]:
        """Build a clean, as_of-aware evidence bundle for one request."""
        cid = req["case_id"]
        as_of = req["as_of"]
        all_scopes = sorted(self.scopes_by_case.get(cid, []), key=lambda s: s["scope_id"])
        eligible_scopes = [s for s in all_scopes if s.get("eligible") == 1]

        scope_entries = []
        for sc in eligible_scopes:
            sid = sc["scope_id"]
            delivs = sorted(
                self.deliveries_by_scope.get(sid, []),
                key=lambda d: (str(d.get("delivery_date") or ""), d["delivery_id"]),
            )
            deliv_entries = []
            for d in delivs:
                did = d["delivery_id"]
                aid = d["ad_id"]
                deliv_entries.append({
                    "delivery": d,
                    "ad": self.ads_by_id.get(aid, {}),
                    "outcome_reports": filter_reported_on_le(self.outcomes_by_delivery.get(did, []), as_of),
                    "secondary_reports": filter_reported_on_le(self.secondary_by_delivery.get(did, []), as_of),
                    "ad_limit": select_active_ad_limit(self.ad_limits_by_key.get((sid, aid), []), as_of),
                    "ab_tests": filter_reported_on_le(self.ab_tests_by_delivery.get(did, []), as_of),
                    "video_segments": filter_reported_on_le(self.video_segments_by_delivery.get(did, []), as_of),
                })
            scope_entries.append({"scope": sc, "deliveries": deliv_entries})

        return {
            "request": req,
            "all_scopes": all_scopes,
            "eligible_scopes": scope_entries,
        }
