<div align="center">

# Knowledge Triage

**Typed operators for safe AI agent context management.**

Reference implementation for *The Compaction Cliff in Long-Running AI Agent Memory* (CIKM 2026).

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org/)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache_2.0-green)](LICENSE)

</div>

---

## At a glance

Production AI agents that run for hours manage their context through three operations: **compaction**, **decomposition**, and **retrieval**. The state of practice delegates all three to the same uniform policy, even though a safety rule cannot be paraphrased the way an episodic log can be collapsed. We close the gap with three type-aware operators that share a single classifier and verifier.

| Operation | State of practice | This work | Improvement |
|---|---:|---:|---:|
| **Compaction** at 10% ratio | 0.24 constraint recall | **0.80** | **3.3x** |
| **Compaction** over 5 sequential rounds | 0.10 | **0.96** | **9.6x** |
| **Decomposition** locality violations | 93% of configs affected | **0%** | structural |
| **Retrieval** recall@50 in scope | 0.73 | **1.00** | **+27 points** |
| **Declarative-rule classification** | 0.62 recall | **0.90** (SafetyMargin) | **+28 points** |
| **Per-call latency** | 5-420 s, 36k-57k LLM tokens | **<1 ms, 0 tokens** | deterministic |

Numbers are mean across 20 stratified configurations from AgentArtifactCorpus. State of practice = Claude Code's `/compact` (Sonnet 4.6) for compaction, dense top-50 cosine for retrieval, uniform token partitioning for decomposition, one-shot gpt-5.4-mini for grammatical-form classification.

## Contributions

This repository is the artefact for the paper's five contributions:

1. **A typed knowledge model** for agent context with five operational types (constraint, procedural, belief, preference, episodic), topic structure, authority weighting, and multi-fidelity retention lanes ([`knowledge_triage/kb.py`](knowledge_triage/kb.py), [`knowledge_triage/classifier.py`](knowledge_triage/classifier.py)).
2. **Three type-aware operators** with type-dependent safety bounds derived from rate-distortion theory and AGM belief revision, with proofs that no uniform strategy satisfies them ([`knowledge_triage/operators.py`](knowledge_triage/operators.py)).
3. **The Knowledge Triage framework**, including a selective classifier, a post-compaction guard verifier, and a SafetyMargin classifier that types items by counterfactual safety rather than grammatical form ([`knowledge_triage/classifier_cascade.py`](knowledge_triage/classifier_cascade.py), [`knowledge_triage/safety_margin.py`](knowledge_triage/safety_margin.py)).
4. **AgentArtifactCorpus (AAC)**, a new corpus of 396,934 agent configuration artefacts from 54,628 public GitHub repositories under permissive licences, released with a datasheet ([`data/DATASHEET.md`](data/DATASHEET.md)) and opt-out infrastructure ([`data/opt_out_registry.txt`](data/opt_out_registry.txt), [`.github/ISSUE_TEMPLATE/data-removal-request.yml`](.github/ISSUE_TEMPLATE/data-removal-request.yml), [`.github/workflows/opt-out-rebuild.yml`](.github/workflows/opt-out-rebuild.yml)). A stratified, scrubbed sample is included at [`data/sample/`](data/sample/) (see [Data](#data)).
5. **End-to-end validation** on four corpora including τ-bench behavioural rollouts, with frozen result JSONs ([`results/`](results/)) for every table in the paper.

## The Compaction Cliff

Sequential compaction at 50% per round, measured against the original safety-rule set:

```
round                  1     2     3     4     5
TypeCompact          1.00  0.96  0.96  0.96  0.96    flat
gpt-5.4-mini         0.48  0.28  0.18  0.12  0.10    cliff
Sonnet 4.6 (/compact) 0.53  0.21  0.16  0.13  0.10   cliff
```

Vanilla LLM compactors lose roughly half their remaining safety rules every round; TypeCompact stays flat by construction.

## Quick start

```bash
git clone https://github.com/searchsim-org/knowledge-triage.git
cd knowledge-triage
pip install -e .[all]
cp .env.example .env  # add your OPENAI_API_KEY
```

Then reproduce a headline result in one command:

```bash
# The Compaction Cliff (Table 6)
python -m experiments.multiturn_stability --n 20 --rounds 5 --ratio 0.50

# TypeCompact vs vanilla LLM compactors at 3 ratios (Table 7)
python -m experiments.compression_curves --n 20 --ratios 0.50,0.25,0.10

# SafetyMargin classifier (Table 13)
python -m experiments.safety_margin

# TypeRetrieve shootout (Table 9)
python -m experiments.typeretrieve_vs_vanilla
```

Each script writes a JSON to `results/`. The committed JSONs there are exactly the numbers reported in the paper.

## Library usage

```python
from knowledge_triage import (
    KnowledgeBase, Item, KnowledgeType,
    type_compact, type_decompose, type_retrieve,
    classify_batch_cached,
)

# 1. Build a typed knowledge base
items = [Item(text=line, type=KnowledgeType.BELIEF, topic="root")
         for line in open("CLAUDE.md").read().splitlines() if line.strip()]
types = classify_batch_cached([i.text for i in items], use_llm=True)
for it, t in zip(items, types):
    it.type = t
kb = KnowledgeBase(items=items)

# 2. Compact to a token budget. Constraints survive by construction.
compact_kb, status = type_compact(kb, budget=2000)
assert status == "ok", f"Unsafe: {status}"

# 3. Decompose into sub-bases that each fit a per-partition budget.
sub_kbs = type_decompose(kb, budget_per_partition=1000)

# 4. Retrieve top-k items in scope for a query.
top_k = type_retrieve(kb, query="how do I deploy?", k=10)
```

## Reproducing the paper

| Paper table / section | One-line reproduction |
|---|---|
| Table 6 (Compaction Cliff multi-round stability) | `python -m experiments.multiturn_stability` |
| Table 7 (compression curves, all four compactors x three ratios) | `python -m experiments.compression_curves` |
| Table 7 (LLMLingua-2 row only) | `python -m experiments.llmlingua_curves` |
| Table 8 (vanilla LLM shootout at fixed 50%) | `python -m experiments.vanilla_vs_typecompact` |
| Table 9 (TypeRetrieve vs vanilla LLM retrievers) | `python -m experiments.typeretrieve_vs_vanilla` |
| Table 12 (single-LLM classifier ablation) | `python -m experiments.llm_classifiers` |
| Table 13 (adversarial phrasing stress test) | `python -m experiments.adversarial_classifier` |
| Table 13 (SafetyMargin classifier row) | `python -m experiments.safety_margin` |

Wall time per experiment ranges from 30 seconds (LLMLingua-2, CPU-only) to 25 minutes (the four-model compression-curves shootout with Sonnet through the Claude Code SDK).

## Repository layout

```
knowledge_triage/                  importable library
  classifier.py                    KnowledgeType + regex baseline
  classifier_cascade.py            selective classifier: regex -> encoder -> LLM -> abstain
  cascade_singleton.py             disk-cached batch classifier (50k+ entries)
  safety_margin.py                 SafetyMargin classifier (counterfactual typing)
  preservation.py                  per-type d_C / d_P / ... scoring (paper metrics)
  operators.py                     TypeCompact, TypeDecompose, TypeRetrieve
  kb.py                            KnowledgeBase, Item dataclasses
  clients.py                       OpenAI / Anthropic / Claude-Code-SDK client factory
  secrets.py, spend.py             .env-based key loading + cumulative spend ledger
  learned_classifier.py            optional: LLMLingua-2-style distilled classifier

experiments/                       paper experiments
  _helpers.py                      paths, corpus loaders, BEIR loader
  compression_curves.py            Table 7
  vanilla_vs_typecompact.py        Table 8
  multiturn_stability.py           Table 6 (the Compaction Cliff)
  adversarial_classifier.py        Table 13
  safety_margin.py                 Table 13 (SafetyMargin row)
  llmlingua_curves.py              Table 7 (LLMLingua-2 row)
  llm_classifiers.py               Table 12
  typeretrieve_vs_vanilla.py       Table 9

data/                              download instructions for the four corpora
results/                           frozen JSON outputs (the numbers in the paper)
```

## Paper to code

| Section | Code |
|---|---|
| §3.1 typed model + Definition 1 | [knowledge_triage/kb.py](knowledge_triage/kb.py), [knowledge_triage/classifier.py](knowledge_triage/classifier.py) |
| §3.2 three operators + Theorems 2-4 | [knowledge_triage/operators.py](knowledge_triage/operators.py) |
| §3.3 selective classifier tau | [knowledge_triage/classifier_cascade.py](knowledge_triage/classifier_cascade.py) |
| §3.4 SafetyMargin | [knowledge_triage/safety_margin.py](knowledge_triage/safety_margin.py) |
| §4 preservation scoring (d_C, d_P, ...) | [knowledge_triage/preservation.py](knowledge_triage/preservation.py) |

## Configuration

Create a `.env` in the repo root:

```bash
OPENAI_API_KEY=sk-...
ANTHROPIC_API_KEY=sk-ant-...   # optional, only for Sonnet/Opus comparisons
```

The selective classifier caches LLM-adjudicated labels on disk (~50k entries shipped) so re-runs are free after the first pass.

## Data

The empirical sections reference four corpora; see [data/README.md](data/README.md) for download instructions and the [datasheet](data/DATASHEET.md) for the contributed corpus. AgentArtifactCorpus (AAC) is contributed by this work: 396,934 artefacts from 54,628 public repositories under permissive licences, 2.4 GB uncompressed and 678 MB as a gzip-compressed tarball. A stratified, scrubbed 327-artefact sample is included at [`data/sample/`](data/sample/); the full corpus is distributed separately following acceptance via a gated arrangement on the Hugging Face Hub with a Data Use Agreement, mirrored to Zenodo for DOI-based citation.

## Citation

```bibtex
@inproceedings{compaction_cliff_2026,
  title     = {The Compaction Cliff in Long-Running AI Agent Memory},
  booktitle = {Proceedings of the 35th ACM International Conference on
               Information and Knowledge Management (CIKM)},
  year      = {2026},
  publisher = {ACM},
}
```

## License

Apache 2.0. See [LICENSE](LICENSE).

## Acknowledgments

We thank the maintainers of [BEIR](https://github.com/beir-cellar/beir), [tau-bench](https://github.com/sierra-research/tau-bench), [LongMemEval](https://github.com/xiaowu0162/LongMemEval), and [LLMLingua](https://github.com/microsoft/LLMLingua) for the corpora and baselines used in this work.
