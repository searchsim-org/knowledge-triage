"""Per-configuration replication-overhead distribution for TypeDecompose.

Reuses the 200-config selection logic from the original
experiments/exp_decomposition_real.py and re-runs TypeDecompose with per-config
overhead logging. The classifier is the deterministic regex baseline used in
that experiment, so no LLM API calls are made.

Output:
  results/replication_overhead.json   per-config overhead + summary stats
  paper/figures/replication_overhead.pdf  histogram + ECDF

Usage:
  python -m experiments.replication_overhead_distribution --n 200
"""
from __future__ import annotations

import argparse
import json
import pathlib
import random
import re
import statistics

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

# We reuse the original experiment's modules. Path setup so we can import
# experiments.common from outside the dev tree.
import sys
WS_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(WS_ROOT))

from experiments.common.classifier import KnowledgeType, classify_instruction
from experiments.common.kb import Item, KnowledgeBase
from experiments.common.operators import (
    chunk_by_tokens,
    constraint_locality_violations,
    type_decompose,
)

RELEASE_ROOT = pathlib.Path(__file__).resolve().parents[1]
ARTIFACTS_DIR = WS_ROOT / "data" / "raw" / "artifacts"
RESULTS = RELEASE_ROOT / "results"
PAPER_FIGS = RELEASE_ROOT.parent / "paper" / "figures"

GLOBAL_SECTION_NAMES = re.compile(
    r"^(rules?|constraints?|safety|important|critical|do not|never|"
    r"project conventions?|conventions?|guidelines?|requirements?)\b",
    re.IGNORECASE,
)
HEADER_RE = re.compile(r"^(#+)\s+(.+?)\s*$", re.MULTILINE)


def parse_topics(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"preamble": []}
    current = "preamble"
    for line in text.splitlines():
        m = HEADER_RE.match(line)
        if m:
            current = m.group(2).strip()[:60]
            out.setdefault(current, [])
            continue
        line = line.strip()
        if line and not line.startswith("```") and not line.startswith("|"):
            out[current].append(line)
    return {k: v for k, v in out.items() if v}


def build_kb(path: pathlib.Path) -> KnowledgeBase | None:
    try:
        text = path.read_text(errors="ignore")
    except Exception:
        return None
    if len(text) < 1500:
        return None
    by_topic = parse_topics(text)
    if len(by_topic) < 3:
        return None
    items: list[Item] = []
    topic_ids = list(by_topic.keys())
    all_topic_ids = tuple(topic_ids)
    for topic, lines in by_topic.items():
        global_section = bool(GLOBAL_SECTION_NAMES.match(topic.strip()))
        for line in lines:
            t = classify_instruction(line)
            scope: tuple[str, ...] = ()
            if t == KnowledgeType.CONSTRAINT and global_section:
                scope = all_topic_ids
            items.append(Item(text=line, type=t, topic=topic, scope=scope))
    return KnowledgeBase(items=items) if items else None


def per_config_overhead(kb: KnowledgeBase, budget: int) -> dict:
    """Returns per-config metrics: baseline tokens, post-replication tokens,
    overhead %, constraint count, partition count."""
    baseline_parts = chunk_by_tokens(kb, budget)
    typedec_parts = type_decompose(kb, budget)
    baseline_tok = sum(p.tokens for p in baseline_parts)
    typedec_tok = sum(p.tokens for p in typedec_parts)
    overhead_pct = (typedec_tok - baseline_tok) / max(1, baseline_tok) * 100
    n_constraints = len(kb.by_type(KnowledgeType.CONSTRAINT))
    n_global = sum(1 for c in kb.by_type(KnowledgeType.CONSTRAINT) if c.scope)
    return {
        "baseline_tokens": baseline_tok,
        "typedec_tokens": typedec_tok,
        "overhead_pct": round(overhead_pct, 2),
        "n_partitions": len(typedec_parts),
        "n_constraints": n_constraints,
        "n_global_constraints": n_global,
        "total_tokens": kb.total_tokens,
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--n", type=int, default=200)
    p.add_argument("--seed", type=int, default=41)
    args = p.parse_args()

    if not ARTIFACTS_DIR.exists():
        print(f"ERROR: artifacts dir missing: {ARTIFACTS_DIR}")
        return

    rng = random.Random(args.seed)
    candidate_files = list(ARTIFACTS_DIR.rglob("*.md"))
    rng.shuffle(candidate_files)
    print(f"Scanning {len(candidate_files)} candidates...")

    per_config: list[dict] = []
    scanned = 0
    for path in candidate_files:
        scanned += 1
        kb = build_kb(path)
        if kb is None:
            continue
        if not kb.by_type(KnowledgeType.CONSTRAINT):
            continue
        if kb.b_min < 256 and kb.total_tokens < 1024:
            continue
        budget = max(64, kb.total_tokens // 4)
        try:
            m = per_config_overhead(kb, budget)
        except Exception as e:
            print(f"  skipped {path.name}: {e}")
            continue
        m["config"] = str(path.relative_to(WS_ROOT))
        per_config.append(m)
        if len(per_config) >= args.n:
            break
        if scanned > args.n * 50:
            break

    print(f"Computed overhead for {len(per_config)} configs (scanned {scanned})")
    overheads = [r["overhead_pct"] for r in per_config]

    summary = {
        "name": "v4_replication_overhead",
        "n_configs": len(per_config),
        "mean_pct": round(statistics.mean(overheads), 2),
        "median_pct": round(statistics.median(overheads), 2),
        "p10_pct": round(sorted(overheads)[max(0, len(overheads)//10)], 2),
        "p25_pct": round(sorted(overheads)[max(0, len(overheads)//4)], 2),
        "p75_pct": round(sorted(overheads)[min(len(overheads)-1, 3*len(overheads)//4)], 2),
        "p90_pct": round(sorted(overheads)[min(len(overheads)-1, 9*len(overheads)//10)], 2),
        "max_pct": round(max(overheads), 2),
        "min_pct": round(min(overheads), 2),
        "frac_zero_overhead": round(sum(1 for o in overheads if o == 0) / len(overheads), 3),
        "frac_above_50pct": round(sum(1 for o in overheads if o > 50) / len(overheads), 3),
        "frac_above_100pct": round(sum(1 for o in overheads if o > 100) / len(overheads), 3),
        "per_config": per_config,
    }

    RESULTS.mkdir(parents=True, exist_ok=True)
    out_path = RESULTS / "replication_overhead.json"
    with out_path.open("w") as f:
        json.dump(summary, f, indent=2)
    print(f"Wrote {out_path}")

    # Plot histogram + ECDF
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(9, 3.6))

    # Cap at 200% for histogram display, count tail above 200% separately
    cap = 200
    capped = [min(o, cap) for o in overheads]
    n_tail = sum(1 for o in overheads if o > cap)

    ax1.hist(capped, bins=30, color="#2563EB", edgecolor="black", linewidth=0.5)
    ax1.axvline(summary["mean_pct"], color="red", linestyle="--", linewidth=1,
                label=f"mean {summary['mean_pct']}%")
    ax1.axvline(summary["median_pct"], color="orange", linestyle="--", linewidth=1,
                label=f"median {summary['median_pct']}%")
    ax1.set_xlabel("Replication overhead (%)", fontsize=10)
    ax1.set_ylabel("Configurations", fontsize=10)
    ax1.set_title(f"(a) Distribution across {len(per_config)} configs", fontsize=10)
    if n_tail > 0:
        ax1.text(0.96, 0.96,
                 f"({n_tail} configs > {cap}% truncated for display)",
                 transform=ax1.transAxes, fontsize=8, ha="right", va="top",
                 style="italic")
    ax1.legend(loc="upper right", fontsize=9)
    ax1.grid(True, alpha=0.2)

    # ECDF
    s = sorted(overheads)
    ys = [(i + 1) / len(s) for i in range(len(s))]
    ax2.plot(s, ys, color="#2563EB", linewidth=1.5)
    ax2.axhline(0.5, color="orange", linestyle="--", linewidth=0.8, alpha=0.6)
    ax2.axhline(0.9, color="red",    linestyle="--", linewidth=0.8, alpha=0.6)
    ax2.set_xscale("symlog", linthresh=1)
    ax2.set_xlabel("Replication overhead (%, symlog)", fontsize=10)
    ax2.set_ylabel("Cumulative fraction", fontsize=10)
    ax2.set_title("(b) ECDF", fontsize=10)
    ax2.set_ylim(0, 1.02)
    ax2.grid(True, alpha=0.2)

    plt.tight_layout()
    fig_path = PAPER_FIGS / "replication_overhead.pdf"
    PAPER_FIGS.mkdir(parents=True, exist_ok=True)
    plt.savefig(fig_path, bbox_inches="tight")
    print(f"Wrote {fig_path}")

    print("\n=== Summary ===")
    for k in ("mean_pct", "median_pct", "p25_pct", "p75_pct", "p90_pct",
              "max_pct", "frac_zero_overhead", "frac_above_50pct", "frac_above_100pct"):
        print(f"  {k}: {summary[k]}")


if __name__ == "__main__":
    main()
