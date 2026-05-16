# Datasheet for AgentArtifactCorpus


## Motivation

**For what purpose was the dataset created?** To study how AI agents structure their long-term knowledge in production, and to evaluate whether type-dependent operators preserve safety-critical content under context compaction better than uniform alternatives. The dataset underpins the empirical sections of *The Compaction Cliff in Long-Running AI Agent Memory* (CIKM 2026).

**Who created the dataset?** The authors of the accompanying paper. Affiliations are withheld during double-blind review and will be added in the camera-ready version.

**Who funded the creation of the dataset?** Disclosed in the camera-ready version.

---

## Composition

**What do the instances represent?** Each instance is a single agent-configuration artefact authored by a developer to instruct an AI coding assistant or agent. Common families: `AGENTS.md`, `CLAUDE.md`, `.cursorrules`, GitHub Copilot custom instructions, system-prompt files, project memory files.

**How many instances are there?** 396,934 artefacts, drawn from 54,628 distinct public GitHub repositories.

**Does the dataset contain all possible instances, or is it a sample?** A sample of the public GitHub population. We crawled repositories where at least one artefact file was present at the time of the crawl. The sample is biased toward repositories that have adopted agent-assisted development practices; the full underlying population (all public GitHub repos at the crawl date) is much larger.

**What data does each instance consist of?** Plain text Markdown, plus a metadata record containing the repository slug, file path, license declared at the repository level, declared license in front-matter (if any), file size, content hash, and crawl timestamp.

**Is there a label or target associated with each instance?** Yes. Each line within an artefact is assigned one of five operational knowledge types (`constraint`, `procedural`, `belief`, `preference`, `episodic`) by the classifier described in Section 3.3 of the paper. The label is treated as a soft annotation rather than ground truth; the 200-item annotation set in `results/exp_classifier_ablation_labels_n200_seed23.json` is the gold standard against which classifiers are evaluated.

**Is any information missing from individual instances?** Yes, by design. Personal data has been redacted (see *Preprocessing*).

**Are relationships between individual instances made explicit?** Files are grouped by source repository slug in the manifest. We do not provide commit-history relationships.

**Are there recommended data splits?** The classifier-ablation experiments use a fixed 200-item stratified subset (`exp_classifier_ablation_labels_n200_seed23.json`). The compaction-curves and multi-round-stability experiments use a 20-config stratified subset under seed 11. The decomposition experiment uses 200 configs. The behavioural experiment uses the τ-bench retail wiki rather than AAC.

**Are there any errors, sources of noise, or redundancies?** Yes. The selective classifier achieves 0.93 constraint recall on the 200-item annotated set, meaning approximately 7% of constraints are mistyped. Some repositories contain forks; we deduplicate by content hash but near-duplicates (forks with minor diffs) remain.

**Is the dataset self-contained, or does it link to or otherwise rely on external resources?** The materialized version is self-contained. The manifest version contains URLs that resolve to live GitHub content and depends on those repositories remaining public.

**Does the dataset contain data that might be considered confidential?** No, only material that was publicly accessible at crawl time from public repositories under permissive licences.

**Does the dataset contain data that, if viewed directly, might be offensive, insulting, threatening, or might otherwise cause anxiety?** Not by design. Agent configuration files are predominantly technical. We did not perform content-toxicity screening; users intending to use AAC for training large generative models should run such a screen.

**Does the dataset relate to people?** Indirectly. Configuration files do not describe people, but the authorship of the files is attributable to GitHub users.

**Does the dataset identify any subpopulations?** No.

**Is it possible to identify individuals, either directly or indirectly?** Direct identification through committer name, email, or @handle has been redacted from the released artefacts. Indirect identification through writing style or project specifics may remain possible for sufficiently distinctive authors. See the *Opt-out* section below.

**Does the dataset contain data that might be considered sensitive?** Possibly. Even after scrubbing, configuration files can reveal proprietary internal tooling choices, project structure, and idiosyncratic preferences. This is the strongest case for the opt-out mechanism.

---

## Collection process

**How was the data associated with each instance acquired?** By crawling the GitHub REST API for files matching a set of agent-configuration name patterns (`AGENTS.md`, `CLAUDE.md`, `.cursorrules`, etc.) in public repositories.

**What mechanisms or procedures were used to collect the data?** A custom Python crawler with rate-limit handling, licence filter at the repository level, and content-hash deduplication. The crawler is released alongside the materialised corpus following acceptance; it is withheld during review because its user-agent string is identifying.

**Over what timeframe was the data collected?** A single snapshot, taken in February-March 2026.

**Was any preprocessing/cleaning/labeling of the data done?** Yes; see *Preprocessing* below.

**Were the individuals in question notified about the data collection?** No. The data was gathered from public repositories. The opt-out mechanism is the post-hoc remedy.

**Did the individuals in question consent to the collection and use of their data?** Implicitly through the permissive licence (MIT, Apache-2.0, BSD, CC0, Unlicense, ISC, MPL-2.0, 0BSD) under which they released the source repository. We respect explicit opt-out at any time after release.

**Has an analysis of the potential impact of the dataset and its use on data subjects been conducted?** Yes, internally. The principal risk is that an author writes a sufficiently distinctive configuration to be re-identifiable through stylometry even after scrubbing. Mitigation: redaction of attribution lines, removal of usernames and emails, and the opt-out mechanism.

---

## Preprocessing / cleaning / labelling

**Was any preprocessing/cleaning/labeling of the data done?** Yes:

1. **License filter.** Only files from repositories with a permissive licence (MIT, Apache-2.0, BSD-2-Clause, BSD-3-Clause, CC0, Unlicense, ISC, MPL-2.0, 0BSD) are admitted. The repository licence is checked at crawl time; any per-file licence declaration in front-matter is also checked.

2. **Secret scan.** `detect-secrets`, `gitleaks`, and `trufflehog` are run over each file. Any file producing a positive hit from any tool is dropped from the corpus.

3. **PII redaction.** A regex pass replaces email addresses, GitHub @handles, internal hostnames, IP addresses, and bearer-token-shaped strings with `<REDACTED_*>` placeholders. YAML/TOML front-matter lines matching `author:`, `committer:`, `email:`, `github:`, `user:` are dropped entirely.

4. **Type labelling.** Each line is assigned an operational knowledge type by the selective classifier described in Section 3.3 of the paper.

**Was the raw data saved?** Yes, for reproducibility audit purposes, in a private staging area not released to the public.

**Is the software used to preprocess/clean/label the instances available?** Yes: [`data/scripts/make_sample.py`](scripts/make_sample.py) for the scrubber, and `knowledge_triage/cascade_singleton.py` for the type labeller.

---

## Uses

**Has the dataset been used for any tasks already?** Yes, for the four experimental claims in the accompanying paper: compaction safety, decomposition safety, retrieval safety, classifier ablation.

**Is there a repository that links to any or all papers or systems that use the dataset?** This repository, [searchsim-org/knowledge-triage](https://github.com/searchsim-org/knowledge-triage).

**What other tasks could the dataset be used for?** Studying the structure of authored agent prompts, evaluating prompt-compression methods on a realistic distribution, training prompt-classification models, auditing instruction-following datasets for the safety-rule pollution problem described in the paper.

**Is there anything about the composition of the dataset or the way it was collected and preprocessed that might impact future uses?** Yes. The corpus over-represents languages and frameworks popular among early adopters of agent-assisted development (Python, TypeScript, Go, Rust). It under-represents non-English natural-language content. It is not balanced across project sizes; large and very small repositories are both under-represented.

**Are there tasks for which the dataset should not be used?** AAC should not be used as ground truth for safety policies; the classifier assigns types but does not certify correctness. It should not be used to train models that are deployed without an opt-out mechanism honouring the upstream registry.

---

## Distribution

**Will the dataset be distributed to third parties outside of the entity on behalf of which the dataset was created?** Yes, following acceptance, under a gated arrangement on the Hugging Face Hub with a research-use Data Use Agreement.

**How will the dataset be distributed?** Three tiers:

- **In-repository sample.** 327 scrubbed artefacts in `data/sample/` for review and reproducibility checks. Included with this release.
- **Manifest.** A Parquet file listing all 396,934 items with their content hash and metadata, plus the crawler and scrubber scripts, allowing reconstruction from live GitHub. Released following acceptance.
- **Materialised scrubbed corpus.** The full 396,934-artefact post-scrub corpus on the Hugging Face Hub, gated behind a one-page Data Use Agreement. Released following acceptance.

A Zenodo mirror with a DOI will be created for long-term archival and citation following acceptance.

**When will the dataset be distributed?**

- Sample: with this release.
- Manifest, materialised corpus, Zenodo DOI: within four weeks of acceptance notification.

**Will the dataset be distributed under a copyright or other intellectual property (IP) licence?** The dataset is distributed under CC-BY-4.0 with attribution to the source authors required for any republication. Individual files retain their upstream licences.

**Have any third parties imposed IP-based or other restrictions on the data associated with the instances?** No third-party restrictions beyond the per-repository upstream licences.

**Do any export controls or other regulatory restrictions apply to the dataset or to individual instances?** No.

---

## Maintenance

**Who will be supporting/hosting/maintaining the dataset?** The paper authors. Maintainer contact will be disclosed in the camera-ready version; during review please use the GitHub issue tracker.

**How can the owner/curator/manager of the dataset be contacted?** Via the GitHub issue tracker.

**Is there an erratum?** None at release.

**Will the dataset be updated?** Yes, on a rolling basis as opt-out requests arrive. A daily job rebuilds the manifest from the opt-out registry; see [`.github/workflows/opt-out-rebuild.yml`](../.github/workflows/opt-out-rebuild.yml).

**If the dataset relates to people, are there applicable limits on the retention of the data associated with the instances?** Opt-out requests are honoured within seven days. Requests do not require justification.

**Will older versions of the dataset continue to be supported/hosted/maintained?** The Zenodo DOI for each version is permanent. Hugging Face Hub revisions are tagged with the release date. Materialized files removed by opt-out cease to be served from any version on or after the opt-out date.

**If others want to extend/augment/build on/contribute to the dataset, is there a mechanism for them to do so?** Yes; pull requests against the manifest and scrubber are welcomed. Contributors are asked to follow the opt-out workflow when extending the crawl.

---

## Opt-out

To request that your repository's content be removed from the sample and from the eventual full release, please open a [data removal request](../.github/ISSUE_TEMPLATE/data-removal-request.yml). The request requires a link to the repository and confirmation that you are the rightful owner or authorised representative. Removals are propagated to:

- The in-repository sample (`data/sample/`) on the next sample rebuild.
- The manifest (post-acceptance Hugging Face dataset).
- The materialized corpus (post-acceptance Hugging Face dataset).
- The Zenodo mirror revision that follows the removal.

Removals are permanent across all subsequent revisions.
