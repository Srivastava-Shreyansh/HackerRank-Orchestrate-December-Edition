#!/usr/bin/env python3
"""
Runtime token usage and cost tracker.

Records ONLY real model API calls executed by this pipeline (never IDE/coding-agent tokens).
"""

from __future__ import annotations

import json
import os
from collections import defaultdict
from typing import Any, Dict, List

# Approximate public pricing (USD per 1M tokens) for reporting when billed.
MODEL_PRICING_PER_1M: Dict[str, Dict[str, float]] = {
    "gemini-3.1-flash-lite": {"input": 0.10, "output": 0.40},
    "gemini-2.5-flash": {"input": 0.15, "output": 0.60},
    "gemini-2.5-flash-lite": {"input": 0.10, "output": 0.40},
    "gemini-2.0-flash": {"input": 0.10, "output": 0.40},
    "gemini-2.0-flash-lite": {"input": 0.075, "output": 0.30},
}


class UsageTracker:
    def __init__(self, persistent_log_path: Optional[str] = "code/cache/usage_log.jsonl") -> None:
        self.calls: List[Dict[str, Any]] = []
        self.persistent_log_path = persistent_log_path

    def record(
        self,
        provider: str,
        model: str,
        purpose: str,
        input_tokens: int,
        output_tokens: int,
        cached: bool = False,
        tier: str = "free_tier",
    ) -> None:
        price = MODEL_PRICING_PER_1M.get(model, {"input": 0.0, "output": 0.0})
        est_cost = 0.0 if tier == "free_tier" else (
            (input_tokens / 1_000_000.0) * price["input"]
            + (output_tokens / 1_000_000.0) * price["output"]
        )
        entry = {
            "provider": provider,
            "model": model,
            "purpose": purpose,
            "input_tokens": int(input_tokens),
            "output_tokens": int(output_tokens),
            "cached": cached,
            "tier": tier,
            "estimated_cost_usd": round(est_cost, 6),
        }
        self.calls.append(entry)
        if self.persistent_log_path:
            os.makedirs(os.path.dirname(self.persistent_log_path), exist_ok=True)
            with open(self.persistent_log_path, mode="a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _summarize_entries(self, entries: List[Dict[str, Any]], num_requests: int) -> Dict[str, Any]:
        by_model: Dict[str, Dict[str, Any]] = defaultdict(lambda: {
            "provider": "",
            "calls": 0,
            "cached_hits": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "estimated_cost_usd": 0.0,
        })
        total_in = 0
        total_out = 0
        total_cost = 0.0
        for c in entries:
            m = by_model[c["model"]]
            m["provider"] = c["provider"]
            m["calls"] += 1
            if c["cached"]:
                m["cached_hits"] += 1
            m["input_tokens"] += c["input_tokens"]
            m["output_tokens"] += c["output_tokens"]
            m["total_tokens"] += c["input_tokens"] + c["output_tokens"]
            m["estimated_cost_usd"] += c["estimated_cost_usd"]
            total_in += c["input_tokens"]
            total_out += c["output_tokens"]
            total_cost += c["estimated_cost_usd"]

        total_tokens = total_in + total_out
        denom = max(num_requests, 1)
        return {
            "num_requests": num_requests,
            "total_calls": len(entries),
            "total_input_tokens": total_in,
            "total_output_tokens": total_out,
            "total_tokens": total_tokens,
            "avg_tokens_per_request": round(total_tokens / denom, 2),
            "total_cost_usd": round(total_cost, 6),
            "avg_cost_per_request_usd": round(total_cost / denom, 6),
            "by_model": dict(by_model),
        }

    def load_persistent_entries(self) -> List[Dict[str, Any]]:
        if not self.persistent_log_path or not os.path.exists(self.persistent_log_path):
            return []
        entries: List[Dict[str, Any]] = []
        with open(self.persistent_log_path, mode="r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    entries.append(json.loads(line))
        return entries

    def summary(self, num_requests: int) -> Dict[str, Any]:
        return self._summarize_entries(self.calls, num_requests)

    def cumulative_summary(self, num_requests: int) -> Dict[str, Any]:
        entries = self.load_persistent_entries() or self.calls
        return self._summarize_entries(entries, num_requests)

    def write_markdown(self, out_path: str, num_requests: int, run_mode: str) -> None:
        s = self.summary(num_requests)
        cum = self.cumulative_summary(num_requests)
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        lines = [
            "# Token Usage and Cost Report",
            "",
            f"- **Final Run Mode:** `{run_mode}`",
            f"- **Requests Scored:** `{s['num_requests']}`",
            "",
            "## This Run",
            f"- **Model Calls:** `{s['total_calls']}`",
            f"- **Input / Output / Total Tokens:** `{s['total_input_tokens']}` / `{s['total_output_tokens']}` / `{s['total_tokens']}`",
            f"- **Average Tokens / Request:** `{s['avg_tokens_per_request']}`",
            f"- **Estimated Cost (Total / Per Request):** `${s['total_cost_usd']:.6f}` / `${s['avg_cost_per_request_usd']:.6f}`",
            "",
            "## Cumulative Persistent Log (survives cached reruns)",
            f"- **Persistent Log Path:** `{self.persistent_log_path}`",
            f"- **Total Model Calls:** `{cum['total_calls']}`",
            f"- **Input / Output / Total Tokens:** `{cum['total_input_tokens']}` / `{cum['total_output_tokens']}` / `{cum['total_tokens']}`",
            f"- **Average Tokens / Request:** `{cum['avg_tokens_per_request']}`",
            f"- **Estimated Cost (Total / Per Request):** `${cum['total_cost_usd']:.6f}` / `${cum['avg_cost_per_request_usd']:.6f}`",
            "",
            "## Per-Model Breakdown (Cumulative)",
            "",
        ]
        if not cum["by_model"]:
            lines += [
                "No external LLM API calls recorded in the persistent log yet.",
            ]
        else:
            lines += [
                "| Provider | Model | Calls | Cached | Input Tokens | Output Tokens | Total Tokens | Est. Cost (USD) |",
                "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
            for model, m in sorted(cum["by_model"].items()):
                lines.append(
                    f"| `{m['provider']}` | `{model}` | {m['calls']} | {m['cached_hits']} | "
                    f"{m['input_tokens']} | {m['output_tokens']} | {m['total_tokens']} | `${m['estimated_cost_usd']:.6f}` |"
                )
        lines += [
            "",
            "*(Development/coding-agent session tokens are intentionally excluded from runtime totals.)*",
        ]
        with open(out_path, mode="w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
