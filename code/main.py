#!/usr/bin/env python3
"""
Entry point for HackerRank Orchestrate December 2026 ("Are the Campaigns Working?").

Pipeline:
  loader (read-only SQLite + CSV, strict as_of cutoff)
  -> constraints (deterministic validated extractor, sha256 cached; LLM false positives documented in README)
  -> metrics (deterministic primary & secondary metrics, pending=null, zero-denom=unavailable)
  -> allocator (deterministic global greedy, spill, ROI for net_value, constraint enforcement)
  -> verifier (independent hard-rule checker before writing)
  -> creative & comparisons (grounded strictly in cached Gemini media observations + video_segment_metrics + ab_tests)
  -> evidence_refs (deterministic as_of-aware citations)
  -> output.csv + code/evaluation/usage_report.md + code/evaluation/traces.jsonl
"""

from __future__ import annotations

import csv
import json
import os
import re
import sys
from typing import Any, Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import allocator  # noqa: E402
import constraints as constraints_mod  # noqa: E402
import creative  # noqa: E402
import evidence  # noqa: E402
import loader  # noqa: E402
import media_inspector  # noqa: E402
import metrics  # noqa: E402
import usage  # noqa: E402
import verifier  # noqa: E402

OUTPUT_HEADER = [
    "case_id",
    "allocations_json",
    "unallocated_budget_usd",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
    "rationale",
]

CREATIVE_ASK_RE = re.compile(
    r"(?:\b(?:propose|suggest|draft|sketch|design|recommend|revise|rewrite|edit|borrow|improve)\b[^.]{0,60}\b(?:opening|shot|scene|copy|sentence|message|line|angle|creative|idea|brief|visual|hook|cut|headline|cta)\b"
    r"|\bopening[- ]shot\s+test\b|\bnew\s+creative\b|\bcreative\s+(?:edit|idea|brief|recommendation)\b"
    r"|\btestable\s+sentence\b|\btwo-arm\b[^.]{0,40}\btest\b|\bdelivery-message\s+test\b)",
    re.IGNORECASE,
)
TEST_ASK_RE = re.compile(
    r"(?:\b(?:propose|draft|sketch|design|recommend|plan)\s+(?:an?|the|one)\s+(?:[\w-]+\s+){0,5}test\b"
    r"|\btestable\s+sentence\b|\bfollow-up\b|\bnext\s+test\b|\ba/b\s+test\b|\bsplit\s+test\b"
    r"|\bclean\s+comparison\b|\bwhat\s+to\s+test\b|\bwhat\s+should\s+a\s+follow-up\b|\btest\s+between\b)",
    re.IGNORECASE,
)


def _compact_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _lookup_media_entry(
    store: loader.DatasetStore,
    inspector: media_inspector.MediaInspector,
    ad_id: str,
) -> Optional[Dict[str, Any]]:
    ad = store.ads_by_id.get(ad_id)
    if not ad:
        return None
    parts = media_inspector.split_media_paths(ad.get("media_path"))
    if not parts:
        return None
    # Use the first frame/file in exact carousel order that has a valid cached observation
    for rel_p in parts:
        full_p = os.path.join(store.dataset_dir, rel_p)
        if not os.path.exists(full_p):
            continue
        digest = media_inspector.file_sha256(full_p)
        entry = inspector.cache.get(digest)
        if entry and entry.get("status") == "ok" and not entry.get("flagged"):
            return entry
    return None


def _build_grounded_creatives_and_tests(
    store: loader.DatasetStore,
    inspector: media_inspector.MediaInspector,
    req: Dict[str, str],
    mrows: List[Dict[str, Any]],
    allocs: List[Dict[str, Any]],
    unalloc: float,
    completed_comps: List[Dict[str, Any]],
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[str]]:
    q = req["question"]
    as_of = req["as_of"]
    asks_creative = bool(CREATIVE_ASK_RE.search(q))
    asks_test = bool(TEST_ASK_RE.search(q))
    notes: List[str] = []

    creative_recs: List[Dict[str, Any]] = []
    comparisons = list(completed_comps)

    # Choose focal ad: first funded ad if any, else first eligible ad
    focal_ad_id: Optional[str] = None
    focal_scope_id: Optional[str] = None
    focal_segments: List[Dict[str, Any]] = []
    if allocs:
        focal_ad_id = allocs[0]["ad_variant_id"]
        focal_scope_id = allocs[0]["scope"]["scope_id"]
    elif mrows:
        focal_ad_id = mrows[0]["ad_variant_id"]
        focal_scope_id = mrows[0]["scope"]["scope_id"]

    if focal_ad_id and focal_scope_id:
        for m in mrows:
            if m["ad_variant_id"] == focal_ad_id and m["scope"]["scope_id"] == focal_scope_id:
                for did in (m.get("_meta") or {}).get("delivery_ids", []):
                    focal_segments.extend(
                        loader.filter_reported_on_le(store.video_segments_by_delivery.get(did, []), as_of)
                    )

    if asks_creative and focal_ad_id:
        ad = store.ads_by_id.get(focal_ad_id, {})
        media_entry = _lookup_media_entry(store, inspector, focal_ad_id)
        rec = creative.build_creative_rec_from_media(
            ad_variant_id=focal_ad_id,
            media_entry=media_entry,
            video_segments=focal_segments,
            fallback_copy=ad.get("ad_copy") or "",
        )
        if rec is not None:
            creative_recs.append(rec)
        else:
            notes.append("no cached media observation or video segment available for creative rec")

    if asks_test and focal_ad_id:
        seg = creative.best_video_segment(focal_segments)
        if seg is not None:
            rng = creative.format_ms_range(int(seg["segment_start_ms"]), int(seg["segment_end_ms"]))
            arms = ["current opening", f"lead with {rng} segment"]
            varied = ["opening scene"]
        else:
            arms = [f"current {focal_ad_id} creative", "single-change variant"]
            varied = ["opening copy or visual hook"]

        # Extract explicit test cost only when stated verbatim as "$X per arm", "$X-per-arm", "$X for each arm", or "costs $X total"
        est_cost: Optional[float] = None
        m_per_arm = re.search(
            r"\$(\d+(?:\.\d+)?)(?:\s+of media)?[-\s]+(?:per|for each)[-\s]+arm\b",
            q,
            re.IGNORECASE,
        )
        m_total = re.search(r"costs?\s+\$(\d+(?:\.\d+)?)\s+total", q, re.IGNORECASE)
        if m_per_arm:
            est_cost = round(2.0 * float(m_per_arm.group(1)), 2)
        elif m_total:
            est_cost = round(float(m_total.group(1)), 2)

        prop = creative.build_proposed_test_fact_skeleton(
            available_for_test_usd=float(unalloc),
            estimated_cost_usd=est_cost,
            secondary_metric=req["secondary_metric"],
            secondary_operator=req["secondary_operator"],
            secondary_limit_pct=float(req["secondary_limit_pct"]),
            objective=req["objective"],
            arms=arms,
            varied=varied,
            held_fixed=["audience", "placement", "offer", "CTA", "spend per arm"],
            decision_rule=(
                f"Switch only if the variant improves {req['objective']} and "
                f"{req['secondary_metric']} stays {req['secondary_operator']} "
                f"{req['secondary_limit_pct']}% after both arms settle."
            ),
        )
        comparisons.append(prop)

    return creative_recs, comparisons, notes


def _build_rationale(
    req: Dict[str, str],
    allocs: List[Dict[str, Any]],
    unalloc: float,
    c_entry: Dict[str, Any],
    comparisons: List[Dict[str, Any]],
    creative_recs: List[Dict[str, Any]],
    notes: List[str],
) -> str:
    c = c_entry["constraints"]
    tags: List[str] = list(notes)
    if c.get("full_block_only"):
        tags.append("complete-block rule enforced")
    if c.get("min_confirmed_outcomes") is not None:
        tags.append(f"min {c['min_confirmed_outcomes']} confirmed outcomes enforced")
    if c_entry.get("flagged"):
        tags.append(f"flagged: {c_entry.get('flag_reason')}")
    if creative_recs:
        tags.append(f"{len(creative_recs)} grounded creative rec(s)")
    n_analyzed = sum(1 for x in comparisons if x.get("status") == "analyzed")
    n_proposed = sum(1 for x in comparisons if x.get("status") == "proposed")
    if n_analyzed:
        tags.append(f"{n_analyzed} completed A/B analyzed")
    if n_proposed:
        tags.append(f"{n_proposed} proposed A/B test(s)")

    suffix = f" ({'; '.join(tags)})" if tags else ""
    if not allocs:
        return (
            f"As of {req['as_of']}, no eligible ad met confirmed "
            f"{req['secondary_metric']} ({req['secondary_operator']} {req['secondary_limit_pct']}%) "
            f"and active constraints; left ${unalloc} unallocated.{suffix}"
        )
    parts = [f"{a['ad_variant_id']} in {a['scope']['scope_id']} (${a['allocation_usd']})" for a in allocs]
    return (
        f"As of {req['as_of']} ({req['objective']}, limit {req['secondary_metric']} "
        f"{req['secondary_operator']} {req['secondary_limit_pct']}%): funded {', '.join(parts)}; "
        f"${unalloc} unallocated.{suffix}"
    )


BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def run_pipeline(
    dataset_dir: str = "dataset",
    requests_csv: str = "dataset/marketing_requests.csv",
    output_csv: str = "output.csv",
    usage_report_md: Optional[str] = None,
    trace_jsonl: Optional[str] = None,
    use_llm_constraints: bool = False,  # deterministic per Option A decision
) -> Dict[str, Any]:
    if usage_report_md is None:
        usage_report_md = os.path.join(BASE_DIR, "evaluation", "usage_report.md")
    if trace_jsonl is None:
        trace_jsonl = os.path.join(BASE_DIR, "evaluation", "traces.jsonl")
    store = loader.DatasetStore(dataset_dir)
    requests = loader.load_requests(requests_csv)
    tracker = usage.UsageTracker(
        persistent_log_path=os.path.join(BASE_DIR, "cache", "usage_log.jsonl")
    )
    extractor = constraints_mod.ConstraintExtractor(
        cache_path=os.path.join(BASE_DIR, "cache", "constraints_det_cache.json"),
        use_llm=use_llm_constraints,
        tracker=tracker,
    )
    inspector = media_inspector.MediaInspector(
        cache_path=os.path.join(BASE_DIR, "cache", "media_cache.json"),
        model="gemini-3.1-flash-lite",
        tracker=tracker,
    )

    crashes: List[str] = []
    verifier_rejections: List[str] = []
    flagged_cases: List[str] = []
    rows_out: List[Dict[str, Any]] = []
    traces: List[Dict[str, Any]] = []

    creative_asked = creative_filled = 0
    test_asked = test_filled = 0

    for req in requests:
        cid = req["case_id"]
        try:
            c_entry = extractor.extract(req["question"])
            if c_entry.get("flagged"):
                flagged_cases.append(cid)

            mrows = metrics.compute_case_metrics(store, req)
            allocs, unalloc, pub_metrics = allocator.allocate_case(
                store, req, mrows, constraints=c_entry["constraints"]
            )
            errs = verifier.verify_plan(store, req, allocs, unalloc, pub_metrics)
            if errs:
                verifier_rejections.extend(errs)

            completed_comps = evidence.build_completed_comparisons(store, req, mrows)
            creative_recs, comparisons, extra_notes = _build_grounded_creatives_and_tests(
                store, inspector, req, mrows, allocs, unalloc, completed_comps
            )
            refs = evidence.build_evidence_refs(store, req, mrows, allocs, comparisons)
            rationale = _build_rationale(req, allocs, unalloc, c_entry, comparisons, creative_recs, extra_notes)

            if CREATIVE_ASK_RE.search(req["question"]):
                creative_asked += 1
                if creative_recs:
                    creative_filled += 1
            if TEST_ASK_RE.search(req["question"]):
                test_asked += 1
                if any(x.get("status") == "proposed" for x in comparisons):
                    test_filled += 1

            rows_out.append({
                "case_id": cid,
                "allocations_json": _compact_json(allocs),
                "unallocated_budget_usd": unalloc,
                "decision_metrics_json": _compact_json(pub_metrics),
                "creative_recommendations_json": _compact_json(creative_recs),
                "comparisons_json": _compact_json(comparisons),
                "evidence_refs_json": _compact_json(refs),
                "rationale": rationale,
            })

            traces.append({
                "case_id": cid,
                "as_of": req["as_of"],
                "objective": req["objective"],
                "budget_usd": float(req["budget_usd"]),
                "constraint_source": c_entry["source"],
                "constraints": c_entry["constraints"],
                "constraint_flagged": bool(c_entry.get("flagged")),
                "flag_reason": c_entry.get("flag_reason"),
                "eligible_scopes": [s["scope_id"] for s in store.get_eligible_scopes(cid)],
                "allocations": allocs,
                "unallocated_budget_usd": unalloc,
                "creative_recs_count": len(creative_recs),
                "comparisons_count": len(comparisons),
                "evidence_refs_count": len(refs),
                "verifier_errors": errs,
            })
        except Exception as exc:
            crashes.append(f"{cid}: {type(exc).__name__}: {exc}")

    extractor.save_cache()

    if crashes:
        raise RuntimeError(f"Pipeline crashed on {len(crashes)} cases: {crashes[:5]}")
    if verifier_rejections:
        raise RuntimeError(
            f"Verifier rejected {len(verifier_rejections)} violations: {verifier_rejections[:5]}"
        )

    with open(output_csv, mode="w", encoding="utf-8", newline="\n") as f:
        writer = csv.DictWriter(f, fieldnames=OUTPUT_HEADER, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows_out)

    os.makedirs(os.path.dirname(trace_jsonl), exist_ok=True)
    with open(trace_jsonl, mode="w", encoding="utf-8", newline="\n") as f:
        for tr in traces:
            f.write(json.dumps(tr, ensure_ascii=False) + "\n")

    run_mode = "hybrid (deterministic constraints/metrics/allocator + cached gemini-3.1-flash-lite media)"
    tracker.write_markdown(usage_report_md, len(rows_out), run_mode)

    return {
        "total_cases": len(rows_out),
        "run_mode": run_mode,
        "crashes": len(crashes),
        "verifier_rejections": len(verifier_rejections),
        "flagged_cases": len(flagged_cases),
        "flagged_case_ids": flagged_cases[:20],
        "creative_coverage": f"{creative_filled}/{creative_asked}",
        "proposed_test_coverage": f"{test_filled}/{test_asked}",
        "output_csv": output_csv,
        "usage_report_md": usage_report_md,
        "trace_jsonl": trace_jsonl,
    }


if __name__ == "__main__":
    req_path = sys.argv[1] if len(sys.argv) > 1 else "dataset/marketing_requests.csv"
    out_path = sys.argv[2] if len(sys.argv) > 2 else "output.csv"
    summary = run_pipeline("dataset", req_path, out_path)
    print(json.dumps(summary, indent=2))
