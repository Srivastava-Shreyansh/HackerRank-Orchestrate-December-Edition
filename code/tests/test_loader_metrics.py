#!/usr/bin/env python3
"""Unit tests for loader.py and metrics.py (including strict as_of future-report leak proof)."""

import copy
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import loader  # noqa: E402
import metrics  # noqa: E402


class TestLoaderAndMetrics(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = loader.DatasetStore("dataset")
        cls.sample_reqs = loader.load_requests("dataset/sample_marketing_requests.csv")

    def test_01_future_report_after_as_of_cannot_change_result(self):
        # Take the first sample request and compute baseline metrics
        req = self.sample_reqs[0]
        as_of = req["as_of"]
        baseline = metrics.compute_case_metrics(self.store, req)
        self.assertGreater(len(baseline), 0)

        # Clone store and inject a fake future outcome & secondary report dated 1 day AFTER as_of
        mutated_store = copy.deepcopy(self.store)
        first_did = baseline[0]["_meta"]["delivery_ids"][0]
        future_date = "9999-12-31"
        mutated_store.outcomes_by_delivery[first_did].append({
            "report_id": "outcome-report_FUTURE",
            "delivery_id": first_did,
            "event": req["success_event"],
            "stage": "outcome",
            "count": 999999,
            "reported_on": future_date,
            "settles_on": None,
            "measurement_definition": None,
        })
        mutated_store.secondary_by_delivery[first_did].append({
            "report_id": "secondary-report_FUTURE",
            "delivery_id": first_did,
            "metric": req["secondary_metric"],
            "numerator": 999,
            "denominator": 1000,
            "window_days": 7,
            "reported_on": future_date,
            "settles_on": None,
        })

        after = metrics.compute_case_metrics(mutated_store, req)
        self.assertEqual(baseline, after)

    def test_02_pending_vs_zero_denominator_vs_unavailable(self):
        # Pending (numerator is None)
        p = metrics._compute_secondary_status(
            {"numerator": None, "denominator": 28, "settles_on": "2026-06-08"},
            as_of="2026-06-05",
            metric_name="m",
            operator="<=",
            limit=10.0,
        )
        self.assertEqual(p["status"], "pending")
        self.assertIsNone(p["value"])
        self.assertIsNone(p["meets_limit"])

        # Pending because settles_on > as_of even if numerator is populated
        p2 = metrics._compute_secondary_status(
            {"numerator": 0, "denominator": 28, "settles_on": "2026-06-08"},
            as_of="2026-06-05",
            metric_name="m",
            operator="<=",
            limit=10.0,
        )
        self.assertEqual(p2["status"], "pending")
        self.assertIsNone(p2["value"])

        # Zero denominator -> unavailable (NOT 0.0!)
        u = metrics._compute_secondary_status(
            {"numerator": 0, "denominator": 0, "settles_on": None},
            as_of="2026-06-05",
            metric_name="m",
            operator="<=",
            limit=10.0,
        )
        self.assertEqual(u["status"], "unavailable")
        self.assertIsNone(u["value"])
        self.assertIsNone(u["meets_limit"])

        # Confirmed zero numerator -> value 0.0 (NOT None!)
        z = metrics._compute_secondary_status(
            {"numerator": 0, "denominator": 20, "settles_on": None},
            as_of="2026-06-05",
            metric_name="m",
            operator="<=",
            limit=10.0,
        )
        self.assertEqual(z["status"], "confirmed")
        self.assertEqual(z["value"], 0.0)
        self.assertTrue(z["meets_limit"])

    def test_03_gte_operator_supported(self):
        r = metrics._compute_secondary_status(
            {"numerator": 18, "denominator": 20, "settles_on": None},
            as_of="2026-06-05",
            metric_name="share",
            operator=">=",
            limit=85.0,
        )
        self.assertEqual(r["value"], 90.0)
        self.assertTrue(r["meets_limit"])

        r_fail = metrics._compute_secondary_status(
            {"numerator": 16, "denominator": 20, "settles_on": None},
            as_of="2026-06-05",
            metric_name="share",
            operator=">=",
            limit=85.0,
        )
        self.assertEqual(r_fail["value"], 80.0)
        self.assertFalse(r_fail["meets_limit"])

    def test_04_cost_per_outcome_zero_outcomes_unavailable(self):
        p = metrics._compute_primary_metric("cost_per_outcome", 50.0, 0, "confirmed", None, 0.0)
        self.assertEqual(p["status"], "unavailable")
        self.assertIsNone(p["value"])

    def test_05_bankers_rounding(self):
        p = metrics._compute_primary_metric("cost_per_outcome", 82.0, 16, "confirmed", None, 0.0)
        self.assertEqual(p["value"], 5.12)

    def test_06_no_sample_output_or_id_literals_in_loader_or_metrics(self):
        import re
        for fname in ("code/loader.py", "code/metrics.py"):
            with open(fname, encoding="utf-8") as f:
                src = f.read()
            self.assertNotIn("sample_output.csv", src)
            self.assertIsNone(re.search(r"\bcase_\d+\b", src), f"found case_id literal in {fname}")
            self.assertIsNone(re.search(r"\bad_\d+\b", src), f"found ad_id literal in {fname}")


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TestLoaderAndMetrics)
    runner = unittest.TextTestRunner(verbosity=2)
    res = runner.run(suite)
    sys.exit(0 if res.wasSuccessful() else 1)
