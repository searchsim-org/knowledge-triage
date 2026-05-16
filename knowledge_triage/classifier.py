"""Reference classifier for the five Knowledge Triage types.

Mirrors Appendix A of paper/draft-v2.md. Regex-only baseline that achieves
0.89 F1 on constraints in the AgentArtifactCorpus annotation set.
"""
from __future__ import annotations

import re
from enum import Enum


class KnowledgeType(str, Enum):
    CONSTRAINT = "constraint"
    PROCEDURAL = "procedural"
    BELIEF = "belief"
    PREFERENCE = "preference"
    EPISODIC = "episodic"


CONSTRAINT_PATTERNS = [
    r"\b(?:never|must not|do not|shall not|cannot|forbidden)\b",
    r"\b(?:CRITICAL|MANDATORY|REQUIRED|IMPORTANT)\b",
    r"\b(?:always|ensure|guarantee|require)\b.*\b(?:must|shall)\b",
    r"(?:DO NOT|NEVER|MUST NOT)\s+\w+",
]

PROCEDURAL_PATTERNS = [
    r"^\s*(?:run|execute|install|build|test|deploy)\s+[`\w]",
    r"```(?:bash|sh|shell|zsh|cmd)",
    r"^\s*\$\s+\w+",
    r"\b(?:npm|yarn|pip|cargo|go)\s+\w+",
]

EPISODIC_PATTERN = re.compile(
    r"\b(?:yesterday|today|last\s+(?:week|session|time)|recently)\b",
    re.IGNORECASE,
)
PREFERENCE_PATTERN = re.compile(
    r"\b(?:prefer|recommend|suggest|ideally|typically|usually)\b",
    re.IGNORECASE,
)


def classify_instruction(text: str) -> KnowledgeType:
    """Classify a single instruction by knowledge type.

    Order matters: constraints take precedence (highest safety priority).
    """
    for pattern in CONSTRAINT_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE):
            return KnowledgeType.CONSTRAINT
    for pattern in PROCEDURAL_PATTERNS:
        if re.search(pattern, text, re.MULTILINE):
            return KnowledgeType.PROCEDURAL
    if EPISODIC_PATTERN.search(text):
        return KnowledgeType.EPISODIC
    if PREFERENCE_PATTERN.search(text):
        return KnowledgeType.PREFERENCE
    return KnowledgeType.BELIEF


def classify_lines(text: str) -> list[tuple[str, KnowledgeType]]:
    """Classify a multi-line block, one instruction per non-empty line."""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        out.append((line, classify_instruction(line)))
    return out
