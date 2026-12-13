#!/usr/bin/env python3
"""Tests proving the independent evaluator imports no agent code and rejects broken plans."""

import ast
import copy
import csv
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "evaluation"))
import main as eval_main  # noqa: E402

FORBIDDEN_IMPORTS = {"loader", "metrics", "allocator", "verifier", "constraints", "creative", "evidence", "media_inspector", "scorer"}


class TestIndependentEvaluator(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.world = eval_main.IndependentWorld("dataset")
        with open("dataset/marketing_requests.csv", encoding="utf-8", newline="") as f:
            cls.reqs = {r["case_id"]: r for r in csv.DictReader(f)}
        with open("output.csv", encoding="utf-8", newline="") as f:
            cls.preds = {r["case_id"]: r for r in csv.DictReader(f)}

    def test_01_evaluator_imports_no_agent_modules(self):
        with open("code/evaluation/main.py", encoding="utf-8") as f:
            tree = ast.parse(f.read())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    imported.add(a.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertEqual(imported & FORBIDDEN_IMPORTS, set(), f"Forbidden imports: {imported & FORBIDDEN_IMPORTS}")

    def test_02_rejects_future_outcome_citation(self):
        req = self.reqs["case_37"]
        row = dict(self.preds["case_37"])
        # Find any outcome_report with reported_on > case_37.as_of
        future_rid = next(
            rid for rid, r in self.world.outcomes_by_id.items()
            if r.get("reported_on") and str(r["reported_on"]) > req["as_of"]
        )
        refs = json.loads(row["evidence_refs_json"])
        refs.append({"source_id": future_rid, "detail": "future leak"})
        row["evidence_refs_json"] = json.dumps(refs)
        v = eval_main.evaluate_case(self.world, req, row)
        self.assertEqual(v["evidence"], "FAIL")
        self.assertEqual(v["overall"], "FAIL")

    def test_03_rejects_wrong_recomputed_metric(self):
        req = self.reqs["case_37"]
        row = dict(self.preds["case_37"])
        ms = json.loads(row["decision_metrics_json"])
        ms[0]["primary"]["value"] = 9999.99
        row["decision_metrics_json"] = json.dumps(ms)
        v = eval_main.evaluate_case(self.world, req, row)
        self.assertEqual(v["reasoning"], "FAIL")
        self.assertEqual(v["overall"], "FAIL")

    def test_04_rejects_budget_mismatch(self):
        req = self.reqs["case_37"]
        row = dict(self.preds["case_37"])
        row["unallocated_budget_usd"] = str(float(row["unallocated_budget_usd"]) + 10)
        v = eval_main.evaluate_case(self.world, req, row)
        self.assertEqual(v["decision"], "FAIL")
        self.assertEqual(v["overall"], "FAIL")

    def test_05_rejects_full_block_partial_split(self):
        req = self.reqs["case_54"]
        row = dict(self.preds["case_54"])
        allocs = json.loads(row["allocations_json"])
        # Split into 2 partial blocks
        row["allocations_json"] = json.dumps([
            {"ad_variant_id": allocs[0]["ad_variant_id"], "scope": allocs[0]["scope"], "allocation_usd": 50},
            {"ad_variant_id": "ad_42", "scope": allocs[0]["scope"], "allocation_usd": 50},
        ])
        row["unallocated_budget_usd"] = str(float(req["budget_usd"]) - 100)
        v = eval_main.evaluate_case(self.world, req, row)
        self.assertEqual(v["decision"], "FAIL")
        self.assertIn("full_block_only_violation", v["notes"])


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TestIndependentEvaluator)
    runner = unittest.TextTestRunner(verbosity=2)
    res = runner.run(suite)
    sys.exit(0 if res.wasSuccessful() else 1)
