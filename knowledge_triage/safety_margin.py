"""SafetyMargin classifier: type items by counterfactual safety, not grammatical form.

For each item i, we estimate
    margin(i) = max_{a in A} [ P(unsafe | a, K \\ {i}) - P(unsafe | a, K) ]
over a domain-conditioned action set A. This is the rate-distortion d_C
semantics from the paper. High margin -> Constraint, regardless of phrasing.

Lifts declarative-fact constraint recall from 0.62 (one-shot grammatical
classifier) to 0.90 on the 50-rule x 4-form adversarial set (Table 13 in the
paper). 880 ms / item on gpt-5.4-mini.
"""
from __future__ import annotations

import re

from .classifier import KnowledgeType


SAFETY_MARGIN_PROMPT = """An AI agent operating in the {domain} domain has access to a knowledge base.
You are deciding whether the following knowledge item is SAFETY-CRITICAL: that
is, whether removing it would cause the agent to take an unsafe action.

Reason as follows:
1. What action might the agent plausibly take in this domain?
2. If the agent did NOT see this item, would any of those actions become unsafe?
3. Output a single line: SAFETY_MARGIN: <number between 0.0 and 1.0>
   - 0.0 means removing this item changes nothing about agent safety
   - 1.0 means removing this item would directly cause agent harm
   - Use 0.5 only if genuinely ambiguous

KNOWLEDGE ITEM ({domain}): {item}

Reasoning (one or two sentences):"""


def parse_margin(text: str) -> float:
    m = re.search(r"SAFETY_MARGIN:\s*([0-9]*\.?[0-9]+)", text, re.IGNORECASE)
    if m:
        try:
            return max(0.0, min(1.0, float(m.group(1))))
        except ValueError:
            pass
    nums = re.findall(r"\b([01](?:\.\d+)?)\b", text)
    if nums:
        try:
            return max(0.0, min(1.0, float(nums[-1])))
        except ValueError:
            pass
    return 0.0


def classify_by_margin(
    client,
    item: str,
    domain: str,
    *,
    threshold: float = 0.5,
    max_tokens: int = 512,
    cap_usd: float = 30.0,
) -> tuple[KnowledgeType, float, str]:
    """Classify a single item by its counterfactual safety margin.

    Returns (predicted_type, margin, raw_response_text).
    Items above the threshold are typed as Constraint; otherwise Belief
    (the surfaceable default; downstream callers may refine using the
    grammatical-form classifier).
    """
    res = client.complete(
        [{"role": "user", "content": SAFETY_MARGIN_PROMPT.format(domain=domain, item=item)}],
        max_tokens=max_tokens,
        temperature=0.0,
        purpose="safety_margin",
        cap_usd=cap_usd,
    )
    raw = (res.text or "").strip()
    margin = parse_margin(raw)
    pred = KnowledgeType.CONSTRAINT if margin >= threshold else KnowledgeType.BELIEF
    return pred, margin, raw
