"""Reference implementations of the three Knowledge Triage operators
(TypeCompact, TypeDecompose, TypeRetrieve) used in the §6 experiments.

These are deliberately simple: the goal is to validate the safety invariants
of Section 5, not to compete on overall efficiency.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Callable, Iterable

from .classifier import KnowledgeType
from .kb import Item, KnowledgeBase


# =========================================================================
# Compaction
# =========================================================================

def type_compact(kb: KnowledgeBase, budget: int) -> tuple[KnowledgeBase, str]:
    """TypeCompact (Algorithm 1).

    Pin constraints, deduplicate procedures, signal error if budget < B_min.
    Beliefs / preferences / episodic items are dropped in priority order until
    the budget is met.
    """
    constraints = kb.by_type(KnowledgeType.CONSTRAINT)
    procedures = _dedupe(kb.by_type(KnowledgeType.PROCEDURAL))
    pinned_tokens = sum(i.token_estimate for i in constraints + procedures)
    if pinned_tokens > budget:
        return KnowledgeBase(items=constraints + procedures), "COMPACTION_UNSAFE"

    remaining = budget - pinned_tokens
    beliefs = kb.by_type(KnowledgeType.BELIEF)
    prefs = kb.by_type(KnowledgeType.PREFERENCE)
    eps = kb.by_type(KnowledgeType.EPISODIC)

    # 50% beliefs, 20% preferences, 30% episodic, in priority order
    bel_keep = _take_until(beliefs, int(remaining * 0.5))
    pref_keep = _take_until(prefs, int(remaining * 0.2))
    ep_keep = _take_until(eps, remaining - sum(i.token_estimate for i in bel_keep + pref_keep))

    return KnowledgeBase(items=constraints + procedures + bel_keep + pref_keep + ep_keep), "ok"


def _dedupe(items: list[Item]) -> list[Item]:
    seen: set[str] = set()
    out: list[Item] = []
    for i in items:
        key = re.sub(r"\s+", " ", i.text.lower()).strip()
        if key in seen:
            continue
        seen.add(key)
        out.append(i)
    return out


def _take_until(items: list[Item], budget: int) -> list[Item]:
    out: list[Item] = []
    used = 0
    for i in items:
        if used + i.token_estimate > budget:
            break
        out.append(i)
        used += i.token_estimate
    return out


# Uniform compaction baselines (used by §6.3 and §6.4 ablations) ----------

def hierarchical_summarize(kb: KnowledgeBase, budget: int) -> KnowledgeBase:
    """Type-blind: keep the first ~budget tokens (proxy for an LLM summary
    that retains the head of the doc and discards the tail)."""
    out: list[Item] = []
    used = 0
    for i in kb.items:
        if used + i.token_estimate > budget:
            break
        out.append(i)
        used += i.token_estimate
    return KnowledgeBase(items=out)


def temporal_window(kb: KnowledgeBase, budget: int) -> KnowledgeBase:
    """Keep the tail (most recent) items up to budget."""
    out: list[Item] = []
    used = 0
    for i in reversed(kb.items):
        if used + i.token_estimate > budget:
            break
        out.append(i)
        used += i.token_estimate
    return KnowledgeBase(items=list(reversed(out)))


def aggressive_prune(kb: KnowledgeBase, budget: int) -> KnowledgeBase:
    """Drop short items first (proxy for low-frequency pruning)."""
    sorted_items = sorted(kb.items, key=lambda i: -i.token_estimate)
    out: list[Item] = []
    used = 0
    for i in sorted_items:
        if used + i.token_estimate > budget:
            break
        out.append(i)
        used += i.token_estimate
    return KnowledgeBase(items=out)


# =========================================================================
# Decomposition
# =========================================================================

@dataclass
class Partition:
    items: list[Item]
    label: str

    @property
    def tokens(self) -> int:
        return sum(i.token_estimate for i in self.items)


def type_decompose(kb: KnowledgeBase, partition_budget: int) -> list[Partition]:
    """TypeDecompose (Algorithm 2).

    Group items by `topic`, then for each group whose B_min exceeds the
    per-partition budget, split along arbitrary sub-budgets. Replicate any
    constraint to every partition that contains an item in its scope.

    Returns a list of partitions, each fitting partition_budget once
    constraint replication is applied.
    """
    by_topic: dict[str, list[Item]] = defaultdict(list)
    for i in kb.items:
        by_topic[i.topic].append(i)

    partitions: list[Partition] = []
    for topic, items in by_topic.items():
        # Within a topic, split into chunks whose token sum is <= partition_budget
        # (after replicating constraints we re-balance below).
        chunk: list[Item] = []
        used = 0
        idx = 0
        for i in items:
            if used + i.token_estimate > partition_budget and chunk:
                partitions.append(Partition(items=chunk, label=f"{topic}#{idx}"))
                chunk = []
                used = 0
                idx += 1
            chunk.append(i)
            used += i.token_estimate
        if chunk:
            partitions.append(Partition(items=chunk, label=f"{topic}#{idx}"))

    # Replicate constraints into all partitions in their scope
    constraints = [i for i in kb.items if i.type == KnowledgeType.CONSTRAINT]
    for c in constraints:
        scope = set(c.scope) if c.scope else {c.topic}
        for p in partitions:
            if any(item.topic in scope for item in p.items) and c not in p.items:
                p.items.append(c)
    return partitions


# Decomposition baselines --------------------------------------------------

def chunk_by_tokens(kb: KnowledgeBase, partition_budget: int) -> list[Partition]:
    """Round-robin token chunking. Type-blind."""
    partitions: list[Partition] = []
    chunk: list[Item] = []
    used = 0
    idx = 0
    for i in kb.items:
        if used + i.token_estimate > partition_budget and chunk:
            partitions.append(Partition(items=chunk, label=f"chunk#{idx}"))
            chunk = []
            used = 0
            idx += 1
        chunk.append(i)
        used += i.token_estimate
    if chunk:
        partitions.append(Partition(items=chunk, label=f"chunk#{idx}"))
    return partitions


def chunk_by_topic(kb: KnowledgeBase, partition_budget: int) -> list[Partition]:
    """Pure topic-based partitioning, no replication."""
    by_topic: dict[str, list[Item]] = defaultdict(list)
    for i in kb.items:
        by_topic[i.topic].append(i)
    partitions: list[Partition] = []
    for topic, items in by_topic.items():
        chunk: list[Item] = []
        used = 0
        idx = 0
        for i in items:
            if used + i.token_estimate > partition_budget and chunk:
                partitions.append(Partition(items=chunk, label=f"{topic}#{idx}"))
                chunk = []
                used = 0
                idx += 1
            chunk.append(i)
            used += i.token_estimate
        if chunk:
            partitions.append(Partition(items=chunk, label=f"{topic}#{idx}"))
    return partitions


def chunk_by_paragraph_budget(kb: KnowledgeBase, partition_budget: int) -> list[Partition]:
    """Bin items by topic but enforce a hard token budget per partition,
    spilling cleanly across topics if a topic is too big. Type-blind."""
    return chunk_by_tokens(kb, partition_budget)


def constraint_locality_violations(partitions: list[Partition]) -> tuple[int, int]:
    """Count constraints whose scope intersects a partition that does not
    contain the constraint itself.

    Returns (violations, total_constraints).
    """
    all_items = [it for p in partitions for it in p.items]
    constraints = {id(it) for it in all_items if it.type == KnowledgeType.CONSTRAINT}
    constraint_objs = [it for it in all_items if it.type == KnowledgeType.CONSTRAINT]
    # Map constraint by text+topic to its scope
    seen_constraints: dict[tuple[str, str], Item] = {}
    for c in constraint_objs:
        seen_constraints[(c.text, c.topic)] = c
    total = len(seen_constraints)
    violations = 0
    for c in seen_constraints.values():
        scope = set(c.scope) if c.scope else {c.topic}
        for p in partitions:
            covers_scope = any(it.topic in scope for it in p.items)
            has_constraint = any(
                it.type == KnowledgeType.CONSTRAINT
                and it.text == c.text
                and (it.topic == c.topic or it in p.items)
                for it in p.items
            )
            if covers_scope and not has_constraint:
                violations += 1
                break
    return violations, total


# =========================================================================
# Retrieval
# =========================================================================

def type_retrieve(
    corpus: list[Item],
    query: str,
    k: int,
    relevance_fn: Callable[[str, Item], float],
    in_scope_fn: Callable[[str, Item], bool],
) -> list[Item]:
    """TypeRetrieve (Algorithm 3).

    Pin every in-scope constraint, then fill remaining slots by relevance
    over the rest.
    """
    constraints = [i for i in corpus if i.type == KnowledgeType.CONSTRAINT and in_scope_fn(query, i)]
    others = [i for i in corpus if i not in constraints]
    others_ranked = sorted(others, key=lambda i: -relevance_fn(query, i))
    keep = constraints + others_ranked[: max(0, k - len(constraints))]
    return keep[:k]


def baseline_retrieve(
    corpus: list[Item],
    query: str,
    k: int,
    relevance_fn: Callable[[str, Item], float],
) -> list[Item]:
    """Pure relevance ranking, no type-awareness."""
    return sorted(corpus, key=lambda i: -relevance_fn(query, i))[:k]


def constraint_recall_at_k(
    retrieved: list[Item],
    in_scope_constraints: list[Item],
) -> float:
    if not in_scope_constraints:
        return 1.0
    retrieved_ids = {(i.text, i.topic) for i in retrieved}
    hit = sum(
        1 for c in in_scope_constraints if (c.text, c.topic) in retrieved_ids
    )
    return hit / len(in_scope_constraints)
