#!/usr/bin/env python3
"""
Creative recommendation and proposed A/B test builder.

Design contract:
- ALL numbers, costs, available test budgets, dates, and meets_limit checks come from CODE.
- The LLM (via MediaInspector cache) ONLY describes what is in the creative and drafts
  the proposed_change / reason / decision_rule text.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


def best_video_segment(segments: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Pick the highest-engagement video segment strictly by cta_clicks (code only)."""
    if not segments:
        return None
    return max(
        segments,
        key=lambda s: (int(s.get("cta_clicks") or 0), -(int(s.get("segment_start_ms") or 0))),
    )


def format_ms_range(start_ms: int, end_ms: int) -> str:
    def _fmt(ms: int) -> str:
        sec = int(round(ms / 1000.0))
        return f"{sec // 60:02d}:{sec % 60:02d}"
    return f"{_fmt(start_ms)}–{_fmt(end_ms)}"


def build_proposed_test_fact_skeleton(
    available_for_test_usd: float,
    estimated_cost_usd: Optional[float],
    secondary_metric: str,
    secondary_operator: str,
    secondary_limit_pct: float,
    objective: str,
    arms: List[str],
    varied: List[str],
    held_fixed: List[str],
    decision_rule: str,
    fits_deadline: Optional[bool] = None,
) -> Dict[str, Any]:
    """Assemble a proposed A/B comparison with code-computed budget feasibility."""
    obj: Dict[str, Any] = {
        "status": "proposed",
        "comparison_id": None,
        "arms": arms,
        "varied": varied,
        "held_fixed": held_fixed,
        "decision_rule": decision_rule or (
            f"Switch only if the edit improves {objective} and {secondary_metric} "
            f"stays {secondary_operator} {secondary_limit_pct}% after both arms settle."
        ),
    }
    if estimated_cost_usd is not None:
        est = round(float(estimated_cost_usd), 2)
        avail = round(float(available_for_test_usd), 2)
        obj["estimated_cost_usd"] = int(est) if est.is_integer() else est
        obj["available_for_test_usd"] = int(avail) if avail.is_integer() else avail
        obj["fits_budget"] = est <= avail
    if fits_deadline is not None:
        obj["fits_deadline"] = bool(fits_deadline)
    return obj


def build_creative_rec_from_media(
    ad_variant_id: str,
    media_entry: Optional[Dict[str, Any]],
    video_segments: List[Dict[str, Any]],
    fallback_copy: str = "",
) -> Optional[Dict[str, Any]]:
    """
    Build one grounded creative_recommendations_json item using code-selected segment
    timestamps and validated media inspection facts.
    """
    seg = best_video_segment(video_segments)
    data = (media_entry or {}).get("data") if media_entry and not media_entry.get("flagged") else None

    if seg is not None:
        ref = format_ms_range(int(seg["segment_start_ms"]), int(seg["segment_end_ms"]))
        seg_id = seg["segment_report_id"]
        if data:
            vtext = ", ".join(f'"{t}"' for t in data.get("visible_text", [])[:2])
            detail = f"Open with the high-CTR segment ({ref}, {seg.get('cta_clicks', 0)} CTA clicks)"
            if vtext:
                detail += f" featuring {vtext}."
            else:
                detail += f". Visual context: {data['summary']}"
        else:
            detail = f"Test opening with the highest-CTA segment ({ref}, {seg.get('cta_clicks', 0)} CTA clicks)."
        return {
            "ad_variant_id": ad_variant_id,
            "element": "video opening",
            "reference": ref,
            "proposed_change": detail,
            "reason": f"Segment {seg_id} logged {seg.get('cta_clicks', 0)} CTA clicks (highest in the linked video).",
            "source_id": seg_id,
        }

    if data is not None:
        vtext = data.get("visible_text", [])
        frame_path = (media_entry or {}).get("path", "")
        is_carousel = bool(frame_path) and ("-0" in frame_path)
        if is_carousel:
            base_name = frame_path.replace("\\", "/").split("/")[-1]
            ref = f"{base_name}: {vtext[0]}" if vtext else base_name
            element = "carousel frame"
        else:
            ref = vtext[0] if vtext else (data.get("cta_shown") or "visual creative")
            element = "visual creative"
        return {
            "ad_variant_id": ad_variant_id,
            "element": element,
            "reference": ref,
            "proposed_change": f"Test a focused variant highlighting the primary proof point ({data['summary']}).",
            "reason": f"Grounded in cached {data['asset_type']} observation ({frame_path or ad_variant_id}).",
            "source_id": ad_variant_id,
        }

    if fallback_copy:
        return {
            "ad_variant_id": ad_variant_id,
            "element": "primary copy",
            "reference": fallback_copy[:100],
            "proposed_change": "Test a clearer eligibility/value opener while holding CTA, audience, and offer fixed.",
            "reason": "Copy-only creative review (media asset not inspected).",
            "source_id": ad_variant_id,
        }
    return None
