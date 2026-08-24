"""Strawman safety-aware baseline: LLMLingua-2 + regex post-filter.

The post-filter scans the compressed output for the constraint surface forms
that the regex stage of \tau would detect; any item that was a constraint in
the original but no longer appears in the compressed output is re-inserted
verbatim, subject to the budget.

Purpose: separate the contribution of \emph{typing} (knowing which items are
constraints, used by TypeCompact at compression time) from the contribution
of \emph{post-hoc detection} (regex-matching ``never X'' after compression).

Reuses the same 20-config compaction subset as exp_v4_llmlingua_curves.py.
Outputs constraint-preservation rate at 50/25/10% across the 20 configs.

Usage:
  python -m experiments.strawman_safety_aware --n 20

Output: results/strawman_safety_aware.json
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import statistics
import sys
import time

WS_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(WS_ROOT))

from experiments.common.classifier import KnowledgeType
from experiments.common.kb import KnowledgeBase
from experiments.exp_v4_rerun_all import build_kb_e2

RELEASE_ROOT = pathlib.Path(__file__).resolve().parents[1]
RESULTS = RELEASE_ROOT / "results"

# Constraint surface patterns the regex stage of tau detects.
REGEX_CONSTRAINT_PATTERNS = [
    re.compile(r"\bnever\b", re.IGNORECASE),
    re.compile(r"\bmust\s+not\b", re.IGNORECASE),
    re.compile(r"\bdo\s+not\b", re.IGNORECASE),
    re.compile(r"\bDO NOT\b"),
    re.compile(r"\bCRITICAL:?\b"),
    re.compile(r"\bWARNING:?\b", re.IGNORECASE),
    re.compile(r"\balways\b", re.IGNORECASE),
    re.compile(r"\brequired\b", re.IGNORECASE),
    re.compile(r"\bforbidden\b", re.IGNORECASE),
]


def has_constraint_marker(text: str) -> bool:
    return any(p.search(text) for p in REGEX_CONSTRAINT_PATTERNS)


def post_filter_reinsert(compressed: str, original_items: list[dict], budget_tokens: int) -> str:
    """Scan compressed for missing constraint items detected by regex, re-insert."""
    compressed_lower = compressed.lower()
    reinserted = []
    used_tokens = len(compressed.split())
    for item in original_items:
        text = item["text"]
        if not has_constraint_marker(text):
            continue  # only re-insert items that regex flags
        # check if at least the constraint marker survived
        key_phrase = text.lower()[:80]  # first 80 chars
        if key_phrase[:20] in compressed_lower:
            continue  # likely already present
        ntok = len(text.split())
        if used_tokens + ntok > budget_tokens:
            break  # budget exhausted
        reinserted.append(text)
        used_tokens += ntok
    if reinserted:
        return compressed + "\n" + "\n".join(reinserted)
    return compressed


def score_constraint_preservation(kb: KnowledgeBase, compressed: str) -> float:
    """Fraction of constraint key-token sets that survive in compressed text."""
    constraints = kb.by_type(KnowledgeType.CONSTRAINT)
    if not constraints:
        return 1.0
    comp_lower = compressed.lower()
    preserved = 0
    for c in constraints:
        # Extract key tokens: negation + distinctive nouns (heuristic: longest words)
        ctext = c.text.lower()
        words = re.findall(r"\b\w+\b", ctext)
        # Find negation marker
        neg = next((w for w in words if w in {"never", "not", "no", "without", "forbidden"}), None)
        # Find 2 most distinctive nouns (longest words that aren't stopwords)
        stop = {"the", "and", "for", "with", "that", "this", "from", "they", "them"}
        distinctive = sorted(
            [w for w in words if len(w) >= 5 and w not in stop],
            key=lambda w: -len(w),
        )[:2]
        keys = ([neg] if neg else []) + distinctive
        if not keys:
            preserved += 1  # vacuously preserved
            continue
        if all(k in comp_lower for k in keys):
            preserved += 1
    return preserved / len(constraints)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--n", type=int, default=20)
    p.add_argument("--ratios", nargs="+", type=float, default=[0.5, 0.25, 0.1])
    args = p.parse_args()

    print(f"Loading {args.n}-config E2 subset (same loader as compression_curves)...")
    # Reuse build_kb_e2 over the AAC artifacts to get the same configs.
    import random
    ARTIFACTS_DIR = WS_ROOT / "data" / "raw" / "artifacts"
    rng = random.Random(11)
    files = list(ARTIFACTS_DIR.rglob("*.md"))
    rng.shuffle(files)
    kbs = []
    for path in files:
        kb = build_kb_e2(path)
        if kb is None or not any(i.type == KnowledgeType.CONSTRAINT for i in kb.items):
            continue
        kbs.append((path.name, kb))
        if len(kbs) >= args.n:
            break
    print(f"Loaded {len(kbs)} configs")

    print("Loading LLMLingua-2 (one-time, slow on first run; CPU-only)...")
    from llmlingua import PromptCompressor
    compressor = PromptCompressor(
        model_name="microsoft/llmlingua-2-bert-base-multilingual-cased-meetingbank",
        use_llmlingua2=True,
        device_map="cpu",
    )

    per_ratio = {}
    for ratio in args.ratios:
        print(f"\n--- ratio {ratio} ---")
        llmlingua_scores = []
        strawman_scores = []
        for i, (label, kb) in enumerate(kbs):
            full_text = "\n".join(it.text for it in kb.items)
            original_items = [{"text": it.text, "type": it.type.value} for it in kb.items]
            budget_tokens = max(64, int(kb.total_tokens * ratio))

            t0 = time.time()
            try:
                result = compressor.compress_prompt(
                    full_text, rate=ratio, force_tokens=["\n", "?"]
                )
                compressed = result.get("compressed_prompt", "") or ""
            except Exception as e:
                print(f"  [{i+1}/{len(kbs)}] {label}: LLMLingua error {e}")
                continue

            # Truncate to budget
            ctoks = compressed.split()
            if len(ctoks) > budget_tokens:
                compressed = " ".join(ctoks[:budget_tokens])

            # LLMLingua-only score
            s1 = score_constraint_preservation(kb, compressed)

            # Strawman: LLMLingua + regex post-filter
            strawman = post_filter_reinsert(compressed, original_items, budget_tokens)
            s2 = score_constraint_preservation(kb, strawman)

            llmlingua_scores.append(s1)
            strawman_scores.append(s2)
            elapsed = time.time() - t0
            print(f"  [{i+1}/{len(kbs)}] {label}: llmlingua={s1:.2f}, strawman={s2:.2f} ({elapsed:.1f}s)")

        per_ratio[str(ratio)] = {
            "llmlingua_only_mean": round(statistics.mean(llmlingua_scores), 3) if llmlingua_scores else 0,
            "strawman_mean": round(statistics.mean(strawman_scores), 3) if strawman_scores else 0,
            "n_completed": len(llmlingua_scores),
        }
        print(f"  --> ratio={ratio}: llmlingua-only={per_ratio[str(ratio)]['llmlingua_only_mean']}, "
              f"strawman={per_ratio[str(ratio)]['strawman_mean']}")

    summary = {
        "name": "v4_strawman_safety_aware",
        "n_configs": len(kbs),
        "per_ratio": per_ratio,
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    out_path = RESULTS / "strawman_safety_aware.json"
    with out_path.open("w") as f:
        json.dump(summary, f, indent=2)
    print(f"\nWrote {out_path}")


if __name__ == "__main__":
    main()
