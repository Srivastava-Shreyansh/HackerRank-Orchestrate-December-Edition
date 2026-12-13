#!/usr/bin/env python3
"""Unit tests for the strict sample scorer, including 11 deliberately broken fixtures."""

import csv
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import scorer  # noqa: E402

GOLD_PATH = "dataset/sample_output.csv"
REQ_PATH = "dataset/sample_marketing_requests.csv"
SCOPES_DB = "dataset/case_scopes.sqlite"
LIMITS_DB = "dataset/ad_limits.sqlite"


def _load_gold():
    with open(GOLD_PATH, mode="r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        return list(reader.fieldnames), [dict(r) for r in reader]


def _write_csv(path, fieldnames, rows):
    with open(path, mode="w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


class TestStrictScorer(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.fieldnames, self.gold_rows = _load_gold()

    def tearDown(self):
        self.tmpdir.cleanup()

    def _run_fixture(self, name, rows, fieldnames=None):
        p = os.path.join(self.tmpdir.name, name)
        _write_csv(p, fieldnames or self.fieldnames, rows)
        return scorer.score_predictions(p, GOLD_PATH, REQ_PATH, SCOPES_DB, LIMITS_DB)

    def test_01_gold_passes_all_37(self):
        res = scorer.score_predictions(GOLD_PATH, GOLD_PATH, REQ_PATH, SCOPES_DB, LIMITS_DB)
        self.assertTrue(res["header_ok"])
        self.assertEqual(res["cases_passed"], 37)
        self.assertEqual(res["overall_score"], 1.0)
        self.assertEqual(res["mismatch_counts"], {})

    def test_02_missing_metric_row(self):
        rows = [dict(r) for r in self.gold_rows]
        m = json.loads(rows[0]["decision_metrics_json"])
        m.pop()
        rows[0]["decision_metrics_json"] = json.dumps(m)
        res = self._run_fixture("missing_metric_row.csv", rows)
        self.assertEqual(res["cases_passed"], 36)
        self.assertEqual(res["per_case_score"]["case_01"], 0)
        self.assertEqual(res["mismatch_counts"].get("missing_metric_row"), 1)

    def test_03_extra_ineligible_metric_row(self):
        rows = [dict(r) for r in self.gold_rows]
        m = json.loads(rows[0]["decision_metrics_json"])
        m.append({
            "ad_variant_id": "ad_99",
            "scope": {"scope_id": "scope_35"},
            "primary": {"name": "cost_per_outcome", "value": 5.0, "unit": "USD", "status": "confirmed"},
            "secondary": {"name": "seven_day_uninstall_rate", "value": 1.0, "unit": "percent", "status": "confirmed", "operator": "<=", "limit": 10.0, "meets_limit": True},
        })
        rows[0]["decision_metrics_json"] = json.dumps(m)
        res = self._run_fixture("extra_metric_row.csv", rows)
        self.assertEqual(res["cases_passed"], 36)
        self.assertEqual(res["per_case_score"]["case_01"], 0)
        self.assertEqual(res["mismatch_counts"].get("ineligible_scope_metric"), 1)

    def test_04_wrong_allocation_amount_no_tolerance(self):
        rows = [dict(r) for r in self.gold_rows]
        a = json.loads(rows[0]["allocations_json"])
        a[0]["allocation_usd"] = round(float(a[0]["allocation_usd"]) + 0.01, 2)
        rows[0]["allocations_json"] = json.dumps(a)
        res = self._run_fixture("wrong_amount_001.csv", rows)
        self.assertEqual(res["cases_passed"], 36)
        self.assertEqual(res["per_case_score"]["case_01"], 0)
        self.assertEqual(res["mismatch_counts"].get("wrong_alloc_amount"), 1)
        self.assertEqual(res["mismatch_counts"].get("budget_mismatch"), 1)

    def test_05_pending_null_vs_zero(self):
        rows = [dict(r) for r in self.gold_rows]
        m = json.loads(rows[0]["decision_metrics_json"])
        next(x for x in m if x["secondary"]["value"] is None)["secondary"]["value"] = 0
        rows[0]["decision_metrics_json"] = json.dumps(m)
        res = self._run_fixture("null_vs_zero.csv", rows)
        self.assertEqual(res["cases_passed"], 36)
        self.assertEqual(res["per_case_score"]["case_01"], 0)
        self.assertEqual(res["mismatch_counts"].get("null_vs_zero_mismatch"), 1)

    def test_06_missing_case(self):
        rows = [dict(r) for r in self.gold_rows[1:]]
        res = self._run_fixture("missing_case.csv", rows)
        self.assertEqual(res["cases_passed"], 36)
        self.assertEqual(res["per_case_score"]["case_01"], 0)
        self.assertEqual(res["missing_cases"], ["case_01"])

    def test_07_same_total_wrong_ad(self):
        rows = [dict(r) for r in self.gold_rows]
        a = json.loads(rows[0]["allocations_json"])
        # Swap ad_12 -> ad_13 in scope_110 (same $55, budget still $180)
        a[0]["ad_variant_id"] = "ad_13"
        rows[0]["allocations_json"] = json.dumps(a)
        res = self._run_fixture("same_total_wrong_ad.csv", rows)
        self.assertEqual(res["cases_passed"], 36)
        self.assertEqual(res["per_case_score"]["case_01"], 0)
        self.assertEqual(res["diagnostics"]["budget_reconciled_cases"], "37/37")
        self.assertEqual(res["mismatch_counts"].get("missing_alloc"), 1)
        self.assertEqual(res["mismatch_counts"].get("extra_alloc"), 1)

    def test_08_allocation_to_ineligible_scope(self):
        rows = [dict(r) for r in self.gold_rows]
        # case_02 has eligible=0 scope_35
        c2 = next(r for r in rows if r["case_id"] == "case_02")
        a = json.loads(c2["allocations_json"])
        a[0]["scope"]["scope_id"] = "scope_35"
        c2["allocations_json"] = json.dumps(a)
        res = self._run_fixture("ineligible_alloc.csv", rows)
        self.assertEqual(res["cases_passed"], 36)
        self.assertEqual(res["per_case_score"]["case_02"], 0)
        self.assertEqual(res["mismatch_counts"].get("ineligible_scope_alloc"), 1)

    def test_09_allocation_above_scope_cap_and_ad_limit(self):
        rows = [dict(r) for r in self.gold_rows]
        # case_01 scope_110 cap is $70 and ad_12 ad_limit is $55; push ad_12 to $75 and drop unallocated to stay reconciled
        a = json.loads(rows[0]["allocations_json"])
        a[0]["allocation_usd"] = 75
        rows[0]["allocations_json"] = json.dumps(a)
        rows[0]["unallocated_budget_usd"] = "-5"
        res = self._run_fixture("above_cap.csv", rows)
        self.assertEqual(res["cases_passed"], 36)
        self.assertEqual(res["per_case_score"]["case_01"], 0)
        self.assertEqual(res["mismatch_counts"].get("scope_cap_breach"), 1)
        self.assertEqual(res["mismatch_counts"].get("ad_limit_breach"), 1)

    def test_10_flipped_meets_limit(self):
        rows = [dict(r) for r in self.gold_rows]
        m = json.loads(rows[0]["decision_metrics_json"])
        m[0]["secondary"]["meets_limit"] = not m[0]["secondary"]["meets_limit"]
        rows[0]["decision_metrics_json"] = json.dumps(m)
        res = self._run_fixture("flipped_meets_limit.csv", rows)
        self.assertEqual(res["cases_passed"], 36)
        self.assertEqual(res["per_case_score"]["case_01"], 0)
        self.assertEqual(res["mismatch_counts"].get("flipped_meets_limit"), 1)

    def test_11_duplicate_case_id(self):
        rows = [dict(r) for r in self.gold_rows]
        rows.append(dict(self.gold_rows[0]))  # duplicate case_01
        res = self._run_fixture("dup_case.csv", rows)
        self.assertEqual(res["cases_passed"], 36)
        self.assertEqual(res["per_case_score"]["case_01"], 0)
        self.assertEqual(res["duplicate_case_ids"], ["case_01"])

    def test_12_empty_output(self):
        res = self._run_fixture("empty.csv", [])
        self.assertEqual(res["cases_passed"], 0)
        self.assertEqual(res["overall_score"], 0.0)
        self.assertEqual(res["mismatch_counts"].get("empty_output"), 1)


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TestStrictScorer)
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
