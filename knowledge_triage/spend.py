"""Spend ledger with hard cap.

Every model call appends one JSON line to results/spend.jsonl. A configurable
USD cap aborts the run via SpendCapExceeded if the cumulative spend would
cross it.

Pricing is stored per (provider, model) and updated as needed. Subscription
models (Claude via Max-200) are recorded with cost=0 to track quota usage
without inflating the dollar tally.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass

from .secrets import repo_root

LEDGER_PATH = repo_root() / "experiments" / "results" / "spend.jsonl"
LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)


# USD per million tokens (input, output). Subscription models priced at 0.
# Numbers reflect public list prices as of May 2026 to the best of our
# knowledge. Verify against https://openai.com/api/pricing and
# https://www.anthropic.com/pricing before reporting cost numbers in a paper.
PRICING: dict[str, dict[str, tuple[float, float]]] = {
    "openai": {
        # GPT-5.x family (May-2026 generation)
        "gpt-5.5":            (1.25, 10.00),
        "gpt-5.5-pro":        (15.00, 120.00),
        "gpt-5.4":            (1.25, 10.00),
        "gpt-5.4-mini":       (0.25, 2.00),
        "gpt-5.4-nano":       (0.05, 0.40),
        "gpt-5-mini":         (0.25, 2.00),
        "gpt-5-nano":         (0.05, 0.40),
        "gpt-5":              (1.25, 10.00),
        # GPT-4.1 (legacy; still useful for cheap comparators)
        "gpt-4.1":            (2.00, 8.00),
        "gpt-4.1-mini":       (0.40, 1.60),
        "gpt-4.1-nano":       (0.10, 0.40),
        # GPT-4o (older; kept for back-compat)
        "gpt-4o":             (2.50, 10.00),
        "gpt-4o-mini":        (0.15, 0.60),
        # o-series reasoning
        "o4-mini":            (1.10, 4.40),
        "o3-mini":            (1.10, 4.40),
    },
    "anthropic": {
        "claude-opus-4-7":    (15.00, 75.00),
        "claude-sonnet-4-6":  (3.00, 15.00),
        "claude-haiku-4-5":   (1.00, 5.00),
    },
    "claude_code_sdk": {
        # Max-200 subscription — no per-token charge; cost = 0 by definition
        "claude-sonnet-4-6":  (0.0, 0.0),
        "claude-opus-4-7":    (0.0, 0.0),
        "claude-haiku-4-5":   (0.0, 0.0),
    },
    "passau": {
        # Academic gateway — no per-token charge
        "qwen3-next-80b-a3b-instruct": (0.0, 0.0),
        "qwen35-397b":                 (0.0, 0.0),
        "qwen36-35b":                  (0.0, 0.0),
        "gemma4-31b-it":               (0.0, 0.0),
        "octen-embedding-8b":          (0.0, 0.0),
        "qwen3-reranker-4b":           (0.0, 0.0),
    },
}


class SpendCapExceeded(RuntimeError):
    pass


@dataclass
class CallRecord:
    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    purpose: str
    transcript_id: str = ""


_lock = threading.Lock()
_state = {"total_usd": 0.0, "loaded": False}


def _bootstrap_total() -> None:
    if _state["loaded"]:
        return
    if LEDGER_PATH.exists():
        total = 0.0
        with LEDGER_PATH.open() as f:
            for line in f:
                try:
                    total += json.loads(line).get("cost_usd", 0.0)
                except json.JSONDecodeError:
                    continue
        _state["total_usd"] = total
    _state["loaded"] = True


def estimate_cost(provider: str, model: str, prompt_tokens: int, completion_tokens: int) -> float:
    pricing = PRICING.get(provider, {}).get(model)
    if pricing is None:
        return 0.0
    in_per_m, out_per_m = pricing
    return (prompt_tokens * in_per_m + completion_tokens * out_per_m) / 1_000_000.0


def record(rec: CallRecord, *, cap_usd: float = 30.0) -> None:
    """Append the call to the ledger. Raise if cap_usd would be exceeded."""
    with _lock:
        _bootstrap_total()
        new_total = _state["total_usd"] + rec.cost_usd
        if new_total > cap_usd:
            raise SpendCapExceeded(
                f"Spend cap ${cap_usd:.2f} would be exceeded "
                f"(current ${_state['total_usd']:.4f}, +${rec.cost_usd:.4f})"
            )
        _state["total_usd"] = new_total
        line = {
            "ts": time.time(),
            "provider": rec.provider,
            "model": rec.model,
            "prompt_tokens": rec.prompt_tokens,
            "completion_tokens": rec.completion_tokens,
            "cost_usd": rec.cost_usd,
            "purpose": rec.purpose,
            "transcript_id": rec.transcript_id,
        }
        with LEDGER_PATH.open("a") as f:
            f.write(json.dumps(line) + "\n")


def total_spent() -> float:
    with _lock:
        _bootstrap_total()
        return _state["total_usd"]


def summary() -> dict:
    with _lock:
        _bootstrap_total()
        by_provider: dict[str, dict] = {}
        if LEDGER_PATH.exists():
            with LEDGER_PATH.open() as f:
                for line in f:
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    p = rec["provider"]
                    if p not in by_provider:
                        by_provider[p] = {"calls": 0, "cost_usd": 0.0, "input_tokens": 0, "output_tokens": 0}
                    by_provider[p]["calls"] += 1
                    by_provider[p]["cost_usd"] += rec.get("cost_usd", 0.0)
                    by_provider[p]["input_tokens"] += rec.get("prompt_tokens", 0)
                    by_provider[p]["output_tokens"] += rec.get("completion_tokens", 0)
        return {
            "total_usd": _state["total_usd"],
            "by_provider": by_provider,
        }
