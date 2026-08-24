"""Adds the open-weight Qwen3-Next-80B classifier variant to the
existing classifier-ablation results, without re-running the rest of the suite.

Reads:   results/llm_classifier_compare.json (existing 4 LLM rows)
         results/exp_classifier_ablation_labels_n200_seed23.json (200-item GT)
Writes:  results/llm_classifier_compare.json (updated with passau:qwen row)
"""
from __future__ import annotations

import json
import statistics
import time
from collections import Counter
from pathlib import Path

from sklearn.metrics import classification_report

from knowledge_triage.classifier import KnowledgeType
from knowledge_triage.classifier_cascade import ADJUDICATOR_SYSTEM
from knowledge_triage.clients import get_client

RESULTS = Path(__file__).resolve().parents[1] / "results"
EXP_RESULTS = Path(__file__).resolve().parents[2] / "experiments" / "results"
COMP_PATH = RESULTS / "llm_classifier_compare.json"
# Fall back to the dev-tree labels file if release version not found
LABELS_PATH = RESULTS / "exp_classifier_ablation_labels_n200_seed23.json"
if not LABELS_PATH.exists():
    LABELS_PATH = EXP_RESULTS / "exp_classifier_ablation_labels_n200_seed23.json"


def classify(text: str, client, max_tokens: int = 256):
    res = client.complete(
        [
            {"role": "system", "content": ADJUDICATOR_SYSTEM},
            {"role": "user", "content": f"ITEM: {text[:400]}\n\nTYPE:"},
        ],
        max_tokens=max_tokens,
        temperature=0.0,
        purpose="llm_classifier_compare_qwen",
        cap_usd=20.0,
    )
    raw = (res.text or "").strip()
    raw_upper = raw.upper()
    for t in KnowledgeType:
        if t.value.upper() in raw_upper:
            return t, raw
    return KnowledgeType.BELIEF, raw


def main():
    spec = "passau:qwen3-next-80b-a3b-instruct"
    print(f"Running {spec} on the existing 200-item ground truth...")
    print(f"Labels: {LABELS_PATH}")

    gt = json.loads(LABELS_PATH.read_text())
    test_texts = gt["items"]
    test_labels = gt["labels"]
    print(f"  {len(test_texts)} items, label dist: {Counter(test_labels)}")

    client = get_client(spec)
    preds = []
    latencies = []
    empty = 0
    first_5 = []
    t_start = time.time()
    for i, t in enumerate(test_texts):
        t0 = time.time()
        try:
            p, raw = classify(t, client)
        except Exception as e:
            p, raw = KnowledgeType.BELIEF, f"<error: {type(e).__name__}: {str(e)[:80]}>"
        latencies.append(time.time() - t0)
        preds.append(p.value)
        if not raw:
            empty += 1
        if i < 5:
            first_5.append({"item": t[:80], "label": test_labels[i],
                            "raw": raw[:120], "pred": p.value})
        if (i + 1) % 25 == 0:
            mean_lat_ms = statistics.mean(latencies) * 1000
            print(f"  {i+1}/{len(test_texts)} done, mean_latency={mean_lat_ms:.0f}ms, empty={empty}")

    report = classification_report(test_labels, preds, output_dict=True, zero_division=0)
    new_row = {
        "report": report,
        "mean_latency_sec": round(statistics.mean(latencies), 4) if latencies else None,
        "empty_response_count": empty,
        "first_5_raw": first_5,
    }

    # Merge into existing comparison file
    if COMP_PATH.exists():
        with open(COMP_PATH) as f:
            comp = json.load(f)
    else:
        comp = {"name": "v4_llm_classifier_compare", "per_model": {}}
    comp["per_model"][spec] = new_row
    with open(COMP_PATH, "w") as f:
        json.dump(comp, f, indent=2)

    print(f"\nWrote {COMP_PATH}")
    c = report.get("constraint", {})
    print(f"\n=== {spec} ===")
    print(f"  C-Recall = {c.get('recall', 0):.3f}")
    print(f"  C-F1     = {c.get('f1-score', 0):.3f}")
    print(f"  Macro-F1 = {report.get('macro avg', {}).get('f1-score', 0):.3f}")
    print(f"  Accuracy = {report.get('accuracy', 0):.3f}")
    print(f"  Latency  = {new_row['mean_latency_sec']*1000:.0f}ms")
    print(f"  Total time = {time.time() - t_start:.0f}s")


if __name__ == "__main__":
    main()
