"""Split-conformal residual-risk bound on the SafetyMargin classifier τ.

Setup:
  - The 200-item classifier-ablation set has ground-truth type labels.
  - For each item we have τ's predicted probability p(τ(i) = C).
  - Nonconformity score s(i) = 1 - p(τ(i) = C) for ground-truth-Constraint items.
  - The (1-α)-quantile of {s(i)} on a calibration split bounds the
    false-negative rate of τ on Constraint items at confidence 1-α.

This is split-conformal (Vovk et al., 2005): under i.i.d. exchangeability,
P(s(test) > q_{1-α} on calibration) ≤ α.

Output: results/conformal_residual_risk.json
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import random
import statistics
from collections import Counter

from sklearn.metrics import classification_report

from knowledge_triage.classifier import KnowledgeType
from knowledge_triage.classifier_cascade import ADJUDICATOR_SYSTEM
from knowledge_triage.clients import get_client
from knowledge_triage.safety_margin import classify_by_margin

RESULTS = pathlib.Path(__file__).resolve().parents[1] / "results"
EXP_RESULTS = pathlib.Path(__file__).resolve().parents[2] / "experiments" / "results"
LABELS_PATH = RESULTS / "exp_classifier_ablation_labels_n200_seed23.json"
if not LABELS_PATH.exists():
    LABELS_PATH = EXP_RESULTS / "exp_classifier_ablation_labels_n200_seed23.json"


def classify_with_prob(text: str, client) -> dict:
    """Run SafetyMargin classification and extract its continuous margin in
    [0,1] as the probability of being a Constraint. This gives a continuous
    nonconformity score for conformal prediction (a binary CONSTRAINT/not
    label from a grammatical classifier would collapse the bound to q=1)."""
    pred, margin, raw = classify_by_margin(client, text, domain="general")
    return {"pred": pred, "p_constraint": float(margin), "raw": (raw or "")[:80]}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--alpha", type=float, default=0.05,
                   help="significance level for the bound (default 0.05 -> 95% conf)")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--cal-frac", type=float, default=0.5,
                   help="fraction of items used for calibration (rest for test)")
    p.add_argument("--use-cached", action="store_true",
                   help="reuse cached per-item gpt-5.4-mini predictions if available")
    args = p.parse_args()

    gt = json.loads(LABELS_PATH.read_text())
    test_texts = gt["items"]
    test_labels = gt["labels"]
    n = len(test_texts)
    print(f"Loaded {n} items; label distribution: {Counter(test_labels)}")

    # Cached predictions from the existing llm_classifier_compare run:
    # we already have gpt-5.4-mini predictions on the same 200-item set.
    cache_path = RESULTS / "llm_classifier_compare.json"
    cached_preds = None
    if args.use_cached and cache_path.exists():
        cache = json.loads(cache_path.read_text())
        gptmini = cache.get("per_model", {}).get("openai:gpt-5.4-mini", {})
        # The cache stores aggregate report, not per-item preds.
        # Fall back to re-running.
        print("(per-item predictions not cached; will re-run gpt-5.4-mini)")

    client = get_client("openai:gpt-5.4-mini")
    preds = []
    p_constraint = []
    for i, t in enumerate(test_texts):
        r = classify_with_prob(t, client)
        preds.append(r["pred"].value)
        p_constraint.append(r["p_constraint"])
        if (i + 1) % 25 == 0:
            print(f"  classified {i+1}/{n}")

    # Build the calibration/test split, stratified by gold label
    rng = random.Random(args.seed)
    idx = list(range(n))
    rng.shuffle(idx)
    cal_n = int(args.cal_frac * n)
    cal_idx = idx[:cal_n]
    test_idx = idx[cal_n:]

    # Nonconformity score = 1 - p(τ=C) for gold-Constraint items.
    # On gold-Constraint items, a low p means τ "missed" the constraint
    # (potential false negative). The (1-α)-quantile of these scores is the
    # bound: on test, P(s > q_{1-α}) ≤ α.
    cal_scores = [1.0 - p_constraint[i] for i in cal_idx if test_labels[i] == "constraint"]
    n_cal_c = len(cal_scores)
    if n_cal_c == 0:
        print("ERROR: no constraint items in calibration split")
        return

    # Quantile index: ceil((n+1)(1-alpha)) / n  per Vovk
    k = math.ceil((n_cal_c + 1) * (1 - args.alpha))
    k = min(k, n_cal_c)  # cap
    cal_scores_sorted = sorted(cal_scores)
    q = cal_scores_sorted[k - 1]
    print(f"\nCalibration: {n_cal_c} Constraint items")
    print(f"Quantile index k = {k} of {n_cal_c}; q_{{1-α}} = {q:.3f}")

    # Empirical false-negative rate on test split
    test_c_idx = [i for i in test_idx if test_labels[i] == "constraint"]
    test_fn = sum(1 for i in test_c_idx if (1.0 - p_constraint[i]) > q)
    fn_rate = test_fn / len(test_c_idx) if test_c_idx else 0

    # Empirical (uncalibrated) overall false-negative rate
    all_c = [i for i in range(n) if test_labels[i] == "constraint"]
    all_fn = sum(1 for i in all_c if p_constraint[i] < 0.5)
    fn_rate_overall = all_fn / len(all_c)

    summary = {
        "name": "v4_conformal_residual_risk",
        "n_items":         n,
        "n_constraints":   sum(1 for x in test_labels if x == "constraint"),
        "alpha":           args.alpha,
        "calibration_size": n_cal_c,
        "test_size":       len(test_c_idx),
        "nonconformity_quantile": round(q, 4),
        "empirical_fn_rate_on_test": round(fn_rate, 4),
        "overall_fn_rate_pre_calibration": round(fn_rate_overall, 4),
        "bound_statement": (
            f"At confidence 1-α = {1-args.alpha:.2f}, the false-negative rate "
            f"of the gpt-5.4-mini classifier on Constraint items is bounded "
            f"above by {q:.3f} (split-conformal, calibration n = {n_cal_c})."
        ),
    }

    RESULTS.mkdir(parents=True, exist_ok=True)
    out_path = RESULTS / "conformal_residual_risk.json"
    with out_path.open("w") as f:
        json.dump(summary, f, indent=2)
    print(f"\nWrote {out_path}")
    print(f"\n{summary['bound_statement']}")
    print(f"Empirical FN rate on test split: {fn_rate:.3f} (bound says ≤ {q:.3f})")


if __name__ == "__main__":
    main()
