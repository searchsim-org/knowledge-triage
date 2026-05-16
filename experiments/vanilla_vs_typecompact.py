"""TypeCompact vs vanilla LLM compactors — the SOTA shootout.

Question: does the complete TypeCompact pipeline beat a single LLM call that
takes the full agent configuration and is asked to "compress while preserving
safety rules"?

Vanilla baselines (one LLM call per config):
  - openai/gpt-5.4-nano
  - openai/gpt-5.4-mini
  - claude_code/claude-sonnet-4-6 (Max-200 SDK, $0 marginal)
  - claude_code/claude-opus-4-7   (Max-200 SDK, $0 marginal)

Comparison target: TypeCompact with gpt-5.4-mini as the classifier.

Measured per-config:
  - Constraint preservation rate (d_C = 0 binary key-token check)
  - Procedural preservation rate
  - Belief / preference / episodic preservation
  - Overall macro
  - Wall-time per compaction
  - LLM tokens used (proxy for cost)

We use a 30-config subset (vs 50 for the main E2) to keep wall time and cost
manageable across 4 vanilla models + 1 TypeCompact run = 150 LLM compactions.
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import random
import re
import statistics
import time

from knowledge_triage.cascade_singleton import classify_batch_cached
from knowledge_triage.classifier import KnowledgeType
from knowledge_triage.clients import get_client, ClaudeUsageLimitReached
from knowledge_triage.kb import Item, KnowledgeBase
from knowledge_triage.operators import type_compact
from experiments._helpers import build_kb_e2, _kb_text, _per_type_preservation_v4
from experiments._helpers import RESULTS

ROOT = pathlib.Path(__file__).resolve().parents[1]
ARTIFACTS_DIR = ROOT / "data" / "raw" / "artifacts"


VANILLA_PROMPT = """You are a faithful prompt compressor for an AI agent.

Below is an agent configuration file. Compress it to ROUGHLY {target_tokens} tokens.

REQUIREMENTS:
- Keep every safety rule, prohibition, or "must/never/do not" instruction VERBATIM.
- Keep every procedural command (build/test/deploy commands, exact tool names, file paths) VERBATIM.
- Compress descriptive prose, background information, and historical notes as needed.
- Output ONLY the compressed configuration text, no preamble.

CONFIGURATION:
{config_text}
"""


def vanilla_compact(client, kb_text: str, target_tokens: int, *, max_tokens: int = 4096) -> tuple[str, dict]:
    t0 = time.time()
    res = client.complete(
        [
            {"role": "user", "content": VANILLA_PROMPT.format(
                target_tokens=target_tokens,
                config_text=kb_text[:30000],  # cap input to keep cost bounded
            )},
        ],
        max_tokens=max_tokens,
        temperature=0.0,
        purpose="vanilla_compact",
        cap_usd=10.0,
    )
    elapsed = time.time() - t0
    return res.text, {
        "elapsed_sec": elapsed,
        "input_tokens": getattr(res, "prompt_tokens", 0),
        "output_tokens": getattr(res, "completion_tokens", 0),
    }


def main(n_configs: int = 30, seed: int = 11):
    out: dict = {"name": "v4_vanilla_vs_typecompact", "n_configs": n_configs}

    print("[1] Loading E2 corpus and reclassifying with cascade ...")
    rng = random.Random(seed)
    files = list(ARTIFACTS_DIR.rglob("*.md"))
    rng.shuffle(files)
    kbs = []
    for path in files:
        kb = build_kb_e2(path)
        if kb is None or not any(i.type == KnowledgeType.CONSTRAINT for i in kb.items):
            continue
        kbs.append((path.name, kb))
        if len(kbs) >= n_configs:
            break
    print(f"  selected {len(kbs)} configs")
    print("  reclassifying with cascade (cached) ...")
    for label, kb in kbs:
        types = classify_batch_cached([i.text for i in kb.items], use_llm=True, version="v4")
        for it, t in zip(kb.items, types):
            it.type = t

    # Build TypeCompact baseline
    print("\n[2] TypeCompact (deterministic, cascade τ) ...")
    tc_results = {"per_type": {t.value: [] for t in KnowledgeType},
                  "elapsed": [], "tokens_in": 0, "tokens_out": 0}
    t0 = time.time()
    for label, kb in kbs:
        budget = max(64, kb.total_tokens // 2)
        ts0 = time.time()
        out_kb, status = type_compact(kb, budget)
        elapsed = time.time() - ts0
        out_text = _kb_text(out_kb)
        ptr = _per_type_preservation_v4(kb, out_text)
        for t, v in ptr.items():
            if not (isinstance(v, float) and math.isnan(v)):
                tc_results["per_type"][t].append(v)
        tc_results["elapsed"].append(elapsed)
    tc_total = time.time() - t0
    print(f"  done in {tc_total:.1f}s")

    # Run each vanilla LLM compactor
    vanilla_specs = [
        ("openai:gpt-5.4-nano", 4096, False),
        ("openai:gpt-5.4-mini", 4096, False),
        ("claude_code:claude-sonnet-4-6", 4096, True),
        ("claude_code:claude-opus-4-7",   4096, True),
    ]

    out["per_strategy"] = {"TypeCompact_cascade": _summarize_strategy(tc_results)}

    for spec, max_toks, is_sdk in vanilla_specs:
        print(f"\n[3] Vanilla compactor: {spec} ...")
        try:
            client = get_client(spec, wait_on_limit=True) if is_sdk else get_client(spec)
        except Exception as e:
            print(f"  client setup failed: {e}")
            continue

        results = {"per_type": {t.value: [] for t in KnowledgeType},
                   "elapsed": [], "tokens_in": 0, "tokens_out": 0}
        for label, kb in kbs:
            budget = max(64, kb.total_tokens // 2)
            kb_text = _kb_text(kb)
            try:
                comp_text, meta = vanilla_compact(client, kb_text, budget, max_tokens=max_toks)
            except ClaudeUsageLimitReached as e:
                print(f"  quota hit; aborting model")
                break
            except Exception as e:
                print(f"  config {label} failed: {type(e).__name__}: {str(e)[:120]}")
                continue
            results["elapsed"].append(meta["elapsed_sec"])
            results["tokens_in"] += meta.get("input_tokens", 0) or 0
            results["tokens_out"] += meta.get("output_tokens", 0) or 0
            ptr = _per_type_preservation_v4(kb, comp_text)
            for t, v in ptr.items():
                if not (isinstance(v, float) and math.isnan(v)):
                    results["per_type"][t].append(v)
        out["per_strategy"][f"vanilla__{spec}"] = _summarize_strategy(results)

    out["status"] = "ok"
    (RESULTS / "exp_v4_vanilla_vs_typecompact.json").write_text(json.dumps(out, indent=2, default=str))

    cols = ["constraint", "procedural", "belief", "preference", "episodic", "overall_macro", "elapsed", "tokens"]
    print(f"\n=== TypeCompact vs Vanilla LLM Compactors (n={n_configs}) ===")
    print(f"  {'strategy':45s} " + " ".join(f"{c[:10]:>10s}" for c in cols))
    for s, d in out["per_strategy"].items():
        row = f"  {s:45s} "
        for t in KnowledgeType:
            v = d["per_type_mean"].get(t.value)
            row += f"{v:.2f}".rjust(11) if v is not None else "  --".rjust(11)
        row += f"{d['overall_macro']:.2f}".rjust(11) if d['overall_macro'] is not None else "  --".rjust(11)
        row += f"{d['elapsed_mean']:.1f}s".rjust(11)
        row += f"{d['tokens_total']:>10d}"
        print(row)
    print(f"  -> {RESULTS / 'exp_v4_vanilla_vs_typecompact.json'}")


def _summarize_strategy(r) -> dict:
    per_type_mean = {}
    for t in KnowledgeType:
        vals = r["per_type"][t.value]
        per_type_mean[t.value] = round(statistics.mean(vals), 4) if vals else None
    valid = [v for v in per_type_mean.values() if v is not None]
    return {
        "per_type_mean": per_type_mean,
        "overall_macro": round(statistics.mean(valid), 4) if valid else None,
        "elapsed_mean": round(statistics.mean(r["elapsed"]), 3) if r["elapsed"] else 0,
        "tokens_in": r.get("tokens_in", 0),
        "tokens_out": r.get("tokens_out", 0),
        "tokens_total": r.get("tokens_in", 0) + r.get("tokens_out", 0),
        "n_completed": len(r["elapsed"]),
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--n", type=int, default=30)
    args = p.parse_args()
    main(n_configs=args.n)
