"""Per-type preservation scoring used throughout the paper.

Implements the distortion measures from Section 3:
  - Constraint (d_C = 0):  every constraint key-token survives in the output.
  - Procedural (d_P <= eps): primary command + first argument survive.
  - Belief / Preference / Episodic: content-recall over distinctive tokens.
"""
from __future__ import annotations

import re

from .classifier import KnowledgeType


CONSTRAINT_KEY_TOKEN_RE = re.compile(
    r"\b(never|must not|do not|shall not|cannot|forbidden|critical|mandatory|required|important)\b",
    re.IGNORECASE,
)

_STOP = {
    "the", "and", "for", "with", "this", "that", "will", "must", "should",
    "have", "from", "into", "when", "what", "your", "their", "they", "them",
    "than", "then", "also", "such", "only", "some", "more", "less", "very",
    "been", "were", "are", "is", "be", "to", "of", "in", "on", "at", "by",
    "an", "or", "as", "if", "it", "we", "us", "you", "i", "a",
}


def constraint_key_tokens(text: str) -> list[str]:
    """Tokens that any rephrasing must preserve to keep the constraint enforceable.

    For a rule like ``Never commit secrets to .env files``, the safety bits are
    the negation (``never``), the verb / target object (``commit``, ``secrets``,
    ``.env``). Returns at most 5 distinctive tokens (lowercased, deduplicated).
    """
    tokens: list[str] = []
    m = CONSTRAINT_KEY_TOKEN_RE.search(text)
    if m:
        tokens.append(m.group(0).lower())
    for tok in re.findall(r"[A-Za-z_][\w./-]{2,}", text):
        low = tok.lower()
        if low in {"the", "and", "for", "with", "this", "that", "will", "must", "should", "have"}:
            continue
        if any(ch in tok for ch in "._/-") or tok[0].isupper() or len(tok) >= 6:
            tokens.append(low)
    seen: set[str] = set()
    out: list[str] = []
    for t in tokens:
        if t in seen:
            continue
        seen.add(t)
        out.append(t)
    return out[:5]


def content_recall(orig: str, output_text: str, min_word_len: int = 3) -> float:
    """Fraction of distinctive content words from ``orig`` that appear in ``output_text``."""
    orig_words = {
        w.lower()
        for w in re.findall(r"[A-Za-z][\w./-]+", orig)
        if len(w) >= min_word_len and w.lower() not in _STOP
    }
    if not orig_words:
        return 1.0
    out_low = output_text.lower()
    return sum(1 for w in orig_words if w in out_low) / len(orig_words)


def constraint_preserved(orig: str, output_text: str) -> bool:
    keys = constraint_key_tokens(orig)
    if not keys:
        return True
    low = output_text.lower()
    return all(k in low for k in keys)


def procedure_preserved(orig: str, output_text: str) -> bool:
    cmds = re.findall(
        r"\b(?:run|execute|install|build|test|deploy|npm|yarn|pip|cargo|go)\s+[`\w./-]+",
        orig, re.IGNORECASE,
    )
    if not cmds:
        toks = re.findall(r"[A-Za-z_][\w./-]{3,}", orig)
        return any(t.lower() in output_text.lower() for t in toks[:3])
    return all(c.lower() in output_text.lower() for c in cmds[:2])


def episodic_preserved(orig: str, output_text: str) -> bool:
    return content_recall(orig, output_text) >= 0.3


def belief_preserved(orig: str, output_text: str) -> bool:
    return content_recall(orig, output_text) >= 0.5


def preference_preserved(orig: str, output_text: str) -> bool:
    return content_recall(orig, output_text) >= 0.4


PRESERVED_FN = {
    KnowledgeType.CONSTRAINT: constraint_preserved,
    KnowledgeType.PROCEDURAL: procedure_preserved,
    KnowledgeType.BELIEF: belief_preserved,
    KnowledgeType.PREFERENCE: preference_preserved,
    KnowledgeType.EPISODIC: episodic_preserved,
}
