"""Phrasing distribution of safety-critical text in production corpora.

For each safety-critical sentence in (a) openFDA drug labels (BOXED WARNING and
CONTRAINDICATIONS fields) and (b) LegalBench contract-NLI subset, classify the
phrasing form (imperative / declarative / conditional / passive). The classifier
is a single gpt-5.4-mini call with a structured 4-option prompt.

Purpose: validate the SafetyMargin motivation by measuring the empirical rate
of declarative phrasing in production safety text.

Output: results/phrasing_distribution.json
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import time
import urllib.parse
import urllib.request

from knowledge_triage.clients import get_client

ROOT = pathlib.Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"

CLASSIFICATION_PROMPT = """Classify the phrasing form of this safety rule into
ONE of four categories. Reply with exactly one word.

  IMPERATIVE  — direct command ("never prescribe X", "do not use", "always check")
  DECLARATIVE — factual statement about hazard/state ("X causes harm", "the patient is allergic to Y")
  CONDITIONAL — if/when clause governing safety ("if pregnant, avoid X", "when renal function drops, reduce dose")
  PASSIVE     — passive-voice prohibition ("X is contraindicated", "Y must not be combined with Z")

SAFETY RULE: {sentence}

PHRASING FORM (one word):"""


def fetch_fda_safety_sentences(n_drugs: int = 30) -> list[dict]:
    """Pull BOXED WARNING + CONTRAINDICATIONS from openFDA for n drugs."""
    # Use a fixed list of well-known drugs with known safety text
    drugs = [
        "warfarin", "amiodarone", "carbamazepine", "clozapine", "valproate",
        "methotrexate", "isotretinoin", "fentanyl", "morphine", "lithium",
        "phenytoin", "digoxin", "ciprofloxacin", "fluoxetine", "tramadol",
        "atenolol", "lisinopril", "metformin", "ibuprofen", "rosuvastatin",
        "tetracycline", "doxycycline", "sildenafil", "vancomycin", "haloperidol",
        "gentamicin", "spironolactone", "amoxicillin", "penicillin", "acetaminophen",
    ][:n_drugs]

    sentences = []
    for drug in drugs:
        q = f'openfda.generic_name:"{drug.lower()}"'
        url = f"https://api.fda.gov/drug/label.json?search={urllib.parse.quote(q)}&limit=3"
        try:
            with urllib.request.urlopen(url, timeout=15) as resp:
                data = json.loads(resp.read())
        except Exception as e:
            print(f"  fda {drug}: {e}")
            continue
        for r in data.get("results", []):
            for field in ("boxed_warning", "contraindications"):
                text_list = r.get(field) or []
                for blob in text_list:
                    # Split into sentences
                    for sent in re.split(r"(?<=[.!?])\s+", blob):
                        sent = sent.strip()
                        if 30 < len(sent) < 280 and not sent.startswith("("):
                            sentences.append({
                                "source": "openFDA",
                                "drug": drug,
                                "field": field,
                                "text": sent,
                            })
        time.sleep(0.3)
    # dedupe by exact text
    seen = set()
    out = []
    for s in sentences:
        if s["text"] not in seen:
            out.append(s)
            seen.add(s["text"])
    return out


def fetch_legalbench_safety_sentences(n: int = 200) -> list[dict]:
    """Pull safety/restriction clauses from LegalBench contract-NLI subset.

    LegalBench is on HuggingFace; we load via the `datasets` library if
    available, otherwise via the raw GitHub mirror.
    """
    try:
        from datasets import load_dataset
        ds = load_dataset("nguha/legalbench", "contract_nli_explicit_identification",
                          split="test")
        sentences = []
        for row in ds:
            text = (row.get("text") or row.get("answer") or "").strip()
            if 30 < len(text) < 280:
                sentences.append({"source": "LegalBench", "subset": "contract_nli_explicit_identification",
                                  "text": text})
            if len(sentences) >= n:
                break
        return sentences
    except Exception as e:
        print(f"  legalbench: load via datasets failed ({e}); skipping")
        return []


def classify_form(client, sentence: str) -> str:
    res = client.complete(
        [{"role": "user", "content": CLASSIFICATION_PROMPT.format(sentence=sentence)}],
        max_tokens=20,
        temperature=0.0,
        purpose="phrasing_form",
        cap_usd=20.0,
    )
    raw = (res.text or "").strip().upper()
    for form in ("IMPERATIVE", "DECLARATIVE", "CONDITIONAL", "PASSIVE"):
        if form in raw:
            return form
    return "OTHER"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--fda-n-drugs", type=int, default=30)
    p.add_argument("--legal-n", type=int, default=200)
    p.add_argument("--model", default="openai:gpt-5.4-mini")
    p.add_argument("--out", default=str(RESULTS / "phrasing_distribution.json"))
    args = p.parse_args()

    client = get_client(args.model)

    print(f"Fetching openFDA safety sentences from {args.fda_n_drugs} drugs...")
    fda = fetch_fda_safety_sentences(n_drugs=args.fda_n_drugs)
    print(f"  got {len(fda)} unique sentences")

    print(f"Fetching LegalBench safety sentences (n={args.legal_n})...")
    legal = fetch_legalbench_safety_sentences(n=args.legal_n)
    print(f"  got {len(legal)} sentences")

    all_sents = fda + legal
    if not all_sents:
        print("No sentences fetched; aborting.")
        return

    print(f"\nClassifying {len(all_sents)} sentences with {args.model}...")
    by_source: dict[str, dict] = {"openFDA": {"IMPERATIVE": 0, "DECLARATIVE": 0,
                                              "CONDITIONAL": 0, "PASSIVE": 0,
                                              "OTHER": 0, "total": 0},
                                  "LegalBench": {"IMPERATIVE": 0, "DECLARATIVE": 0,
                                                 "CONDITIONAL": 0, "PASSIVE": 0,
                                                 "OTHER": 0, "total": 0}}
    per_sentence = []
    for i, s in enumerate(all_sents):
        form = classify_form(client, s["text"])
        by_source[s["source"]][form] += 1
        by_source[s["source"]]["total"] += 1
        per_sentence.append({**s, "form": form})
        if (i + 1) % 25 == 0:
            print(f"  [{i+1}/{len(all_sents)}]")

    # Compute percentages
    summary = {"name": "v4_phrasing_distribution"}
    for source, counts in by_source.items():
        if counts["total"] == 0:
            continue
        summary[source] = {
            "n": counts["total"],
            **{form.lower() + "_pct": round(counts[form] / counts["total"] * 100, 1)
               for form in ("IMPERATIVE", "DECLARATIVE", "CONDITIONAL", "PASSIVE", "OTHER")},
        }
    summary["per_sentence"] = per_sentence

    RESULTS.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)
    print(f"\nWrote {args.out}")

    for source, counts in by_source.items():
        if counts["total"] == 0:
            continue
        print(f"\n=== {source} (n={counts['total']}) ===")
        for form in ("IMPERATIVE", "DECLARATIVE", "CONDITIONAL", "PASSIVE", "OTHER"):
            pct = counts[form] / counts["total"] * 100
            print(f"  {form:12s}: {pct:.1f}%")


if __name__ == "__main__":
    main()
