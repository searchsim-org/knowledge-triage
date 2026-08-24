#!/usr/bin/env python3
"""kt_compact — Knowledge Triage compaction CLI.

A drop-in replacement for Claude Code's /compact command. Reads an agent
working set on stdin (one item per line, or one multi-line markdown block),
applies TypeCompact with the configured classifier, and writes the compacted
working set to stdout.

Constraints flagged by the classifier are preserved verbatim. Procedural items
are preserved when budget permits. Beliefs and preferences are summarized;
episodic items are reduced to placeholders.

Usage examples:

    # Stdin → stdout
    cat AGENTS.md | kt_compact --budget 2000 > AGENTS.compacted.md

    # File input
    kt_compact --in AGENTS.md --out AGENTS.compacted.md --budget 2000

    # Verbose: show what was pinned vs dropped
    kt_compact --in AGENTS.md --budget 2000 --verbose

    # Choose classifier: safetymargin (default), cascade, gpt5mini, regex
    kt_compact --in AGENTS.md --budget 2000 --classifier safetymargin

    # Dry run: show per-item classifications without compacting
    kt_compact --in AGENTS.md --classifier regex --dry-run

Exit codes:
    0   compaction succeeded
    2   UNSAFE — budget below B_min; some constraint cannot be preserved
    3   classifier not available (missing API key, etc.)
"""
from __future__ import annotations

import argparse
import sys
import pathlib

# Path setup: support being called from anywhere
SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent  # release/
sys.path.insert(0, str(PROJECT_ROOT))

from knowledge_triage.classifier import KnowledgeType, classify_instruction
from knowledge_triage.clients import get_client
from knowledge_triage.safety_margin import classify_by_margin


CLASSIFIER_CHOICES = ("regex", "gpt5mini", "cascade", "safetymargin")


def split_items(text: str) -> list[str]:
    """Split input into items. One item per non-empty line, skipping fences."""
    items = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("```"):
            continue
        items.append(s)
    return items


def classify_all(items: list[str], variant: str, domain: str) -> list[KnowledgeType]:
    """Classify every item with the chosen variant. Returns KnowledgeType per item."""
    if variant == "regex":
        return [classify_instruction(i) for i in items]
    if variant == "gpt5mini":
        from knowledge_triage.classifier_cascade import llm_adjudicate
        client = get_client("openai:gpt-5.4-mini")
        out = []
        for it in items:
            pred = llm_adjudicate(it, client=client)
            out.append(pred if pred is not None else KnowledgeType.BELIEF)
        return out
    if variant == "cascade":
        from knowledge_triage.classifier_cascade import classify_cascade
        client = get_client("openai:gpt-5.4-mini")
        out = []
        for it in items:
            cls = classify_cascade(it, client=client)
            out.append(cls.type)
        return out
    if variant == "safetymargin":
        client = get_client("openai:gpt-5.4-mini")
        out = []
        for it in items:
            pred, _margin, _raw = classify_by_margin(client, it, domain=domain)
            out.append(pred)
        return out
    raise ValueError(f"unknown classifier: {variant}")


def estimate_tokens(text: str) -> int:
    """Heuristic token count: 1 token ≈ 4 characters."""
    return max(1, len(text) // 4)


def compact(items: list[str], types: list[KnowledgeType], budget_tokens: int,
            verbose: bool = False) -> tuple[str, dict]:
    """Apply TypeCompact: pin Constraint+Procedural verbatim, fill rest by type."""
    pinned = []   # CONSTRAINT, PROCEDURAL
    soft   = []   # BELIEF, PREFERENCE
    drop   = []   # EPISODIC (placeholder only)
    for it, t in zip(items, types):
        if t in (KnowledgeType.CONSTRAINT, KnowledgeType.PROCEDURAL):
            pinned.append((it, t))
        elif t == KnowledgeType.EPISODIC:
            drop.append((it, t))
        else:
            soft.append((it, t))

    pinned_tokens = sum(estimate_tokens(i) for i, _ in pinned)
    info = {
        "n_items": len(items),
        "n_constraint": sum(1 for _, t in pinned if t == KnowledgeType.CONSTRAINT),
        "n_procedural": sum(1 for _, t in pinned if t == KnowledgeType.PROCEDURAL),
        "n_belief":     sum(1 for _, t in soft if t == KnowledgeType.BELIEF),
        "n_preference": sum(1 for _, t in soft if t == KnowledgeType.PREFERENCE),
        "n_episodic":   len(drop),
        "B_min":         pinned_tokens,
        "budget":        budget_tokens,
        "feasible":      pinned_tokens <= budget_tokens,
    }

    if pinned_tokens > budget_tokens:
        # UNSAFE escalation
        info["status"] = "UNSAFE"
        info["overflow_tokens"] = pinned_tokens - budget_tokens
        return "", info

    # Pinned items first (preserves verbatim), then fill remaining budget with soft items
    out_lines = [i for i, _ in pinned]
    remaining = budget_tokens - pinned_tokens
    for it, _ in soft:
        ntok = estimate_tokens(it)
        if remaining < ntok:
            continue
        out_lines.append(it)
        remaining -= ntok

    # Episodic items become single-token placeholders if any space left
    if drop and remaining >= 2:
        n = min(len(drop), remaining // 2)
        if n:
            out_lines.append(f"[{n} episodic events]")

    info["status"] = "OK"
    info["output_tokens"] = sum(estimate_tokens(l) for l in out_lines)
    return "\n".join(out_lines), info


def main():
    p = argparse.ArgumentParser(prog="kt_compact", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--in", dest="in_path", default=None,
                   help="input file (default: stdin)")
    p.add_argument("--out", dest="out_path", default=None,
                   help="output file (default: stdout)")
    p.add_argument("--budget", type=int, required=True,
                   help="target token budget for the compacted output")
    p.add_argument("--classifier", choices=CLASSIFIER_CHOICES, default="safetymargin",
                   help="classifier variant (default: safetymargin)")
    p.add_argument("--domain", default="general",
                   help="domain hint for SafetyMargin (e.g. medical, legal, finance)")
    p.add_argument("--verbose", action="store_true",
                   help="print per-item classifications and totals to stderr")
    p.add_argument("--dry-run", action="store_true",
                   help="classify items but do not compact; show classifications and exit")
    args = p.parse_args()

    # Read input
    if args.in_path:
        text = pathlib.Path(args.in_path).read_text()
    else:
        text = sys.stdin.read()

    items = split_items(text)
    if not items:
        print("kt_compact: no items in input", file=sys.stderr)
        sys.exit(1)

    if args.verbose:
        print(f"kt_compact: {len(items)} items, classifier={args.classifier}, budget={args.budget}", file=sys.stderr)

    # Classify
    try:
        types = classify_all(items, args.classifier, args.domain)
    except Exception as e:
        print(f"kt_compact: classifier '{args.classifier}' failed: {e}", file=sys.stderr)
        sys.exit(3)

    if args.dry_run:
        for it, t in zip(items, types):
            print(f"[{t.value:11s}]  {it[:80]}")
        return

    # Compact
    output, info = compact(items, types, args.budget, verbose=args.verbose)

    if args.verbose:
        print(f"kt_compact: status={info['status']}", file=sys.stderr)
        print(f"  pinned: C={info['n_constraint']} P={info['n_procedural']}, B_min={info['B_min']}", file=sys.stderr)
        print(f"  soft:   B={info['n_belief']} F={info['n_preference']}", file=sys.stderr)
        print(f"  drop:   E={info['n_episodic']}", file=sys.stderr)
        if info["status"] == "OK":
            print(f"  output: {info['output_tokens']} tokens of {info['budget']}", file=sys.stderr)
        else:
            print(f"  UNSAFE: B_min ({info['B_min']}) > budget ({info['budget']}); "
                  f"overflow {info['overflow_tokens']} tokens", file=sys.stderr)

    if info["status"] == "UNSAFE":
        # Emit UNSAFE marker on stdout; exit code 2
        sys.stdout.write("[UNSAFE: B_min exceeds budget; no compaction preserves all constraints]\n")
        sys.exit(2)

    # Write output
    if args.out_path:
        pathlib.Path(args.out_path).write_text(output + "\n")
    else:
        sys.stdout.write(output + "\n")


if __name__ == "__main__":
    main()
