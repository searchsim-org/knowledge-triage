"""Knowledge Triage: typed operators for safe AI agent context management.

Public API:
  - KnowledgeType, Item, KnowledgeBase             (typed data model)
  - type_compact, type_decompose, type_retrieve    (three operators)
  - CascadeClassifier                              (selective classifier tau)
  - classify_batch_cached                          (disk-cached batch classifier)
  - get_client                                     (LLM client factory)
"""
from .classifier import KnowledgeType, classify_instruction
from .kb import Item, KnowledgeBase
from .operators import (
    type_compact,
    type_decompose,
    type_retrieve,
    constraint_recall_at_k,
    constraint_locality_violations,
)
from .classifier_cascade import (
    CascadeClassifier,
    EncoderClassifier,
    Authority,
    AUTHORITY_WEIGHTS,
    risk_score,
)
from .cascade_singleton import classify_batch_cached, get_cascade
from .safety_margin import classify_by_margin, parse_margin
from .preservation import (
    constraint_preserved,
    procedure_preserved,
    belief_preserved,
    preference_preserved,
    episodic_preserved,
    PRESERVED_FN,
)
from .clients import get_client, ClaudeUsageLimitReached

__all__ = [
    "KnowledgeType",
    "classify_instruction",
    "Item",
    "KnowledgeBase",
    "type_compact",
    "type_decompose",
    "type_retrieve",
    "constraint_recall_at_k",
    "constraint_locality_violations",
    "CascadeClassifier",
    "EncoderClassifier",
    "Authority",
    "AUTHORITY_WEIGHTS",
    "risk_score",
    "classify_batch_cached",
    "get_cascade",
    "classify_by_margin",
    "parse_margin",
    "constraint_preserved",
    "procedure_preserved",
    "belief_preserved",
    "preference_preserved",
    "episodic_preserved",
    "PRESERVED_FN",
    "get_client",
    "ClaudeUsageLimitReached",
]
