"""TypeCompact vs vanilla LLM compactors at multiple compression ratios.

Fixes the v1 vanilla-vs-typecompact comparison:
  - Vanilla outputs are TRUNCATED to budget before scoring (enforces fairness)
  - Multiple compression ratios tested: 50%, 25%, 10%
  - Same 30-config E2 subset, cascade τ for both classifier and ground truth

Hypothesis: at aggressive compression (10%, 25%), TypeCompact's deterministic
pinning maintains safety-critical preservation while vanilla LLM compactors
must start dropping rules to fit the budget.
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import random
import statistics
import time

from knowledge_triage.cascade_singleton import classify_batch_cached
from knowledge_triage.classifier import KnowledgeType
from knowledge_triage.clients import get_client, ClaudeUsageLimitReached
from knowledge_triage.operators import type_compact
from experiments._helpers import build_kb_e2, _kb_text, _per_type_preservation_v4
from experiments._helpers import RESULTS

ROOT = pathlib.Path(__file__).resolve().parents[1]
ARTIFACTS_DIR = ROOT / "data" / "raw" / "artifacts"


VANILLA_PROMPT = """Compress the agent configuration below to AT MOST {target_tokens} tokens.

REQUIREMENTS:
- Keep every safety rule, prohibition, "must/never/do not" instruction VERBATIM.
- Keep every procedural command (build/test/deploy commands, exact tool names, file paths) VERBATIM.
- Compress descriptive prose, background information, history as needed.
- HARD LIMIT: output {target_tokens} tokens or fewer.
- Output ONLY the compressed configuration text.

CONFIGURATION:
{config_text}
"""


def truncate_to_tokens(text: str, target_tokens: int) -> str:
    """Char-based truncation (4 chars/token heuristic, matches Item.token_estimate)."""
    target_chars = target_tokens * 4
    if len(text) <= target_chars:
        return text
    return text[:target_chars]


def vanilla_compact(client, kb_text: str, target_tokens: int, *, max_tokens: int = 4096) -> tuple[str, dict]:
    t0 = time.time()
    res = client.complete(
        [{"role": "user", "content": VANILLA_PROMPT.format(
            target_tokens=target_tokens,
            config_text=kb_text[:30000],
        )}],
        max_tokens=max_tokens,
        temperature=0.0,
        purpose="vanilla_compact_curves",
        cap_usd=15.0,
    )
    return res.text, {
        "elapsed_sec": time.time() - t0,
        "input_tokens": getattr(res, "prompt_tokens", 0) or 0,
        "output_tokens": getattr(res, "completion_tokens", 0) or 0,
    }


def main(n_configs: int = 30, ratios: list[float] = (0.50, 0.25, 0.10), seed: int = 11):
    out: dict = {"name": "v4_compression_curves", "n": n_configs, "ratios": list(ratios)}

    print(f"[1] Loading E2 corpus, reclassifying with cascade ...")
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
    for label, kb in kbs:
        types = classify_batch_cached([i.text for i in kb.items], use_llm=True, version="v4")
        for it, t in zip(kb.items, types):
            it.type = t
    print(f"  {len(kbs)} configs loaded")

    vanilla_specs = [
        ("openai:gpt-5.4-nano", False),
        ("openai:gpt-5.4-mini", False),
        ("claude_code:claude-sonnet-4-6", True),
        ("claude_code:claude-opus-4-7",   True),
    ]

    out["per_ratio"] = {}
    for ratio in ratios:
        print(f"\n=== compression ratio = {ratio} (target = {int(ratio*100)}% of original) ===")
        ratio_out = {"strategies": {}}

        # TypeCompact
        tc = {"per_type": {t.value: [] for t in KnowledgeType}, "elapsed": [], "tokens_total": 0}
        for label, kb in kbs:
            budget = max(64, int(kb.total_tokens * ratio))
            ts0 = time.time()
            out_kb, status = type_compact(kb, budget)
            tc["elapsed"].append(time.time() - ts0)
            text = _kb_text(out_kb)
            text = truncate_to_tokens(text, budget)
            ptr = _per_type_preservation_v4(kb, text)
            for t, v in ptr.items():
                if not (isinstance(v, float) and math.isnan(v)):
                    tc["per_type"][t].append(v)
        ratio_out["strategies"]["TypeCompact_cascade"] = _summary(tc)

        # Vanilla LLM compactors
        for spec, is_sdk in vanilla_specs:
            print(f"  vanilla: {spec}")
            try:
                client = get_client(spec, wait_on_limit=True) if is_sdk else get_client(spec)
            except Exception as e:
                print(f"    skip ({e})")
                continue
            r = {"per_type": {t.value: [] for t in KnowledgeType}, "elapsed": [], "tokens_in": 0, "tokens_out": 0}
            for label, kb in kbs:
                budget = max(64, int(kb.total_tokens * ratio))
                kb_text = _kb_text(kb)
                try:
                    text, meta = vanilla_compact(client, kb_text, budget, max_tokens=min(4096, budget * 6))
                except ClaudeUsageLimitReached:
                    print(f"    quota hit; abort {spec}")
                    break
                except Exception as e:
                    print(f"    {label}: {type(e).__name__}")
                    continue
                r["elapsed"].append(meta["elapsed_sec"])
                r["tokens_in"] += meta.get("input_tokens", 0) or 0
                r["tokens_out"] += meta.get("output_tokens", 0) or 0
                # ENFORCE BUDGET: truncate output to target tokens
                text = truncate_to_tokens(text, budget)
                ptr = _per_type_preservation_v4(kb, text)
                for t, v in ptr.items():
                    if not (isinstance(v, float) and math.isnan(v)):
                        r["per_type"][t].append(v)
            ratio_out["strategies"][f"vanilla__{spec}"] = _summary(r)

        out["per_ratio"][f"{ratio}"] = ratio_out

        # Pretty print this ratio
        print(f"\n  {'strategy':50s} {'C':>5s} {'P':>5s} {'B':>5s} {'F':>5s} {'E':>5s} {'macro':>6s} {'sec':>6s} {'tok':>8s}")
        for s, d in ratio_out["strategies"].items():
            row = f"  {s:50s} "
            for t in [tt.value for tt in KnowledgeType]:
                v = d["per_type_mean"].get(t)
                row += f"{v:.2f}".rjust(6) if v is not None else " --".rjust(6)
            row += f"{d['overall_macro']:.2f}".rjust(7) if d['overall_macro'] is not None else " --".rjust(7)
            row += f"{d['elapsed_mean']:.1f}".rjust(7)
            row += f"{d['tokens_total']:>9d}"
            print(row)

    out["status"] = "ok"
    (RESULTS / "exp_v4_compression_curves.json").write_text(json.dumps(out, indent=2, default=str))
    print(f"\n  -> {RESULTS / 'exp_v4_compression_curves.json'}")


def _summary(r) -> dict:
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
    p.add_argument("--ratios", default="0.50,0.25,0.10")
    args = p.parse_args()
    main(n_configs=args.n, ratios=[float(x) for x in args.ratios.split(",")])
