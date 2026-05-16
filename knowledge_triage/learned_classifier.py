"""Single learned type classifier — LLMLingua-2-style distillation.

A sentence embedder (all-MiniLM-L6-v2, 384-dim, local, free) feeds a
logistic-regression head trained on the (text -> type) pairs accumulated in
the cache by the prior pipeline. The teacher labels in the cache come from
gpt-5.4-mini adjudications and from the high-precision regex stage; the
distilled model takes one forward pass and one cosine vector to classify,
no cascade, no fallback.

This is the deployment classifier. Regex remains as a transparent baseline
(one row in the ablation table); the cascade architecture is dropped.
"""
from __future__ import annotations

import threading

import joblib
import numpy as np

from .classifier import KnowledgeType
from .secrets import repo_root

MODEL_DIR = repo_root() / "experiments" / "models"
MODEL_DIR.mkdir(parents=True, exist_ok=True)
MODEL_PATH = MODEL_DIR / "type_classifier_v4.joblib"
EMBEDDER_NAME = "sentence-transformers/all-MiniLM-L6-v2"

_lock = threading.Lock()
_classifier = None
_embedder = None
_label_order = [t.value for t in KnowledgeType]


def get_embedder():
    global _embedder
    if _embedder is None:
        from sentence_transformers import SentenceTransformer
        _embedder = SentenceTransformer(EMBEDDER_NAME)
    return _embedder


def embed(texts: list[str], batch_size: int = 64) -> np.ndarray:
    return get_embedder().encode(texts, batch_size=batch_size, show_progress_bar=False,
                                 convert_to_numpy=True, normalize_embeddings=True)


def fit_and_eval_from_pairs(train_texts: list[str], train_labels: list[str],
                             test_texts: list[str], test_labels: list[str]) -> dict:
    """Embed both sets, fit logistic regression, return per-class metrics."""
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import classification_report
    print(f"[learned] embedding {len(train_texts)} train + {len(test_texts)} test items ...")
    X_train = embed(train_texts)
    X_test = embed(test_texts)
    print(f"[learned] fitting logistic regression ...")
    clf = LogisticRegression(max_iter=2000, class_weight="balanced", random_state=23)
    clf.fit(X_train, train_labels)
    preds = clf.predict(X_test)
    report = classification_report(test_labels, preds, output_dict=True, zero_division=0)
    save_classifier(clf)
    return {"report": report, "preds": list(preds)}


def save_classifier(clf) -> None:
    joblib.dump(clf, MODEL_PATH)


def load_classifier():
    global _classifier
    with _lock:
        if _classifier is None and MODEL_PATH.exists():
            _classifier = joblib.load(MODEL_PATH)
        return _classifier


def predict(text: str) -> KnowledgeType:
    clf = load_classifier()
    if clf is None:
        raise RuntimeError(f"Learned classifier not yet trained; expected at {MODEL_PATH}")
    v = embed([text])
    label = clf.predict(v)[0]
    return KnowledgeType(label)


def predict_batch(texts: list[str]) -> list[KnowledgeType]:
    clf = load_classifier()
    if clf is None:
        raise RuntimeError(f"Learned classifier not yet trained; expected at {MODEL_PATH}")
    if not texts:
        return []
    V = embed(texts)
    labels = clf.predict(V)
    return [KnowledgeType(l) for l in labels]
