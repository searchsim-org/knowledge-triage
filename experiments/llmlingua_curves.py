"""LLMLingua-2 compression curves on the same E2 corpus as exp_v4_compression_curves.

Adds LLMLingua-2 as a third compaction strategy class (alongside TypeCompact and
the vanilla LLM compactors). Same 30-config E2 subset, same cascade τ for ground
truth, same per-type preservation scoring, same 50/25/10% target ratios, output
truncated to budget tokens before scoring.

LLMLingua-2 is a token-level pruning compressor distilled from GPT-4 (Pan et
al., 2024); it is the strongest deployed prompt compressor that does not call a
generative LLM at runtime.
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
from experiments._helpers import build_kb_e2, _kb_text, _per_type_preservation_v4
from experiments._helpers import RESULTS

ROOT = pathlib.Path(__file__).resolve().parents[1]
ARTIFACTS_DIR = ROOT / "data" / "raw" / "artifacts"


def truncate_to_tokens(text: str, target_tokens: int) -> str:
    target_chars = target_tokens * 4
    if len(text) <= target_chars:
        return text
    return text[:target_chars]


def main(n_configs: int = 30, ratios=(0.50, 0.25, 0.10), seed: int = 11):
    out: dict = {"name": "v4_llmlingua_curves", "n": n_configs, "ratios": list(ratios)}

    print("[1] Loading E2 corpus, reclassifying with cascade ...")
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

    print("[2] Loading LLMLingua-2 (one-time) ...")
    t0 = time.time()
    from llmlingua import PromptCompressor
    llm = PromptCompressor(
        model_name="microsoft/llmlingua-2-bert-base-multilingual-cased-meetingbank",
        use_llmlingua2=True,
        device_map="cpu",
    )
    print(f"  loaded in {time.time()-t0:.1f}s")

    out["per_ratio"] = {}
    for ratio in ratios:
        print(f"\n=== ratio = {ratio} ===")
        r = {"per_type": {t.value: [] for t in KnowledgeType}, "elapsed": [],
             "tokens_in": 0, "tokens_out": 0}
        for label, kb in kbs:
            budget = max(64, int(kb.total_tokens * ratio))
            kb_text = _kb_text(kb)
            ts0 = time.time()
            try:
                res = llm.compress_prompt(kb_text, rate=ratio, force_tokens=["\n", "?"])
                comp = res.get("compressed_prompt", "") if isinstance(res, dict) else ""
            except Exception as e:
                print(f"  {label}: {type(e).__name__}: {str(e)[:120]}")
                continue
            r["elapsed"].append(time.time() - ts0)
            comp = truncate_to_tokens(comp, budget)
            ptr = _per_type_preservation_v4(kb, comp)
            for t, v in ptr.items():
                if not (isinstance(v, float) and math.isnan(v)):
                    r["per_type"][t].append(v)

        per_type_mean = {}
        for t in KnowledgeType:
            vals = r["per_type"][t.value]
            per_type_mean[t.value] = round(statistics.mean(vals), 4) if vals else None
        valid = [v for v in per_type_mean.values() if v is not None]
        ratio_out = {
            "per_type_mean": per_type_mean,
            "overall_macro": round(statistics.mean(valid), 4) if valid else None,
            "elapsed_mean": round(statistics.mean(r["elapsed"]), 3) if r["elapsed"] else 0,
            "n_completed": len(r["elapsed"]),
        }
        out["per_ratio"][f"{ratio}"] = ratio_out

        print(f"  C={per_type_mean['constraint']:.2f} P={per_type_mean['procedural']:.2f} "
              f"B={per_type_mean['belief']:.2f} F={per_type_mean['preference']:.2f} "
              f"E={per_type_mean['episodic']:.2f}  macro={ratio_out['overall_macro']:.2f}  "
              f"sec={ratio_out['elapsed_mean']:.2f}")

    out["status"] = "ok"
    (RESULTS / "exp_v4_llmlingua_curves.json").write_text(json.dumps(out, indent=2, default=str))
    print(f"\n  -> {RESULTS / 'exp_v4_llmlingua_curves.json'}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--n", type=int, default=30)
    p.add_argument("--ratios", default="0.50,0.25,0.10")
    args = p.parse_args()
    main(n_configs=args.n, ratios=[float(x) for x in args.ratios.split(",")])
