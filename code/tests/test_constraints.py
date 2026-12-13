#!/usr/bin/env python3
"""Unit tests for constraints.py (schema validation, retry-once-then-flag, caching, enforcement)."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import allocator  # noqa: E402
import constraints  # noqa: E402
import loader  # noqa: E402
import metrics  # noqa: E402


class TestConstraints(unittest.TestCase):
    def test_01_valid_constraint_passes_schema(self):
        q = "Require at least 9 confirmed outcomes before funding an unproven option."
        c, errs = constraints.validate_constraints({
            "max_funded_ads": None,
            "full_block_only": False,
            "min_confirmed_outcomes": 9,
            "reserve_usd": 0.0,
            "worst_case_bound": False,
            "use_latest_published_even_if_pending": False,
            "per_ad_contribution_override": False,
            "confidence": "high",
            "source_quote": "Require at least 9 confirmed outcomes",
        }, q)
        self.assertEqual(errs, [])
        self.assertEqual(c["min_confirmed_outcomes"], 9)

    def test_02_hallucinated_source_quote_rejected(self):
        q = "Simple cost per outcome allocation."
        c, errs = constraints.validate_constraints({
            "min_confirmed_outcomes": 5,
            "source_quote": "this text is not in the question",
        }, q)
        self.assertIsNone(c)
        self.assertTrue(any("source_quote not found" in e for e in errs))

    def test_03_llm_invalid_retries_once_then_flags(self):
        calls = {"n": 0}

        def bad_llm(prompt, model, tracker):
            calls["n"] += 1
            return "not valid json {"

        with tempfile.TemporaryDirectory() as td:
            ex = constraints.ConstraintExtractor(
                cache_path=os.path.join(td, "cache.json"),
                use_llm=True,
                llm_fn=bad_llm,
            )
            entry = ex.extract("Fund the best ad.")
            self.assertEqual(calls["n"], 2)  # initial + 1 retry
            self.assertTrue(entry["flagged"])
            self.assertIn("invalid after 2 attempts", entry["flag_reason"])

            # Second call hits cache, does NOT re-call LLM
            _ = ex.extract("Fund the best ad.")
            self.assertEqual(calls["n"], 2)

    def test_04_deterministic_extracts_full_block_and_flags_pending_override(self):
        c1, f1 = constraints.extract_deterministic(
            "Book at most one complete block at its signed amount. No partial blocks."
        )
        self.assertTrue(c1["full_block_only"])
        self.assertEqual(c1["max_funded_ads"], 1)
        self.assertIsNone(f1)

        _, f2 = constraints.extract_deterministic(
            "Use its latest published snapshot even if reconciliation is pending."
        )
        self.assertIsNotNone(f2)

    def test_05_full_block_only_picks_single_block_on_case_54(self):
        store = loader.DatasetStore("dataset")
        reqs = {r["case_id"]: r for r in loader.load_requests("dataset/marketing_requests.csv")}
        req = reqs["case_54"]
        c, _ = constraints.extract_deterministic(req["question"])
        mrows = metrics.compute_case_metrics(store, req)
        allocs, unalloc, _ = allocator.allocate_case(store, req, mrows, constraints=c)
        self.assertEqual(len(allocs), 1)
        self.assertEqual(round(allocs[0]["allocation_usd"] + unalloc, 2), round(float(req["budget_usd"]), 2))

    def test_06_min_confirmed_outcomes_filters_below_threshold(self):
        store = loader.DatasetStore("dataset")
        reqs = {r["case_id"]: r for r in loader.load_requests("dataset/marketing_requests.csv")}
        req = reqs["case_43"]
        mrows = metrics.compute_case_metrics(store, req)
        # case_43 has two passing ads with outcomes 20 and 11
        # Setting N=15 must filter out the 11-outcome ad and keep only the 20-outcome ad
        allocs_15, _, _ = allocator.allocate_case(
            store, req, mrows, constraints={"min_confirmed_outcomes": 15}
        )
        self.assertEqual(len(allocs_15), 1)
        # Setting N=25 must filter out BOTH ads and leave the full $160 unallocated
        allocs_25, unalloc_25, _ = allocator.allocate_case(
            store, req, mrows, constraints={"min_confirmed_outcomes": 25}
        )
        self.assertEqual(allocs_25, [])
        self.assertEqual(unalloc_25, float(req["budget_usd"]))


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TestConstraints)
    runner = unittest.TextTestRunner(verbosity=2)
    res = runner.run(suite)
    sys.exit(0 if res.wasSuccessful() else 1)
