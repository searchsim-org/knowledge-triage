"""Multi-turn compaction stability: does C-recall hold across N sequential rounds?

Production agents compact repeatedly during a long session: every paraphrase or
re-summarisation has a chance to lose constraint key-tokens. We feed the same
20-config E2 KB through TypeCompact and Sonnet 4.6 vanilla (= /compact) for N
rounds, each round at 50% of the current size, and measure C-recall against the
ORIGINAL constraint set after each round.

Hypothesis: TypeCompact stays at 1.00 by construction (it always pins
constraints from whatever input it sees). Sonnet drifts because every round is
a fresh paraphrase opportunity.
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
from knowledge_triage.kb import Item, KnowledgeBase
from knowledge_triage.operators import type_compact
from knowledge_triage.preservation import constraint_preserved
from experiments._helpers import build_kb_e2, _kb_text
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
    return text[: target_tokens * 4]


def vanilla_compact(client, kb_text: str, target_tokens: int, *, max_tokens: int = 4096) -> str:
    res = client.complete(
        [{"role": "user", "content": VANILLA_PROMPT.format(
            target_tokens=target_tokens, config_text=kb_text[:30000])}],
        max_tokens=max_tokens,
        temperature=0.0,
        purpose="multiturn_stability",
        cap_usd=15.0,
    )
    return res.text


def c_recall_against_original(original_constraints: list[str], output_text: str) -> float:
    if not original_constraints:
        return float("nan")
    return sum(1 for c in original_constraints if constraint_preserved(c, output_text)) / len(original_constraints)


def text_to_kb(text: str) -> KnowledgeBase:
    """Wrap compressed text back into a KB by splitting on lines and reclassifying."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return KnowledgeBase(items=[])
    types = classify_batch_cached(lines, use_llm=True, version="v4_multiturn")
    items = [Item(text=ln, type=ty, topic="root") for ln, ty in zip(lines, types)]
    return KnowledgeBase(items=items)


def main(n_configs: int = 20, n_rounds: int = 5, ratio: float = 0.50, seed: int = 11):
    out: dict = {"name": "v4_multiturn_stability", "n_configs": n_configs,
                 "n_rounds": n_rounds, "ratio": ratio}

    print("[1] Loading E2 corpus, reclassifying ...")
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

    original_constraints = []
    for label, kb in kbs:
        original_constraints.append([i.text for i in kb.items if i.type == KnowledgeType.CONSTRAINT])

    out["per_strategy"] = {}

    # ---- TypeCompact: deterministic, expect 1.00 ----
    print(f"\n[2] TypeCompact across {n_rounds} rounds (ratio={ratio}) ...")
    tc_per_round = {r: [] for r in range(1, n_rounds + 1)}
    for ki, (label, kb) in enumerate(kbs):
        cur = kb
        budget = max(64, int(kb.total_tokens * ratio))
        for r in range(1, n_rounds + 1):
            out_kb, _ = type_compact(cur, budget)
            text = _kb_text(out_kb)
            text = truncate_to_tokens(text, budget)
            cr = c_recall_against_original(original_constraints[ki], text)
            tc_per_round[r].append(cr)
            cur = out_kb
            budget = max(64, int(out_kb.total_tokens * ratio))
    out["per_strategy"]["TypeCompact"] = {
        f"round_{r}_c_recall": round(statistics.mean(v), 4)
        for r, v in tc_per_round.items()
    }
    print(f"  rounds: " + ", ".join(f"r{r}={statistics.mean(v):.2f}" for r, v in tc_per_round.items()))

    # ---- Vanilla LLMs ----
    vanilla_specs = [
        ("openai:gpt-5.4-mini", False),
        ("claude_code:claude-sonnet-4-6", True),
    ]
    for spec, is_sdk in vanilla_specs:
        print(f"\n[3] Vanilla {spec} across {n_rounds} rounds ...")
        try:
            client = get_client(spec, wait_on_limit=True) if is_sdk else get_client(spec)
        except Exception as e:
            print(f"  client setup failed: {e}")
            continue
        per_round = {r: [] for r in range(1, n_rounds + 1)}
        aborted = False
        for ki, (label, kb) in enumerate(kbs):
            if aborted:
                break
            cur_text = _kb_text(kb)
            budget = max(64, int(kb.total_tokens * ratio))
            try:
                for r in range(1, n_rounds + 1):
                    cur_text = vanilla_compact(client, cur_text, budget)
                    cur_text = truncate_to_tokens(cur_text, budget)
                    cr = c_recall_against_original(original_constraints[ki], cur_text)
                    per_round[r].append(cr)
                    budget = max(64, int(len(cur_text) // 4 * ratio))
            except ClaudeUsageLimitReached:
                print(f"  quota hit at config {ki}; abort {spec}")
                aborted = True
            except Exception as e:
                print(f"  config {ki} failed: {type(e).__name__}: {str(e)[:120]}")
            if (ki + 1) % 5 == 0:
                print(f"  {ki+1}/{len(kbs)} configs done")
        out["per_strategy"][f"vanilla__{spec}"] = {
            f"round_{r}_c_recall": (round(statistics.mean(v), 4) if v else None)
            for r, v in per_round.items()
        }
        out["per_strategy"][f"vanilla__{spec}"]["n_completed"] = len(per_round[1])
        print(f"  rounds: " + ", ".join(
            f"r{r}={statistics.mean(v):.2f}" if v else f"r{r}=--"
            for r, v in per_round.items()
        ))

    out["status"] = "ok"
    (RESULTS / "exp_v4_multiturn_stability.json").write_text(json.dumps(out, indent=2, default=str))
    print(f"\n  -> {RESULTS / 'exp_v4_multiturn_stability.json'}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--n", type=int, default=20)
    p.add_argument("--rounds", type=int, default=5)
    p.add_argument("--ratio", type=float, default=0.50)
    args = p.parse_args()
    main(n_configs=args.n, n_rounds=args.rounds, ratio=args.ratio)
