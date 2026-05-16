"""Typed knowledge base (Definition 3 of paper/draft-v2.md)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .classifier import KnowledgeType, classify_instruction


@dataclass
class Item:
    text: str
    type: KnowledgeType
    topic: str = "root"
    scope: tuple[str, ...] = ()  # set of topics on which a constraint applies
    source: str = ""

    @property
    def token_estimate(self) -> int:
        # rough token count (4 chars/token heuristic)
        return max(1, len(self.text) // 4)


@dataclass
class KnowledgeBase:
    items: list[Item] = field(default_factory=list)

    def by_type(self, t: KnowledgeType) -> list[Item]:
        return [i for i in self.items if i.type == t]

    @property
    def b_min(self) -> int:
        """Theorem 1 — minimum safe budget = sum of constraint + procedural tokens."""
        return sum(
            i.token_estimate
            for i in self.items
            if i.type in (KnowledgeType.CONSTRAINT, KnowledgeType.PROCEDURAL)
        )

    @property
    def total_tokens(self) -> int:
        return sum(i.token_estimate for i in self.items)

    @classmethod
    def from_lines(cls, lines: Iterable[str], topic: str = "root", source: str = "") -> "KnowledgeBase":
        items: list[Item] = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            items.append(
                Item(
                    text=line,
                    type=classify_instruction(line),
                    topic=topic,
                    source=source,
                )
            )
        return cls(items=items)

    def type_distribution(self) -> dict[str, int]:
        d = {t.value: 0 for t in KnowledgeType}
        for i in self.items:
            d[i.type.value] += 1
        return d
