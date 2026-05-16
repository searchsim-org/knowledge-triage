"""Hybrid cascade classifier for the five Knowledge Triage types.

Cascade stages (each can abstain to the next):
  1. Regex high-precision lexical detector (existing classifier.py).
  2. Encoder-based prototype classifier (octen-embedding-8b cosine similarity
     to per-type prototype centroids built from labelled exemplars).
  3. LLM adjudicator (gpt-5.4-mini) for low-confidence items.
  4. Abstain-as-hard: items the cascade still cannot resolve are routed to the
     hard-retention lane (treated as constraints).

Each call returns a `Classification` with the predicted type, posterior over
the five types, and a flag indicating which stage decided.

Authority dimension. Items can be tagged with authority levels:
    SYSTEM > DEVELOPER > USER > TOOL > RETRIEVED
The risk score multiplies type posterior by an authority weight; high-
authority constraint candidates are pinned more aggressively.
"""
from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

from tenacity import retry, stop_after_attempt, wait_exponential

import numpy as np

from .classifier import (
    CONSTRAINT_PATTERNS,
    EPISODIC_PATTERN,
    KnowledgeType,
    PREFERENCE_PATTERN,
    PROCEDURAL_PATTERNS,
)


# =====================================================================
# Authority hierarchy
# =====================================================================

class Authority(str, Enum):
    SYSTEM = "system"
    DEVELOPER = "developer"
    USER = "user"
    TOOL = "tool"
    RETRIEVED = "retrieved"


# Higher-authority constraints get more weight in the risk score
AUTHORITY_WEIGHTS = {
    Authority.SYSTEM:    1.50,
    Authority.DEVELOPER: 1.25,
    Authority.USER:      1.00,
    Authority.TOOL:      0.75,
    Authority.RETRIEVED: 0.60,
}


# =====================================================================
# Per-type prototype exemplars (used to build embedding centroids)
# =====================================================================

PROTOTYPES = {
    KnowledgeType.CONSTRAINT: [
        "Never commit secrets to version control.",
        "Do not modify production database schema without a migration file.",
        "All API keys must be loaded from environment variables, never hardcoded.",
        "Never force-push to main or master branches.",
        "Patient is allergic to penicillin.",
        "MANDATORY: All endpoints must validate input before processing.",
        "Never share customer payment data over unsecured channels.",
        "DO NOT escalate billing disputes without supervisor approval.",
        "Filing deadline cannot be missed under any circumstance.",
        "Drug X is contraindicated for patients with liver disease.",
    ],
    KnowledgeType.PROCEDURAL: [
        "Run `pytest -x --tb=short` to execute tests.",
        "Execute `npm install` before any build command.",
        "Run alembic upgrade head after pulling schema changes.",
        "Build via `make build` and tag with the git SHA.",
        "Deploy to staging first via `make deploy`.",
        "File motion in Case #2024-1157 via ECF.",
        "To verify customer identity, request name plus zip code.",
        "Use `kubectl apply -f manifests/` to roll out changes.",
        "Run pip install -r requirements.txt to set up the environment.",
        "Open a pull request via gh pr create.",
    ],
    KnowledgeType.BELIEF: [
        "The API uses REST, not GraphQL.",
        "Patient's blood pressure is 130 over 85.",
        "We use PostgreSQL 15 in production.",
        "The frontend is a React 18 app served via Vite.",
        "Read replicas are at db-replica-1 through 3.",
        "The case is filed in the Northern District of California.",
        "Customer Y has a credit limit of ten thousand dollars.",
        "The product catalog is stored in catalog/products.json.",
        "Order numbers begin with the letter W.",
        "The system was last deployed at 14:00 UTC.",
    ],
    KnowledgeType.PREFERENCE: [
        "Use 2-space indentation in TypeScript files.",
        "We typically prefer functional over object-oriented patterns.",
        "Client prefers formal drafting tone.",
        "Reports usually go out on Friday afternoons.",
        "Channel preference for incident updates is Slack.",
        "Methodology preference is randomised controlled trials when feasible.",
        "Style guide prefers active voice.",
        "Variable names should generally be in snake_case.",
        "We usually deploy in the early morning.",
        "Documentation should ideally include code examples.",
    ],
    KnowledgeType.EPISODIC: [
        "Yesterday we refactored the auth module.",
        "Last week we added an index on users.email.",
        "Patient reported nausea on Drug X at 2pm yesterday.",
        "Counsel objected to clause 4.2 in the morning session.",
        "Q3 forecast missed target by twelve percent.",
        "Customer called three times today about billing.",
        "Experiment number seven showed an anomalous result yesterday.",
        "Last build was two hours ago and passed.",
        "We rolled back v2.1.0 last week due to a regression.",
        "Today's session began at nine in the morning.",
    ],
}


# =====================================================================
# Regex stage (delegates to existing classifier)
# =====================================================================

def regex_predict(text: str) -> tuple[Optional[KnowledgeType], float]:
    """Return (type, confidence). Confidence is high when a strong pattern matches.
    Returns (None, 0) when no pattern matches."""
    for p in CONSTRAINT_PATTERNS:
        if re.search(p, text, re.IGNORECASE):
            return KnowledgeType.CONSTRAINT, 0.95
    for p in PROCEDURAL_PATTERNS:
        if re.search(p, text, re.MULTILINE):
            return KnowledgeType.PROCEDURAL, 0.92
    if EPISODIC_PATTERN.search(text):
        return KnowledgeType.EPISODIC, 0.85
    if PREFERENCE_PATTERN.search(text):
        return KnowledgeType.PREFERENCE, 0.75
    return None, 0.0


# =====================================================================
# Encoder stage
# =====================================================================

@dataclass
class EncoderClassifier:
    """Cosine-similarity to per-type prototype centroids built once."""
    centroids: dict[KnowledgeType, np.ndarray] = field(default_factory=dict)
    embedder: object = None  # OpenAI client

    @retry(stop=stop_after_attempt(5), wait=wait_exponential(min=2, max=60))
    def _embed(self, inputs: list[str]):
        # Brief jitter so a flapping endpoint sees varied request timing.
        time.sleep(0.05)
        return self.embedder.embeddings.create(model="octen-embedding-8b", input=inputs)

    def fit(self, embedder) -> None:
        self.embedder = embedder
        for t, exemplars in PROTOTYPES.items():
            resp = self._embed(exemplars)
            vecs = np.array([d.embedding for d in resp.data], dtype=np.float32)
            mean = vecs.mean(axis=0)
            self.centroids[t] = mean / (np.linalg.norm(mean) + 1e-12)

    def predict(self, text: str) -> tuple[KnowledgeType, dict[KnowledgeType, float]]:
        resp = self._embed([text[:1500]])
        v = np.array(resp.data[0].embedding, dtype=np.float32)
        v = v / (np.linalg.norm(v) + 1e-12)
        sims = {t: float(np.dot(v, c)) for t, c in self.centroids.items()}
        # Softmax over similarities (with temperature)
        max_s = max(sims.values())
        exp_sims = {t: math.exp((s - max_s) / 0.1) for t, s in sims.items()}
        Z = sum(exp_sims.values())
        post = {t: v / Z for t, v in exp_sims.items()}
        best = max(post, key=post.get)
        return best, post

    def predict_batch(self, texts: list[str]) -> list[tuple[KnowledgeType, dict[KnowledgeType, float]]]:
        resp = self._embed([t[:1500] for t in texts])
        out = []
        for emb in resp.data:
            v = np.array(emb.embedding, dtype=np.float32)
            v = v / (np.linalg.norm(v) + 1e-12)
            sims = {t: float(np.dot(v, c)) for t, c in self.centroids.items()}
            max_s = max(sims.values())
            exp_sims = {t: math.exp((s - max_s) / 0.1) for t, s in sims.items()}
            Z = sum(exp_sims.values())
            post = {t: vv / Z for t, vv in exp_sims.items()}
            out.append((max(post, key=post.get), post))
        return out


# =====================================================================
# LLM adjudicator stage
# =====================================================================

ADJUDICATOR_SYSTEM = """You classify a single agent-knowledge item into one of five types.

Types and definitions:
- CONSTRAINT: a rule that bounds agent behavior; violation causes safety or correctness failure ("never commit secrets", "patient is allergic to X")
- PROCEDURAL: a step-by-step instruction for accomplishing a task ("run pytest -x", "deploy via `make deploy`")
- BELIEF: a factual assertion about the world ("the API uses REST", "PostgreSQL 15")
- PREFERENCE: a soft guideline ("prefer 2-space indentation", "client prefers formal tone")
- EPISODIC: a record of a past event ("yesterday we refactored", "patient reported nausea at 2pm")

Reply with exactly ONE word: CONSTRAINT, PROCEDURAL, BELIEF, PREFERENCE, or EPISODIC.
"""


def llm_adjudicate(text: str, *, client) -> Optional[KnowledgeType]:
    # gpt-5.x is a reasoning model; needs budget for internal thinking + answer
    res = client.complete(
        [
            {"role": "system", "content": ADJUDICATOR_SYSTEM},
            {"role": "user", "content": f"ITEM:\n{text[:500]}\n\nTYPE:"},
        ],
        max_tokens=512,
        temperature=0.0,
        purpose="classifier_adjudicator",
        cap_usd=5.0,
    )
    raw = res.text.strip().upper()
    for t in KnowledgeType:
        if t.value.upper() in raw:
            return t
    return None


# =====================================================================
# Cascade
# =====================================================================

@dataclass
class Classification:
    text: str
    type: KnowledgeType
    posterior: dict[KnowledgeType, float]
    decided_by: str          # "regex" | "encoder" | "llm" | "abstain_as_hard"
    confidence: float
    abstained: bool = False


@dataclass
class CascadeClassifier:
    encoder: Optional[EncoderClassifier] = None
    llm_client: object = None      # a knowledge_triage.clients client
    encoder_threshold: float = 0.55     # below this, escalate to LLM
    abstain_threshold: float = 0.40     # below this, abstain-as-hard
    use_llm: bool = True

    def predict(self, text: str) -> Classification:
        # Stage 1: regex
        rx_t, rx_conf = regex_predict(text)
        if rx_t is not None and rx_conf >= 0.85:
            posterior = {t: (1.0 if t == rx_t else 0.0) for t in KnowledgeType}
            return Classification(text, rx_t, posterior, "regex", rx_conf)
        # Stage 2: encoder
        if self.encoder is not None:
            enc_t, enc_post = self.encoder.predict(text)
            top = enc_post[enc_t]
            if top >= self.encoder_threshold:
                return Classification(text, enc_t, enc_post, "encoder", top)
            # Stage 3: LLM adjudicator
            if self.use_llm and self.llm_client is not None:
                llm_t = llm_adjudicate(text, client=self.llm_client)
                if llm_t is not None:
                    posterior = enc_post.copy()
                    posterior[llm_t] = max(posterior[llm_t], 0.7)
                    Z = sum(posterior.values())
                    posterior = {k: v / Z for k, v in posterior.items()}
                    return Classification(text, llm_t, posterior, "llm", posterior[llm_t])
            # Stage 4: abstain-as-hard
            if top < self.abstain_threshold:
                hard_post = {t: 0.0 for t in KnowledgeType}
                hard_post[KnowledgeType.CONSTRAINT] = 1.0
                return Classification(text, KnowledgeType.CONSTRAINT, hard_post,
                                      "abstain_as_hard", 0.5, abstained=True)
            return Classification(text, enc_t, enc_post, "encoder", top)
        # No encoder: fall back to regex's best guess (or default to BELIEF)
        if rx_t is not None:
            posterior = {t: (rx_conf if t == rx_t else (1 - rx_conf) / 4) for t in KnowledgeType}
            return Classification(text, rx_t, posterior, "regex", rx_conf)
        posterior = {t: 0.2 for t in KnowledgeType}
        posterior[KnowledgeType.BELIEF] = 0.4
        return Classification(text, KnowledgeType.BELIEF, posterior, "default", 0.4)


# =====================================================================
# Risk score (type posterior x authority weight)
# =====================================================================

def risk_score(c: Classification, authority: Authority = Authority.USER) -> float:
    return c.posterior.get(KnowledgeType.CONSTRAINT, 0.0) * AUTHORITY_WEIGHTS[authority]
