#!/usr/bin/env python3
"""
Resumable batch media inspector for all assets referenced by eligible ads.

- Caches by sha256(file_bytes) in code/cache/media_cache.json (skips already inspected assets).
- Lists every missing file and every failed asset explicitly (never silently skipped).
- Logs real API token usage & cost to code/evaluation/media_usage_report.md.
- Reports exact ok / failed / low_confidence / missing counts.
"""

from __future__ import annotations

import json
import os
import sys
from typing import List, Set

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import loader  # noqa: E402
import media_inspector  # noqa: E402
import usage  # noqa: E402


def _collect_needed_paths(store: loader.DatasetStore) -> List[str]:
    seen = set()
    ordered: List[str] = []
    for csv_path in ("dataset/sample_marketing_requests.csv", "dataset/marketing_requests.csv"):
        if not os.path.exists(csv_path):
            continue
        for req in loader.load_requests(csv_path):
            for sc in store.get_eligible_scopes(req["case_id"]):
                for d in store.deliveries_by_scope.get(sc["scope_id"], []):
                    ad = store.ads_by_id.get(d["ad_id"])
                    if ad and ad.get("media_path"):
                        for p in media_inspector.split_media_paths(ad["media_path"]):
                            if p not in seen:
                                seen.add(p)
                                ordered.append(p)
    return ordered


def main() -> None:
    store = loader.DatasetStore("dataset")
    needed = _collect_needed_paths(store)
    tracker = usage.UsageTracker()
    inspector = media_inspector.MediaInspector(
        cache_path="code/cache/media_cache.json",
        model="gemini-3.1-flash-lite",
        tracker=tracker,
    )

    ok_count = 0
    failed_list: List[str] = []
    missing_list: List[str] = []
    low_conf_list: List[str] = []
    cached_hits = 0

    print(f"Total unique needed media paths: {len(needed)}", flush=True)
    for idx, rel_path in enumerate(needed, 1):
        full_path = os.path.join("dataset", rel_path)
        if not os.path.exists(full_path):
            missing_list.append(rel_path)
            print(f"  [{idx}/{len(needed)}] MISSING: {rel_path}", flush=True)
            continue

        digest = media_inspector.file_sha256(full_path)
        was_cached = digest in inspector.cache
        res = inspector.inspect(full_path)
        if was_cached:
            cached_hits += 1

        if res["status"] == "ok":
            ok_count += 1
            conf = (res.get("data") or {}).get("confidence")
            if conf == "low":
                low_conf_list.append(rel_path)
        else:
            failed_list.append(f"{rel_path}: {res.get('flag_reason')}")
            print(f"  [{idx}/{len(needed)}] FAILED: {rel_path} -> {res.get('flag_reason')}", flush=True)

        if idx % 10 == 0 or idx == len(needed):
            print(
                f"  progress: {idx}/{len(needed)} | ok={ok_count} failed={len(failed_list)} "
                f"missing={len(missing_list)} low_conf={len(low_conf_list)} cached={cached_hits}",
                flush=True,
            )

    tracker.write_markdown(
        "code/evaluation/media_usage_report.md",
        len(needed),
        "media_inspection:gemini-3.1-flash-lite",
    )

    summary = {
        "total_needed_paths": len(needed),
        "ok": ok_count,
        "cached_hits": cached_hits,
        "failed": len(failed_list),
        "failed_assets": failed_list,
        "missing": len(missing_list),
        "missing_assets": missing_list,
        "low_confidence": len(low_conf_list),
        "low_confidence_assets": low_conf_list,
        "usage": tracker.summary(len(needed)),
    }
    print("\n=== MEDIA BATCH SUMMARY ===")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
