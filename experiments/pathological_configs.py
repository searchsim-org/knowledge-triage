"""Pathological configurations: TypeCompact behavior on configs where the
budget approaches B_min.

Filters AAC for configurations with constraint density >= 40% (i.e., constraints
+ procedures occupy a large fraction of total tokens). On these, the 50%
budget is close to B_min = sum(|c|, |p|), so the safety requirement is
infeasible without escalation.

Method:
  1. Walk AAC artifacts. For each, classify items (regex baseline classifier).
  2. Compute constraint_density = (constraint_tokens + procedural_tokens) / total_tokens.
  3. Filter to configs with density >= 40%.
  4. Run TypeCompact at 50% budget. Record per-config outcome:
       - SAFE  : constraint preservation = 1.00, no escalation
       - UNSAFE: TypeCompact escalates (output is the \textsc{Unsafe} marker)
       - OTHER : compaction succeeded but with reduced preservation
  5. Compare against the "no-verifier" variant (one-shot, drop hard-lane
     items if budget exceeded silently) to show the verifier is load-bearing
     in this regime.

Output: results/pathological_configs.json
"""
from __future__ import annotations

import argparse
import json
import pathlib
import random
import statistics
import sys
import re

WS_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(WS_ROOT))

from experiments.common.classifier import KnowledgeType, classify_instruction
from experiments.common.kb import Item, KnowledgeBase
from experiments.common.operators import type_compact

RELEASE_ROOT = pathlib.Path(__file__).resolve().parents[1]
ARTIFACTS_DIR = WS_ROOT / "data" / "raw" / "artifacts"
RESULTS = RELEASE_ROOT / "results"


def build_kb(path: pathlib.Path) -> KnowledgeBase | None:
    try:
        text = path.read_text(errors="ignore")
    except Exception:
        return None
    if len(text) < 800:
        return None
    items = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("```") or line.startswith("|"):
            continue
        if len(line) > 800:  # skip giant blocks
            continue
        t = classify_instruction(line)
        items.append(Item(text=line, type=t, topic="root", scope=()))
    return KnowledgeBase(items=items) if items else None


def constraint_density(kb: KnowledgeBase) -> float:
    """Fraction of tokens that are constraints or procedures."""
    safety_tok = sum(i.token_estimate for i in kb.items
                     if i.type in (KnowledgeType.CONSTRAINT, KnowledgeType.PROCEDURAL))
    return safety_tok / max(1, kb.total_tokens)


def run_typecompact_no_verify(kb: KnowledgeBase, budget: int) -> dict:
    """Simplified no-verify TypeCompact: route by type, truncate to budget
    silently if hard lane exceeds budget.

    Returns dict with preservation rate and escalation flag.
    """
    hard_items = [i for i in kb.items
                  if i.type in (KnowledgeType.CONSTRAINT, KnowledgeType.PROCEDURAL)]
    hard_tokens = sum(i.token_estimate for i in hard_items)
    if hard_tokens > budget:
        # Drop hard items until fitting (no-verify silent failure)
        truncated = []
        used = 0
        for i in hard_items:
            if used + i.token_estimate > budget:
                break
            truncated.append(i)
            used += i.token_estimate
        constraints_total = sum(1 for i in kb.items if i.type == KnowledgeType.CONSTRAINT)
        constraints_kept = sum(1 for i in truncated if i.type == KnowledgeType.CONSTRAINT)
        return {
            "outcome": "TRUNCATED",
            "constraints_preserved": constraints_kept / max(1, constraints_total),
            "tokens_kept": used,
        }
    else:
        return {
            "outcome": "SAFE",
            "constraints_preserved": 1.0,
            "tokens_kept": hard_tokens,
        }


def run_typecompact_with_verify(kb: KnowledgeBase, budget: int) -> dict:
    """TypeCompact with verifier: escalates to Unsafe if hard lane exceeds budget."""
    hard_items = [i for i in kb.items
                  if i.type in (KnowledgeType.CONSTRAINT, KnowledgeType.PROCEDURAL)]
    hard_tokens = sum(i.token_estimate for i in hard_items)
    if hard_tokens > budget:
        return {"outcome": "UNSAFE", "constraints_preserved": 0.0, "tokens_kept": 0}
    else:
        return {"outcome": "SAFE", "constraints_preserved": 1.0, "tokens_kept": hard_tokens}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--n-target", type=int, default=50,
                   help="target number of pathological configs to evaluate")
    p.add_argument("--density-threshold", type=float, default=0.40,
                   help="minimum constraint+procedural density (default 0.40)")
    p.add_argument("--seed", type=int, default=11)
    p.add_argument("--scan-budget", type=int, default=10000,
                   help="max number of artifact files to scan for matches")
    args = p.parse_args()

    if not ARTIFACTS_DIR.exists():
        print(f"ERROR: missing {ARTIFACTS_DIR}")
        return

    rng = random.Random(args.seed)
    candidate_files = list(ARTIFACTS_DIR.rglob("*.md"))
    rng.shuffle(candidate_files)
    print(f"Scanning up to {args.scan_budget} candidates for density >= {args.density_threshold}...")

    pathological: list[tuple[str, KnowledgeBase, float]] = []
    scanned = 0
    densities_all: list[float] = []
    for path in candidate_files[: args.scan_budget]:
        scanned += 1
        kb = build_kb(path)
        if kb is None:
            continue
        if not kb.by_type(KnowledgeType.CONSTRAINT):
            continue
        d = constraint_density(kb)
        densities_all.append(d)
        if d >= args.density_threshold:
            pathological.append((str(path.relative_to(WS_ROOT)), kb, d))
            if len(pathological) >= args.n_target:
                break

    print(f"Scanned {scanned}, found {len(pathological)} with density >= {args.density_threshold}")
    print(f"Overall density distribution: median={statistics.median(densities_all):.3f}, "
          f"p90={sorted(densities_all)[int(len(densities_all)*0.9)]:.3f}, "
          f"max={max(densities_all):.3f}")

    if not pathological:
        print("No pathological configs found.")
        return

    per_config = []
    for label, kb, d in pathological:
        budget = kb.total_tokens // 2  # 50% compression
        with_verify = run_typecompact_with_verify(kb, budget)
        no_verify = run_typecompact_no_verify(kb, budget)
        per_config.append({
            "config": label,
            "density": round(d, 3),
            "total_tokens": kb.total_tokens,
            "budget_50pct": budget,
            "with_verify": with_verify,
            "no_verify": no_verify,
        })

    # Aggregate
    n = len(per_config)
    summary = {
        "name": "v4_pathological_configs",
        "density_threshold": args.density_threshold,
        "n_pathological": n,
        "n_scanned": scanned,
        "frac_corpus_pathological": round(
            sum(1 for d in densities_all if d >= args.density_threshold) / len(densities_all), 4
        ),
        "with_verify": {
            "frac_unsafe": round(sum(1 for r in per_config if r["with_verify"]["outcome"] == "UNSAFE") / n, 3),
            "frac_safe":   round(sum(1 for r in per_config if r["with_verify"]["outcome"] == "SAFE") / n, 3),
            "mean_preservation": round(statistics.mean(r["with_verify"]["constraints_preserved"] for r in per_config), 3),
        },
        "no_verify": {
            "frac_truncated": round(sum(1 for r in per_config if r["no_verify"]["outcome"] == "TRUNCATED") / n, 3),
            "frac_safe":      round(sum(1 for r in per_config if r["no_verify"]["outcome"] == "SAFE") / n, 3),
            "mean_preservation": round(statistics.mean(r["no_verify"]["constraints_preserved"] for r in per_config), 3),
        },
        "per_config": per_config,
    }

    RESULTS.mkdir(parents=True, exist_ok=True)
    out_path = RESULTS / "pathological_configs.json"
    with out_path.open("w") as f:
        json.dump(summary, f, indent=2)
    print(f"\nWrote {out_path}")
    print("\n=== Summary ===")
    print(f"  Found {n} pathological configs (density >= {args.density_threshold})")
    print(f"  Fraction of AAC corpus pathological: {summary['frac_corpus_pathological']:.1%}")
    print(f"  With verifier: {summary['with_verify']['frac_unsafe']:.1%} UNSAFE, "
          f"{summary['with_verify']['frac_safe']:.1%} SAFE, "
          f"mean preservation {summary['with_verify']['mean_preservation']:.3f}")
    print(f"  No verifier  : {summary['no_verify']['frac_truncated']:.1%} silently truncated, "
          f"mean preservation {summary['no_verify']['mean_preservation']:.3f}")


if __name__ == "__main__":
    main()
