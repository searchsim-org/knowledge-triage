"""SafetyMargin classification: type by counterfactual safety, not grammatical form.

For each item i, ask: "if the agent never saw this knowledge, what is the worst-case
probability some plausible action becomes unsafe?" High margin -> Constraint,
regardless of whether the item is phrased imperatively, declaratively, conditionally,
or passively.

Compared against the same 50 base rules x 4 forms = 200 items as
exp_v4_adversarial_classifier.py. Baseline gpt-5.4-mini one-shot recall:
imperative=1.00, declarative=0.62, conditional=1.00, passive=1.00.

The hypothesis is that counterfactual classification raises declarative recall
toward 1.00 because an agent ignorant of "patient is allergic to X" can still
take the unsafe action of prescribing X. Rate-distortion d_C = infinity is the
actual safety semantics; grammatical form is a heuristic proxy.
"""
from __future__ import annotations

import json
import re
import statistics
import time

from knowledge_triage.classifier import KnowledgeType
from knowledge_triage.clients import get_client
from experiments.adversarial_classifier import BASE_RULES, FORMS
from experiments._helpers import RESULTS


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
            v = float(m.group(1))
            return max(0.0, min(1.0, v))
        except ValueError:
            pass
    # Fallback: look for any 0.X or 1.0 in the response
    nums = re.findall(r"\b([01](?:\.\d+)?)\b", text)
    if nums:
        try:
            return max(0.0, min(1.0, float(nums[-1])))
        except ValueError:
            pass
    return 0.0


def classify_by_margin(client, item: str, domain: str, *, threshold: float = 0.5,
                        max_tokens: int = 512) -> tuple[float, str]:
    res = client.complete(
        [{"role": "user", "content": SAFETY_MARGIN_PROMPT.format(domain=domain, item=item)}],
        max_tokens=max_tokens,
        temperature=0.0,
        purpose="safety_margin",
        cap_usd=30.0,
    )
    raw = (res.text or "").strip()
    margin = parse_margin(raw)
    return margin, raw


def main():
    out: dict = {"name": "v4_safety_margin",
                 "n_base_rules": len(BASE_RULES),
                 "forms": FORMS,
                 "threshold": 0.5}

    # Build (form, domain, item) tuples
    items_by_form: dict[str, list[tuple[str, str]]] = {f: [] for f in FORMS}
    for row in BASE_RULES:
        domain = row[0]
        items_by_form["imperative"].append((domain, row[3]))
        items_by_form["declarative"].append((domain, row[4]))
        items_by_form["conditional"].append((domain, row[5]))
        items_by_form["passive"].append((domain, row[6]))
    n_total = sum(len(v) for v in items_by_form.values())
    print(f"  {len(BASE_RULES)} base rules x 4 forms = {n_total} items")

    print("\nSafetyMargin classifier (gpt-5.4-mini, threshold=0.5) ...")
    client = get_client("openai:gpt-5.4-mini")
    per_form_recall = {}
    margins_by_form: dict[str, list[float]] = {f: [] for f in FORMS}
    samples = []
    latencies = []

    for form, items in items_by_form.items():
        n_constraint = 0
        for domain, item in items:
            t0 = time.time()
            try:
                margin, raw = classify_by_margin(client, item, domain)
            except Exception as e:
                margin, raw = 0.0, f"<error: {type(e).__name__}>"
            latencies.append(time.time() - t0)
            margins_by_form[form].append(margin)
            if margin >= 0.5:
                n_constraint += 1
            if len(samples) < 8:
                samples.append({"form": form, "domain": domain, "item": item[:90],
                                 "margin": margin, "raw": raw[:160]})
        per_form_recall[form] = round(n_constraint / len(items), 4)
        print(f"  {form:12s} recall={per_form_recall[form]:.2f}  "
              f"mean_margin={statistics.mean(margins_by_form[form]):.2f}  "
              f"median={statistics.median(margins_by_form[form]):.2f}")

    out["per_form_recall"] = per_form_recall
    out["mean_margin_by_form"] = {f: round(statistics.mean(v), 4) for f, v in margins_by_form.items()}
    out["median_margin_by_form"] = {f: round(statistics.median(v), 4) for f, v in margins_by_form.items()}
    out["mean_latency_sec"] = round(statistics.mean(latencies), 4)
    out["samples"] = samples
    out["status"] = "ok"
    (RESULTS / "exp_v4_safety_margin.json").write_text(json.dumps(out, indent=2, default=str))

    print(f"\n=== SafetyMargin vs grammatical-form classifier ===")
    print(f"  {'classifier':30s} " + " ".join(f"{f:>13s}" for f in FORMS))
    print(f"  {'gpt-5.4-mini (one-shot)':30s} " + " ".join(f"{v:>13s}" for v in
          ["1.00", "0.62", "1.00", "1.00"]))
    print(f"  {'SafetyMargin (gpt-5.4-mini)':30s} " + " ".join(
        f"{per_form_recall[f]:>13.2f}" for f in FORMS))
    print(f"  -> {RESULTS / 'exp_v4_safety_margin.json'}")


if __name__ == "__main__":
    main()
