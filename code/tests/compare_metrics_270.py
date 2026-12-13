#!/usr/bin/env python3
"""
Compare loader.py + metrics.py output against all 270 sample decision_metrics_json rows.
Lives under code/tests/ so loader.py and metrics.py never read ground-truth output files.
"""

import csv
import json
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import loader  # noqa: E402
import metrics  # noqa: E402

PRIM_FIELDS = ("name", "value", "unit", "status")
SEC_FIELDS = ("name", "value", "unit", "status", "operator", "limit", "meets_limit")


def _key(x):
    return (x["ad_variant_id"], x["scope"]["scope_id"])


def _eq(a, b, num=False):
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if num:
        return round(float(a), 2) == round(float(b), 2)
    return a == b


def main():
    store = loader.DatasetStore("dataset")
    reqs = loader.load_requests("dataset/sample_marketing_requests.csv")
    with open("dataset/sample_output.csv", encoding="utf-8", newline="") as f:
        gold = {r["case_id"]: json.loads(r["decision_metrics_json"]) for r in csv.DictReader(f)}

    row_tp = row_pred = row_gold = 0
    val_ok = val_total = 0
    field_ok = field_total = 0
    exact_cases = 0
    mismatches = defaultdict(list)

    for req in reqs:
        cid = req["case_id"]
        p_rows = metrics.compute_case_metrics(store, req)
        g_rows = gold[cid]
        pmap = {_key(x): x for x in p_rows}
        gmap = {_key(x): x for x in g_rows}
        row_pred += len(pmap)
        row_gold += len(gmap)
        case_ok = len(pmap) == len(gmap)

        for k, gr in gmap.items():
            if k not in pmap:
                case_ok = False
                mismatches["missing_row"].append(f"{cid} {k}")
                continue
            row_tp += 1
            pr = pmap[k]
            for side, fields, num_fields in (
                ("primary", PRIM_FIELDS, ("value",)),
                ("secondary", SEC_FIELDS, ("value", "limit")),
            ):
                for f in fields:
                    field_total += 1
                    gv, pv = gr[side].get(f), pr[side].get(f)
                    if f == "value":
                        val_total += 1
                    if _eq(pv, gv, num=(f in num_fields)):
                        field_ok += 1
                        if f == "value":
                            val_ok += 1
                    else:
                        case_ok = False
                        mismatches[f"{side}.{f}"].append(
                            f"{cid} {k} expected={gv!r} got={pv!r} (meta={pr['_meta']})"
                        )

        for k in pmap:
            if k not in gmap:
                case_ok = False
                mismatches["extra_row"].append(f"{cid} {k} (meta={pmap[k]['_meta']})")

        if case_ok:
            exact_cases += 1

    prec = row_tp / row_pred if row_pred else 0.0
    rec = row_tp / row_gold if row_gold else 0.0
    print(f"Exact metric cases : {exact_cases}/{len(reqs)}")
    print(f"Row P / R          : {row_tp}/{row_pred} ({prec:.4f}) / {row_tp}/{row_gold} ({rec:.4f})")
    print(f"Value matches      : {val_ok}/{val_total} ({val_ok/val_total:.4f})")
    print(f"All field matches  : {field_ok}/{field_total} ({field_ok/field_total:.4f})")
    print(f"Mismatch causes    : { {k: len(v) for k, v in sorted(mismatches.items())} }")
    for cause, items in sorted(mismatches.items()):
        print(f"\n  [{cause}] ({len(items)} total) example:\n    {items[0]}")
    sys.exit(0 if not mismatches else 1)


if __name__ == "__main__":
    main()
