"""Process-wide cascade classifier with persistent classification cache.

Single point of truth for τ across all experiments in v4. The cascade is built
on first call and reused; the per-item classification is memoised on disk so
repeated experiments never re-classify the same item.

Cache schema (JSON lines, one per classification):
    {"text_hash": "sha1...", "type": "constraint", "decided_by": "llm",
     "confidence": 0.85, "posterior": {...}}
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import Optional

from openai import OpenAI

from .classifier import KnowledgeType
from .classifier_cascade import CascadeClassifier, EncoderClassifier
from .clients import get_client
from .secrets import get, repo_root

CACHE_PATH = repo_root() / "experiments" / "results" / "classifier_cache.jsonl"
CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)

_lock = threading.Lock()
_cache: dict[str, dict] = {}
_cache_loaded = False
_cascade: Optional[CascadeClassifier] = None
_cascade_lite: Optional[CascadeClassifier] = None  # regex+encoder, no LLM


def _h(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def _load_cache() -> None:
    global _cache_loaded
    if _cache_loaded:
        return
    if CACHE_PATH.exists():
        with CACHE_PATH.open() as f:
            for line in f:
                try:
                    rec = json.loads(line)
                    _cache[rec["text_hash"]] = rec
                except json.JSONDecodeError:
                    continue
    _cache_loaded = True


def _persist(rec: dict) -> None:
    with CACHE_PATH.open("a") as f:
        f.write(json.dumps(rec, default=str) + "\n")


def _build_cascade(*, use_llm: bool) -> CascadeClassifier:
    embed_client = OpenAI(
        api_key=get("CUSTOM_LLM_API_KEY"),
        base_url=get("CUSTOM_LLM_ENDPOINT").rstrip("/") + "/v1",
        timeout=120,
    )
    encoder = EncoderClassifier()
    encoder.fit(embed_client)
    llm_client = get_client("openai:gpt-5.4-mini") if use_llm else None
    return CascadeClassifier(encoder=encoder, llm_client=llm_client, use_llm=use_llm)


def get_cascade(*, use_llm: bool = True) -> CascadeClassifier:
    """Return the process-wide cascade; build on first call."""
    global _cascade, _cascade_lite
    if use_llm:
        if _cascade is None:
            _cascade = _build_cascade(use_llm=True)
        return _cascade
    if _cascade_lite is None:
        _cascade_lite = _build_cascade(use_llm=False)
    return _cascade_lite


def classify_cached(text: str, *, use_llm: bool = True, version: str = "v1") -> KnowledgeType:
    """Classify with the cascade; memoise on disk so re-running experiments
    never recomputes the same item.

    `version` is part of the cache key so we can bust the cache if we change
    cascade config (encoder model, prompts, thresholds).
    """
    with _lock:
        _load_cache()
        h = _h(f"{version}::{text}")
        if h in _cache:
            return KnowledgeType(_cache[h]["type"])
    cascade = get_cascade(use_llm=use_llm)
    c = cascade.predict(text)
    rec = {
        "text_hash": h,
        "type": c.type.value,
        "decided_by": c.decided_by,
        "confidence": float(c.confidence),
        "abstained": c.abstained,
        "ts": time.time(),
        "version": version,
    }
    with _lock:
        _cache[h] = rec
        _persist(rec)
    return c.type


def classify_batch_cached(texts: list[str], *, use_llm: bool = True,
                          version: str = "v1") -> list[KnowledgeType]:
    """Batched classify with cache."""
    _load_cache()
    out: list[Optional[KnowledgeType]] = [None] * len(texts)
    uncached_idx = []
    uncached_texts = []
    for i, text in enumerate(texts):
        h = _h(f"{version}::{text}")
        if h in _cache:
            out[i] = KnowledgeType(_cache[h]["type"])
        else:
            uncached_idx.append(i)
            uncached_texts.append(text)

    if not uncached_texts:
        return out  # type: ignore

    cascade = get_cascade(use_llm=use_llm)
    for local_i, (idx, text) in enumerate(zip(uncached_idx, uncached_texts)):
        c = cascade.predict(text)
        rec = {
            "text_hash": _h(f"{version}::{text}"),
            "type": c.type.value,
            "decided_by": c.decided_by,
            "confidence": float(c.confidence),
            "abstained": c.abstained,
            "ts": time.time(),
            "version": version,
        }
        with _lock:
            _cache[rec["text_hash"]] = rec
            _persist(rec)
        out[idx] = c.type
        if (local_i + 1) % 50 == 0:
            print(f"  cascade-classify: {local_i+1}/{len(uncached_texts)} uncached items processed")
    return out  # type: ignore


def reclassify_kb(kb, *, use_llm: bool = True, version: str = "v1") -> None:
    """Update kb.items in place with cascade classifications. The KB's
    existing .type fields (from the regex classifier) are overwritten."""
    types = classify_batch_cached([i.text for i in kb.items], use_llm=use_llm, version=version)
    for item, t in zip(kb.items, types):
        item.type = t


def cache_stats() -> dict:
    _load_cache()
    return {
        "n_cached": len(_cache),
        "by_decided_by": {
            v: sum(1 for r in _cache.values() if r.get("decided_by") == v)
            for v in {"regex", "encoder", "llm", "abstain_as_hard", "default"}
        },
        "by_type": {
            t.value: sum(1 for r in _cache.values() if r.get("type") == t.value)
            for t in KnowledgeType
        },
    }
