"""MaRS-style baseline for compaction comparison.

MaRS (Wang et al. 2025) reports a typed-memory framework with submodular
selection across types, but no public implementation is available at the time
of writing. We construct a faithful approximation of the MaRS design choice
that this paper distinguishes itself against: a single submodular utility
across all items, without per-type retention bounds. Concretely:

  - All items in the knowledge base are pooled into one selection set, with no
    type-aware pinning.
  - Each item is scored by a single facility-location-style utility that
    rewards (a) lexical salience (sum of inverse-document-frequency of its
    content tokens) and (b) coverage gain over already-selected items
    (measured as 1 - max cosine similarity in TF-IDF space).
  - Greedy submodular selection up to the per-config token budget.

We use TF-IDF rather than learned embeddings so the baseline has no external
LLM cost and is reproducible; the design choice the paper opposes (single
submodular utility, no per-type bounds) is the same either way.

Output: results/mars_baseline.json
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import random
import statistics
import sys
import time
from collections import Counter

WS_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(WS_ROOT))

from knowledge_triage.classifier import KnowledgeType
from knowledge_triage.kb import KnowledgeBase
from experiments._helpers import (
    build_kb_e2, _per_type_preservation_v4,
)


def truncate_to_tokens(text: str, target_tokens: int) -> str:
    toks = text.split()
    return " ".join(toks[: max(1, int(target_tokens))])

RELEASE_ROOT = pathlib.Path(__file__).resolve().parents[1]
RESULTS = RELEASE_ROOT / "results"
ARTIFACTS_DIR = WS_ROOT / "data" / "raw" / "artifacts"


# ---------------------------------------------------------------------
# MaRS-style utility
# ---------------------------------------------------------------------

def tokenize(text: str) -> list[str]:
    return [t.lower() for t in __import__("re").findall(r"[A-Za-z][A-Za-z']+", text)]


def compute_idf(items: list) -> dict[str, float]:
    df: Counter = Counter()
    N = len(items)
    for it in items:
        toks = set(tokenize(it.text))
        for t in toks:
            df[t] += 1
    return {t: math.log((N + 1) / (df_t + 1)) + 1.0 for t, df_t in df.items()}


def tfidf_vec(text: str, idf: dict[str, float]) -> dict[str, float]:
    toks = tokenize(text)
    if not toks:
        return {}
    tf = Counter(toks)
    norm = math.sqrt(sum((tf[t] * idf.get(t, 0.0)) ** 2 for t in tf))
    if norm == 0:
        return {}
    return {t: (tf[t] * idf.get(t, 0.0)) / norm for t in tf}


def cosine(v1: dict[str, float], v2: dict[str, float]) -> float:
    if not v1 or not v2:
        return 0.0
    common = set(v1) & set(v2)
    return sum(v1[t] * v2[t] for t in common)


def mars_select(kb: KnowledgeBase, budget_tokens: int, alpha: float = 0.5) -> list:
    """Greedy facility-location-style selection with a single submodular utility.

    No type awareness, no per-type bounds. Each round, pick the item maximising
       salience(i)  +  alpha * coverage_gain(i, S)
    where coverage_gain is 1 - max_{s in S} cos(i, s), and salience is the sum
    of IDF weights of the item's tokens (length-normalized).
    """
    items = list(kb.items)
    idf = compute_idf(items)
    vecs = [tfidf_vec(it.text, idf) for it in items]
    salience = []
    for it, v in zip(items, vecs):
        toks = tokenize(it.text)
        if toks:
            salience.append(sum(idf.get(t, 0.0) for t in toks) / math.sqrt(len(toks)))
        else:
            salience.append(0.0)

    used_tokens = 0
    chosen_idx: list[int] = []
    chosen_vecs: list[dict[str, float]] = []
    remaining = set(range(len(items)))

    while remaining:
        best_score = -math.inf
        best_i = None
        for i in list(remaining):
            ntok = len(items[i].text.split())
            if used_tokens + ntok > budget_tokens:
                continue
            cov_gain = 1.0
            if chosen_vecs:
                cov_gain = 1.0 - max(cosine(vecs[i], cv) for cv in chosen_vecs)
            score = salience[i] + alpha * cov_gain
            if score > best_score:
                best_score = score
                best_i = i
        if best_i is None:
            break
        chosen_idx.append(best_i)
        chosen_vecs.append(vecs[best_i])
        used_tokens += len(items[best_i].text.split())
        remaining.discard(best_i)
    return [items[i] for i in chosen_idx]


def _summary(r) -> dict:
    out = {}
    for k, vals in r["per_type"].items():
        if vals:
            out[k] = round(statistics.mean(vals), 4)
    if r["elapsed"]:
        out["elapsed_mean"] = round(statistics.mean(r["elapsed"]), 4)
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--n", type=int, default=30)
    p.add_argument("--ratios", default="0.50,0.25,0.10")
    p.add_argument("--seed", type=int, default=11)
    args = p.parse_args()
    ratios = [float(x) for x in args.ratios.split(",")]

    print(f"[1] Loading {args.n}-config E2 subset...")
    rng = random.Random(args.seed)
    files = list(ARTIFACTS_DIR.rglob("*.md"))
    rng.shuffle(files)
    kbs = []
    for path in files:
        kb = build_kb_e2(path)
        if kb is None or not any(it.type == KnowledgeType.CONSTRAINT for it in kb.items):
            continue
        kbs.append((path.name, kb))
        if len(kbs) >= args.n:
            break
    print(f"  loaded {len(kbs)} configs")

    out = {"name": "v4_mars_baseline", "n": len(kbs), "ratios": ratios,
           "method": "facility-location greedy, single submodular utility, no per-type bounds",
           "per_ratio": {}}

    for ratio in ratios:
        print(f"\n=== ratio = {ratio} ===")
        ratio_out = {"per_type": {t.value: [] for t in KnowledgeType}, "elapsed": []}
        for label, kb in kbs:
            budget = max(64, int(kb.total_tokens * ratio))
            t0 = time.time()
            selected = mars_select(kb, budget)
            ratio_out["elapsed"].append(time.time() - t0)
            text = truncate_to_tokens("\n".join(it.text for it in selected), budget)
            ptr = _per_type_preservation_v4(kb, text)
            for t, v in ptr.items():
                if not (isinstance(v, float) and math.isnan(v)):
                    ratio_out["per_type"][t].append(v)
        summary = _summary(ratio_out)
        out["per_ratio"][str(ratio)] = summary
        print(f"  {summary}")

    RESULTS.mkdir(parents=True, exist_ok=True)
    out_path = RESULTS / "mars_baseline.json"
    with out_path.open("w") as f:
        json.dump(out, f, indent=2)
    print(f"\nwrote {out_path}")


if __name__ == "__main__":
    main()
