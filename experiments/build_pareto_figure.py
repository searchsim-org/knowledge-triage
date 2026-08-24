"""Generate Pareto curve figure: per-item latency vs constraint recall.

Uses existing classifier results (llm_classifier_compare.json,
adversarial_classifier.json, safety_margin.json) plus the static
ablation table values for cheap baselines.

Output: paper/figures/classifier_pareto.pdf
"""
import json
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parents[1]
PAPER_FIGS = ROOT.parent / "paper" / "figures"


def load_data():
    with open(ROOT / "results" / "llm_classifier_compare.json") as f:
        llm = json.load(f)
    with open(ROOT / "results" / "safety_margin.json") as f:
        sm = json.load(f)
    return llm, sm


def main():
    llm, sm = load_data()

    # Each entry: (label, recall, latency_ms, marker, family)
    points = [
        ("Regex",            0.60, 0.5,   "s", "cheap"),
        ("Encoder",          0.27, 387,   "s", "cheap"),
        ("Regex+Enc.",       0.70, 266,   "s", "cheap"),
        ("Distilled",        0.77, 5,     "s", "cheap"),
    ]

    # Add LLM variants from llm_classifier_compare
    name_map = {
        "openai:gpt-5.4-nano":          "gpt-5.4-nano",
        "openai:gpt-5.4-mini":          "gpt-5.4-mini",
        "claude_code:claude-sonnet-4-6": "Sonnet 4.6",
        "claude_code:claude-opus-4-7":   "Opus 4.7",
    }
    for k, label in name_map.items():
        m = llm["per_model"][k]
        r = m["report"]["constraint"]["recall"]
        lat_ms = m.get("mean_latency_sec", 0) * 1000
        points.append((label, r, lat_ms, "o", "llm"))

    # Cascade (from Table 9 baseline values)
    points.append(("Selective cascade", 0.93, 1096, "D", "cascade"))
    points.append(("Selective+abstain", 0.90, 1008, "D", "cascade"))

    # SafetyMargin: take min recall across forms as worst-case constraint recall
    sm_min = min(sm["per_form_recall"].values())  # worst-case form
    sm_lat_ms = sm["mean_latency_sec"] * 1000
    points.append(("SafetyMargin (default)", sm_min, sm_lat_ms, "*", "safety"))

    # For the adversarial-view Pareto we need the min-across-forms recall
    # for the grammatical classifiers too.
    with open(ROOT / "results" / "adversarial_classifier.json") as f:
        adv = json.load(f)
    # Build dict: classifier_name -> min recall across forms
    adv_min_recall = {}
    for k, forms in adv.get("per_classifier", {}).items():
        # forms is a dict like {imperative:..., declarative:..., conditional:..., passive:...}
        # exclude any non-form keys (like mean_latency_sec)
        form_recalls = [v for kk, v in forms.items()
                        if kk in ("imperative", "declarative", "conditional", "passive")]
        if form_recalls:
            adv_min_recall[k] = min(form_recalls)

    # Identify Pareto frontier (lower latency, higher recall is better)
    def is_pareto(p, others):
        for o in others:
            if o is p:
                continue
            # o dominates p if o has higher recall AND lower latency
            if o[1] >= p[1] and o[2] <= p[2] and (o[1] > p[1] or o[2] < p[2]):
                return False
        return True

    pareto = [p for p in points if is_pareto(p, points)]
    pareto.sort(key=lambda p: p[2])  # sort by latency

    # Build a parallel "adversarial-view" point set: only variants that have
    # adversarial measurements (we don't extrapolate AAC numbers).
    adv_key_map = {
        "Regex":              "regex_baseline",
        "gpt-5.4-mini":       "gpt-5.4-mini",
        "Selective cascade":  "selective",
    }
    adv_points = []
    for label, recall, lat_ms, marker, family in points:
        adv_key = adv_key_map.get(label)
        if adv_key and adv_key in adv_min_recall:
            adv_points.append((label, adv_min_recall[adv_key], lat_ms, marker, family))
        elif label == "SafetyMargin (default)":
            adv_points.append((label, sm_min, lat_ms, marker, family))
        # variants without adversarial measurements are omitted from the adv panel

    adv_pareto = [p for p in adv_points if is_pareto(p, adv_points)]
    adv_pareto.sort(key=lambda p: p[2])

    # Plot two subplots: AAC-view (left) and adversarial-view (right)
    fig, (ax, ax2) = plt.subplots(1, 2, figsize=(11, 4.2), sharey=True)

    color_map = {
        "cheap":   "#94A3B8",
        "llm":     "#0F766E",
        "cascade": "#D97706",
        "safety":  "#2563EB",
    }

    def draw_panel(axx, pts, pareto_pts, title):
        for label, recall, lat_ms, marker, family in pts:
            axx.scatter(lat_ms, recall, s=80 if family == "safety" else 60,
                        marker=marker, color=color_map[family],
                        edgecolors="black", linewidths=0.6, zorder=3)
            dx, dy = 30, 0.012
            if family == "safety":
                dy = -0.03
            elif family == "cheap":
                dx = 10
            axx.annotate(label, (lat_ms, recall),
                         xytext=(lat_ms * 1.15 + dx, recall + dy),
                         fontsize=8, color="black")
        px = [p[2] for p in pareto_pts]
        py = [p[1] for p in pareto_pts]
        axx.plot(px, py, "k--", alpha=0.4, linewidth=1.2,
                 label=f"Pareto frontier", zorder=2)
        axx.set_xscale("log")
        axx.set_xlabel("Per-item latency (ms, log scale)", fontsize=10)
        axx.set_xlim(0.3, 8000)
        axx.set_ylim(0.0, 1.05)
        axx.grid(True, which="both", alpha=0.2)
        axx.legend(loc="lower right", fontsize=9, frameon=True)
        axx.set_title(title, fontsize=10)

    draw_panel(ax, points, pareto,
               "(a) Imperative-heavy view (AAC, c-recall)")
    ax.set_ylabel("Constraint recall", fontsize=10)
    draw_panel(ax2, adv_points, adv_pareto,
               "(b) Adversarial-form view (worst-case form recall)")
    plt.tight_layout()

    out = PAPER_FIGS / "classifier_pareto.pdf"
    out.parent.mkdir(parents=True, exist_ok=True)
    plt.savefig(out, bbox_inches="tight")
    print(f"Wrote {out}")

    # Also write a JSON summary
    summary = {
        "name": "v4_classifier_pareto",
        "aac_view": {
            "points": [
                {"label": p[0], "recall": p[1], "latency_ms": p[2], "family": p[4]}
                for p in points
            ],
            "pareto_frontier": [p[0] for p in pareto],
        },
        "adversarial_view": {
            "points": [
                {"label": p[0], "recall": p[1], "latency_ms": p[2], "family": p[4]}
                for p in adv_points
            ],
            "pareto_frontier": [p[0] for p in adv_pareto],
        },
    }
    with open(ROOT / "results" / "classifier_pareto.json", "w") as f:
        json.dump(summary, f, indent=2)
    print(f"Wrote results/classifier_pareto.json")
    print(f"AAC-view Pareto: {summary['aac_view']['pareto_frontier']}")
    print(f"Adv-view Pareto: {summary['adversarial_view']['pareto_frontier']}")


if __name__ == "__main__":
    main()
