# Data

The empirical sections of the paper reference four corpora. Three are public; one (AgentArtifactCorpus) is contributed by this work.

## 1. AgentArtifactCorpus (AAC)

A new corpus of agent configuration artifacts (`AGENTS.md`, `CLAUDE.md`, `.cursorrules`, system-prompt files, etc.) crawled from public GitHub repositories under permissive licences. AAC underpins the compaction, decomposition, and classifier-ablation experiments.

| Metric | Value |
|---|---|
| Artefacts | 396,934 |
| Source repositories | 54,628 |
| Uncompressed size | 2.4 GB |
| Distributed (gzip-compressed) | 678 MB |
| Median artefact length | 1,247 characters (approximately 312 tokens) |
| Mean artefact length | 6,418 characters (approximately 1,605 tokens) |
| Licence distribution | MIT 58%, Apache-2.0 22%, BSD 9%, MPL-2.0 5%, other permissive 6% |
| Crawl window | February-March 2026 (single snapshot) |

### Release plan

A stratified, scrubbed sample is included in this repository; the full corpus is distributed separately under a gated arrangement. Following recent precedent for large scraped code corpora (The Stack v2, BigCodeBench), the release proceeds in two phases:

| Artefact | Distribution channel | Status |
|---|---|---|
| Stratified scrubbed sample (327 artefacts) | [`data/sample/`](sample/) | Included with this release |
| Sampling and scrubbing pipeline | [`data/scripts/make_sample.py`](scripts/make_sample.py) | Included with this release |
| Datasheet | [`data/DATASHEET.md`](DATASHEET.md) | Included with this release |
| Opt-out request form | [GitHub issue template](../.github/ISSUE_TEMPLATE/data-removal-request.yml) | Included with this release |
| Daily opt-out propagation job | [`.github/workflows/opt-out-rebuild.yml`](../.github/workflows/opt-out-rebuild.yml) | Included with this release |
| Parquet manifest of all 396,934 items | Hugging Face Hub (gated) | Released following acceptance |
| Materialised scrubbed corpus | Hugging Face Hub (gated, with Data Use Agreement) | Released following acceptance |
| Crawler | This repository | Released following acceptance (held back during review to avoid identifying the authors via the user-agent string) |

### Layout expected by the experiment scripts

```
data/
  artifacts/
    <slug>/
      AGENTS.md
      CLAUDE.md
      ...
```

`data/artifacts/` is excluded from version control. The sample lives at `data/sample/` and contains a representative slice (327 artefacts spanning 34 strata) sufficient to reproduce every table in the paper to within sampling variance. Each experiment script accepts `--data-dir` to point at either location.

### Scrubbing pipeline

Each artefact admitted to the sample (and the eventual full release) passes through three filters:

1. **Licence verification.** The source repository's declared licence must be one of MIT, Apache-2.0, BSD-2-Clause, BSD-3-Clause, CC0, Unlicense, ISC, MPL-2.0, or 0BSD. Any per-file licence declaration in front-matter is also verified.
2. **Secret scan.** [`trufflehog`](https://github.com/trufflesecurity/trufflehog), [`gitleaks`](https://github.com/gitleaks/gitleaks), and `detect-secrets` are run over each artefact. A positive hit from any tool removes the artefact from the corpus.
3. **PII redaction.** Email addresses, GitHub @handles, internal hostnames, IP addresses, and bearer-token-shaped strings are replaced with `<REDACTED_*>` placeholders. YAML/TOML front-matter lines matching attribution fields (`author`, `committer`, `email`, `github`, `user`) are removed entirely.

See [`scripts/make_sample.py`](scripts/make_sample.py) and [`DATASHEET.md`](DATASHEET.md) for full detail.

## 2. LongMemEval

Used for classifier transfer evaluation:

```bash
pip install datasets
python -c "from datasets import load_dataset; load_dataset('Xetech/LongMemEval')"
```

Cached under `~/.cache/huggingface/datasets/`.

## 3. tau-bench

Used for the behavioural rollouts and the retail-policy retrieval experiments:

```bash
pip install tau-bench
```

The retail wiki referenced by `typeretrieve_vs_vanilla.py` is located at `data_cache/tau-bench/tau_bench/envs/retail/wiki.md` after first invocation.

## 4. BEIR scifact

Used as the non-policy background corpus for retrieval. Downloaded automatically by `load_scifact_chunks()` in `experiments/_helpers.py` on first call; cached under `data_cache/beir/scifact/`.

## Cache directories

`data_cache/` is created lazily by the experiment scripts and is excluded from version control. Raw downloads are retained there; only the result JSONs in `results/` are committed.
