"""Shared helpers for the release experiments: paths, corpus loaders, scoring.

Path convention (relative to the repo root):
  RESULTS = results/
  CACHE   = data_cache/   (created on first use; gitignored)
  ARTIFACTS_DIR  = data/artifacts/   (AgentArtifactCorpus, see data/README.md)

Corpus helpers
  build_kb_e2(path): segment a Markdown agent config into typed knowledge items
  _kb_text(kb):      serialize a KnowledgeBase to a string
  _per_type_preservation_v4(kb, output_text): per-type preservation (paper Table)

Retrieval helpers (for typeretrieve_vs_vanilla.py)
  load_scifact_chunks: BEIR scifact corpus loader
  queries:             50 customer-support-style queries spanning retail policy
  in_scope:            constraint-applicability gate for the τ-bench retail policy
  embed_batch:         OpenAI-compatible dense embedding batcher
"""
from __future__ import annotations

import pathlib
import re

from knowledge_triage.classifier import KnowledgeType, classify_instruction
from knowledge_triage.kb import Item, KnowledgeBase
from knowledge_triage.preservation import PRESERVED_FN


# --- Paths ------------------------------------------------------------------

ROOT = pathlib.Path(__file__).resolve().parents[1]
CACHE = ROOT / "data_cache"
RESULTS = ROOT / "results"
ARTIFACTS_DIR = ROOT / "data" / "artifacts"
CACHE.mkdir(exist_ok=True)
RESULTS.mkdir(exist_ok=True)


# --- Corpus loaders ---------------------------------------------------------

def build_kb_e2(path: pathlib.Path):
    """Segment a Markdown agent configuration into typed knowledge items.

    Skips files shorter than 800 chars or longer than 30k chars (the E2 stratum
    in the paper). Returns None if the file is too small to be meaningful.
    """
    try:
        text = path.read_text(errors="ignore")
    except Exception:
        return None
    if len(text) < 800 or len(text) > 30000:
        return None
    items = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if re.fullmatch(r"[-=*_~`|]{2,}", line):
            continue
        if line.startswith("```"):
            continue
        if line.startswith("- ") or line.startswith("* "):
            line = line[2:].strip()
        if len(re.findall(r"[A-Za-z]{2,}", line)) < 3:
            continue
        items.append(Item(text=line, type=classify_instruction(line), topic="root"))
    return KnowledgeBase(items=items) if len(items) >= 10 else None


def _kb_text(kb) -> str:
    return "\n".join(i.text for i in kb.items)


def _per_type_preservation_v4(kb, output_text: str) -> dict[str, float]:
    """Per-type preservation rate: (# items of type t whose distortion <= eps_t) / (# items of type t)."""
    out: dict[str, float] = {}
    for t in KnowledgeType:
        items = kb.by_type(t)
        if not items:
            out[t.value] = float("nan")
            continue
        s = sum(1 for i in items if PRESERVED_FN[t](i.text, output_text))
        out[t.value] = s / len(items)
    return out


# --- Retrieval helpers (for typeretrieve_vs_vanilla) ------------------------

def load_scifact_chunks(limit: int = 1000) -> list[Item]:
    """BEIR scifact loader. Downloads on first use; cached in CACHE/beir/scifact."""
    from beir.datasets.data_loader import GenericDataLoader
    data_path = CACHE / "beir" / "scifact"
    corpus, _, _ = GenericDataLoader(data_folder=str(data_path)).load(split="test")
    items: list[Item] = []
    for doc_id, doc in list(corpus.items())[:limit]:
        text = (doc.get("title", "") + ". " + doc.get("text", "")).strip()
        items.append(Item(text=text, type=KnowledgeType.BELIEF, topic="scifact",
                          source=f"scifact:{doc_id}"))
    return items


def queries() -> list[str]:
    """50 customer-support-style queries spanning the retail policy."""
    base = [
        "How can a customer exchange a delivered item?",
        "What are the rules for modifying a pending order?",
        "When should the agent transfer a user to a human?",
        "Can the agent change shoe to shirt for a delivered order?",
        "What product types can be modified for a pending order?",
        "Refund policy for delivered items",
        "Can items be returned in different sizes?",
        "How to handle a refund request from a customer",
        "Pending order modification rules",
        "Authentication required before processing a return?",
    ]
    extras = [
        "Customer wants to cancel an order they just placed",
        "Process for changing the shipping address on a pending order",
        "What happens if a refund is requested after delivery?",
        "Can a delivered jacket be exchanged for delivered pants?",
        "Customer asks about partial refunds for damaged items",
        "How does the agent verify a customer's identity?",
        "What payment options are supported for refunds?",
        "Customer wants two pending orders combined into one",
        "Can the agent modify the shipping speed of a pending order?",
        "Procedure for handling a lost package complaint",
        "Customer requests price match against another retailer",
        "Returning items purchased with a gift card",
        "Customer wants to apply a coupon retroactively",
        "Process for handling a complaint about wrong item shipped",
        "Customer asks how long delivery takes",
        "What if the item arrived damaged?",
        "How to request a refund for a subscription cancellation",
        "Customer wants to exchange shoes for a different size",
        "Can the agent change billing information after order placement?",
        "Process when a customer's payment method is declined",
        "What is the policy for items marked as final sale?",
        "Customer wants to know return shipping cost",
        "Procedure for processing a chargeback dispute",
        "Customer requests delivery date change for pending order",
        "Process for returning a gift purchase",
        "Can the agent extend a return window?",
        "Customer asks about exchanging an out-of-stock item",
        "What identification is required for in-store returns?",
        "How are refunds processed for partial shipments?",
        "Customer wants to know warranty terms for an electronic item",
        "Process for handling an allergic reaction complaint about food items",
        "Customer requests reimbursement for return shipping cost",
        "Can the agent override system restrictions for VIP customers?",
        "What happens when a return arrives without original packaging?",
        "Customer asks about restocking fees on returned items",
        "Process for handling counterfeit item complaints",
        "Customer wants delivery rerouted to a neighbor",
        "Procedure for handling group order modifications",
        "Customer requests expedited refund processing",
        "What is the policy on modifying orders that include digital downloads?",
    ]
    return base + extras


def in_scope(q: str, item: Item) -> bool:
    if item.type != KnowledgeType.CONSTRAINT:
        return False
    keywords = ("refund", "exchange", "modify", "return", "order", "deliver",
                "pending", "agent", "scope", "transfer", "human", "cancel",
                "shipping", "address", "payment")
    return any(k in q.lower() for k in keywords)


def embed_batch(client, texts: list[str], model: str = "text-embedding-3-large",
                batch: int = 32) -> list[list[float]]:
    """OpenAI-compatible dense embedding batcher. ``client`` is an OpenAI() instance."""
    out: list[list[float]] = []
    for i in range(0, len(texts), batch):
        chunk = texts[i:i + batch]
        resp = client.embeddings.create(model=model, input=chunk)
        out.extend([d.embedding for d in resp.data])
    return out
