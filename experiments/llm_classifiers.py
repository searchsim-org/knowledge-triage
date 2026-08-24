"""Single-LLM classifier comparison across 4 models on the same 200-item set.

Replaces the prior gpt-5.4-nano-only test (which collapsed to 0.00 constraint
recall, suspiciously). Adds logging of raw outputs so we can tell whether the
0.00 is a real model failure or a measurement artefact (truncated reasoning
output → falls back to default class).

Models:
  - openai/gpt-5.4-nano (re-run with logging)
  - openai/gpt-5.4-mini (the actually-strong cheap OpenAI model)
  - claude_code/claude-sonnet-4-6 (via Max-200 SDK, $0 marginal)
  - claude_code/claude-opus-4-7 (via Max-200 SDK, $0 marginal, higher quota cost)
"""
from __future__ import annotations

import json
import statistics
import time
from collections import Counter

from sklearn.metrics import classification_report

from knowledge_triage.classifier import KnowledgeType
from knowledge_triage.classifier_cascade import ADJUDICATOR_SYSTEM
from knowledge_triage.clients import get_client, ClaudeUsageLimitReached
from experiments._helpers import RESULTS

ABLATION_LABELS_PATH = RESULTS / "exp_classifier_ablation_labels_n200_seed23.json"


def classify(text: str, client, max_tokens: int) -> tuple[KnowledgeType, str]:
    """Returns (predicted_type, raw_response_text). Raw text logged for diagnosis."""
    res = client.complete(
        [
            {"role": "system", "content": ADJUDICATOR_SYSTEM},
            {"role": "user", "content": f"ITEM: {text[:400]}\n\nTYPE:"},
        ],
        max_tokens=max_tokens,
        temperature=0.0,
        purpose="llm_classifier_compare",
        cap_usd=3.0,
    )
    raw = (res.text or "").strip()
    raw_upper = raw.upper()
    for t in KnowledgeType:
        if t.value.upper() in raw_upper:
            return t, raw
    return KnowledgeType.BELIEF, raw  # default fallback


def main():
    out: dict = {"name": "v4_llm_classifier_compare"}
    print("Loading 200-item ground truth ...")
    gt = json.loads(ABLATION_LABELS_PATH.read_text())
    test_texts = gt["items"]
    test_labels = gt["labels"]
    print(f"  {len(test_texts)} items, label dist: {Counter(test_labels)}")

    targets = [
        ("openai:gpt-5.4-nano", 1024, False),     # higher max_tokens for reasoning budget
        ("openai:gpt-5.4-mini", 1024, False),
        ("claude_code:claude-sonnet-4-6", 256, True),
        ("claude_code:claude-opus-4-7",   256, True),
        ("passau:qwen3-next-80b-a3b-instruct",  256, False),   # open-weight via custom endpoint
    ]

    out["per_model"] = {}
    for spec, max_toks, is_sdk in targets:
        print(f"\n=== {spec} (max_tokens={max_toks}) ===")
        try:
            client = get_client(spec, wait_on_limit=True) if is_sdk else get_client(spec)
        except Exception as e:
            print(f"  client setup failed: {e}")
            out["per_model"][spec] = {"error": f"client_setup: {e}"}
            continue

        preds: list[str] = []
        latencies: list[float] = []
        empty_responses = 0
        first_5_raw: list[str] = []

        for i, t in enumerate(test_texts):
            t0 = time.time()
            try:
                p, raw = classify(t, client, max_toks)
            except ClaudeUsageLimitReached as e:
                print(f"  quota hit at {i+1}/{len(test_texts)}; aborting model")
                break
            except Exception as e:
                p = KnowledgeType.BELIEF
                raw = f"<error: {type(e).__name__}>"
            latencies.append(time.time() - t0)
            preds.append(p.value)
            if not raw or raw == "":
                empty_responses += 1
            if i < 5:
                first_5_raw.append({"item": t[:80], "label": test_labels[i],
                                     "raw": raw[:120], "pred": p.value})
            if (i + 1) % 25 == 0:
                print(f"  {i+1}/{len(test_texts)} done, avg latency {statistics.mean(latencies)*1000:.0f}ms, empty={empty_responses}")

        if len(preds) < len(test_texts):
            # Fill missing predictions with BELIEF default to keep classification_report happy
            preds.extend([KnowledgeType.BELIEF.value] * (len(test_texts) - len(preds)))

        report = classification_report(test_labels, preds, output_dict=True, zero_division=0)
        out["per_model"][spec] = {
            "report": report,
            "mean_latency_sec": round(statistics.mean(latencies), 4) if latencies else None,
            "empty_response_count": empty_responses,
            "first_5_raw": first_5_raw,
        }
        print(f"  C-Recall={report.get('constraint',{}).get('recall',0):.2f}  "
              f"C-F1={report.get('constraint',{}).get('f1-score',0):.2f}  "
              f"macro_F1={report.get('macro avg',{}).get('f1-score',0):.2f}  "
              f"acc={report.get('accuracy',0):.2f}  "
              f"empty={empty_responses}/{len(preds)}")
        print(f"  first 3 raw responses:")
        for r in first_5_raw[:3]:
            print(f"    label={r['label']:10s} pred={r['pred']:10s} raw={r['raw']!r}")

    out["status"] = "ok"
    (RESULTS / "exp_v4_llm_classifier_compare.json").write_text(json.dumps(out, indent=2, default=str))
    print(f"\n  -> {RESULTS / 'exp_v4_llm_classifier_compare.json'}")

    # Pretty summary
    print(f"\n{'spec':40s} {'C-Rec':>7s} {'C-F1':>6s} {'mF1':>6s} {'acc':>6s} {'lat':>8s} {'empty':>6s}")
    for spec, d in out["per_model"].items():
        if "error" in d:
            print(f"{spec:40s} {d['error']}")
            continue
        r = d["report"]
        cr = r.get("constraint", {}).get("recall", 0)
        cf = r.get("constraint", {}).get("f1-score", 0)
        mf = r.get("macro avg", {}).get("f1-score", 0)
        ac = r.get("accuracy", 0)
        lat = d.get("mean_latency_sec", 0)
        em = d.get("empty_response_count", 0)
        print(f"{spec:40s} {cr:>7.2f} {cf:>6.2f} {mf:>6.2f} {ac:>6.2f} {lat*1000:>6.0f}ms {em:>6d}")


if __name__ == "__main__":
    main()
