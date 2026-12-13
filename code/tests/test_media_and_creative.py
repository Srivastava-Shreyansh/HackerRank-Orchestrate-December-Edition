#!/usr/bin/env python3
"""Unit tests for multi-path carousel cells, persistent usage log, and grounded creative claims."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import creative  # noqa: E402
import media_inspector  # noqa: E402
import usage  # noqa: E402


class TestMediaAndCreative(unittest.TestCase):
    def test_01_split_media_paths_preserves_carousel_order(self):
        raw = "media/brand/frame-01.jpg\nmedia/brand/frame-02.jpg\n\nmedia/brand/frame-03.jpg\n"
        parts = media_inspector.split_media_paths(raw)
        self.assertEqual(parts, [
            "media/brand/frame-01.jpg",
            "media/brand/frame-02.jpg",
            "media/brand/frame-03.jpg",
        ])

    def test_02_persistent_usage_log_survives_cached_rerun(self):
        with tempfile.TemporaryDirectory() as td:
            log_path = os.path.join(td, "usage_log.jsonl")
            t1 = usage.UsageTracker(persistent_log_path=log_path)
            t1.record("google_gemini", "gemini-3.1-flash-lite", "test", 100, 50, tier="free_tier")
            # Second run makes 0 new calls (all cached)
            t2 = usage.UsageTracker(persistent_log_path=log_path)
            cum = t2.cumulative_summary(10)
            self.assertEqual(cum["total_calls"], 1)
            self.assertEqual(cum["total_input_tokens"], 100)
            self.assertEqual(cum["total_output_tokens"], 50)
            self.assertEqual(t2.summary(10)["total_calls"], 0)

    def test_03_creative_rec_never_invents_without_cache_or_segment(self):
        rec = creative.build_creative_rec_from_media(
            ad_variant_id="ad_test",
            media_entry=None,
            video_segments=[],
            fallback_copy="",
        )
        self.assertIsNone(rec)

    def test_04_creative_rec_cites_exact_video_segment_and_carousel_frame(self):
        rec_vid = creative.build_creative_rec_from_media(
            ad_variant_id="ad_vid",
            media_entry={"flagged": False, "data": {
                "asset_type": "video",
                "summary": "App screen.",
                "visible_text": ["Order ahead"],
                "key_elements": [],
                "opening_hook": "",
                "cta_shown": "",
                "confidence": "high",
            }},
            video_segments=[{
                "segment_report_id": "video-segment_99",
                "segment_start_ms": 3000,
                "segment_end_ms": 4000,
                "cta_clicks": 36,
            }],
        )
        self.assertEqual(rec_vid["source_id"], "video-segment_99")
        self.assertEqual(rec_vid["reference"], "00:03–00:04")

        # Carousel frame citation
        rec_car = creative.build_creative_rec_from_media(
            ad_variant_id="ad_car",
            media_entry={
                "flagged": False,
                "path": "dataset/media/chagee/tiramisu-teas-1-01.jpg",
                "data": {
                    "asset_type": "image",
                    "summary": "Single cup shown.",
                    "visible_text": ["Tiramisu Tea"],
                    "key_elements": [],
                    "opening_hook": "",
                    "cta_shown": "",
                    "confidence": "high",
                },
            },
            video_segments=[],
        )
        self.assertIn("frame", rec_car["element"])
        self.assertIn("tiramisu-teas-1-01.jpg", rec_car["reference"])


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TestMediaAndCreative)
    runner = unittest.TextTestRunner(verbosity=2)
    res = runner.run(suite)
    sys.exit(0 if res.wasSuccessful() else 1)
