#!/usr/bin/env python3
"""Unit tests for allocator.py and verifier.py."""

import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import allocator  # noqa: E402
import loader  # noqa: E402
import metrics  # noqa: E402
import verifier  # noqa: E402


class TestAllocatorAndVerifier(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = loader.DatasetStore("dataset")
        cls.sample_reqs = loader.load_requests("dataset/sample_marketing_requests.csv")

    def test_01_all_37_samples_pass_verifier(self):
        for req in self.sample_reqs:
            mrows = metrics.compute_case_metrics(self.store, req)
            allocs, unalloc, pub_metrics = allocator.allocate_case(self.store, req, mrows)
            errs = verifier.verify_plan(self.store, req, allocs, unalloc, pub_metrics)
            self.assertEqual(errs, [], f"Verifier failed on {req['case_id']}: {errs}")

    def test_02_verifier_rejects_broken_plans(self):
        req = self.sample_reqs[0]
        mrows = metrics.compute_case_metrics(self.store, req)
        allocs, unalloc, pub_metrics = allocator.allocate_case(self.store, req, mrows)

        # Broken budget
        errs = verifier.verify_plan(self.store, req, allocs, unalloc + 1.0, pub_metrics)
        self.assertTrue(any("budget mismatch" in e for e in errs))

        # Broken ineligible/foreign scope
        bad_allocs = [{"ad_variant_id": "x", "scope": {"scope_id": "nonexistent"}, "allocation_usd": 1}]
        errs2 = verifier.verify_plan(self.store, req, bad_allocs, float(req["budget_usd"]) - 1, pub_metrics)
        self.assertTrue(any("ineligible" in e for e in errs2))

    def test_03_no_hardcoded_ids_or_sample_output_reads(self):
        for fname in ("code/allocator.py", "code/verifier.py"):
            with open(fname, encoding="utf-8") as f:
                src = f.read()
            self.assertNotIn("sample_output.csv", src)
            self.assertIsNone(re.search(r"\b(case|ad|scope|delivery)_\d+\b", src), f"hardcoded ID in {fname}")


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TestAllocatorAndVerifier)
    runner = unittest.TextTestRunner(verbosity=2)
    res = runner.run(suite)
    sys.exit(0 if res.wasSuccessful() else 1)
