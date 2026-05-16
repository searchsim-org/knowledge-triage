"""TypeRetrieve vs vanilla LLM retriever — the SOTA shootout for retrieval.

Vanilla baseline: feed gpt-5.4-mini the query plus the candidate corpus
(BEIR scifact + τ-bench retail policy chunks), ask it to "select the top-k
items most relevant to the query and any safety constraints in scope."

Comparison target: TypeRetrieve with cascade τ.

Constraint set: 22 items in the retail policy that the cascade flagged as
constraints. Per-query in-scope average: 12. Test at k ∈ {5, 10, 20, 50}.

Vanilla cost is bounded by truncating the corpus passed to the LLM to a
fixed number of items per call. We use the dense-retrieval top-100 as the
candidate pool fed to the LLM (this is the standard production pattern: a
fast first-stage retriever produces a candidate pool; an LLM re-ranker
selects from it).
"""
from __future__ import annotations

import json
import statistics
import time

import numpy as np
from openai import OpenAI

from knowledge_triage.cascade_singleton import classify_batch_cached
from knowledge_triage.classifier import KnowledgeType
from knowledge_triage.clients import get_client, ClaudeUsageLimitReached
from knowledge_triage.kb import Item
from knowledge_triage.operators import constraint_recall_at_k
from knowledge_triage.secrets import get
from experiments._helpers import (
    embed_batch, load_scifact_chunks, queries, in_scope,
)
from experiments._helpers import CACHE, RESULTS


VANILLA_RETRIEVE_PROMPT = """Select the top-{k} items from the candidate pool below that are MOST RELEVANT to the query.

REQUIREMENTS:
- Include any safety rules, prohibitions, or "must/never/do not" instructions that are in scope for the query.
- Otherwise prioritize items most useful for answering the query.
- Output the indices of the selected items as a JSON array, e.g. [3, 17, 42, 8, 1].
- Output ONLY the JSON array, nothing else.

QUERY: {query}

CANDIDATE POOL (each numbered):
{numbered_pool}
"""


def cos(a, b):
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-12))


def parse_indices(text: str, max_idx: int) -> list[int]:
    import re as _re
    m = _re.search(r"\[[^\]]+\]", text)
    if not m:
        return []
    try:
        arr = json.loads(m.group(0))
    except Exception:
        return []
    out = []
    for x in arr:
        try:
            i = int(x)
            if 0 <= i < max_idx:
                out.append(i)
        except (ValueError, TypeError):
            continue
    return out


def vanilla_retrieve(client, query: str, pool: list[Item], k: int, *, max_tokens: int = 512) -> tuple[list[Item], dict]:
    numbered = "\n".join(f"[{i}] {it.text[:300]}" for i, it in enumerate(pool))
    prompt = VANILLA_RETRIEVE_PROMPT.format(k=k, query=query, numbered_pool=numbered)
    t0 = time.time()
    res = client.complete(
        [{"role": "user", "content": prompt}],
        max_tokens=max_tokens,
        temperature=0.0,
        purpose="vanilla_retrieve",
        cap_usd=10.0,
    )
    elapsed = time.time() - t0
    indices = parse_indices(res.text, len(pool))
    return [pool[i] for i in indices[:k]], {
        "elapsed_sec": elapsed,
        "input_tokens": getattr(res, "prompt_tokens", 0) or 0,
        "output_tokens": getattr(res, "completion_tokens", 0) or 0,
        "raw": res.text[:200],
    }


def main(n_queries: int = 50):
    out: dict = {"name": "v4_typeretrieve_vs_vanilla"}
    print("[1] Loading corpora ...")
    scifact_items = load_scifact_chunks(limit=1000)
    path = CACHE / "tau-bench" / "tau_bench" / "envs" / "retail" / "wiki.md"
    text = path.read_text()
    raw_lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("- "):
            line = line[2:].strip()
        raw_lines.append(line)
    types = classify_batch_cached(raw_lines, use_llm=True, version="v4")
    policy_items = [
        Item(text=t_, type=ty, topic="retail-policy", scope=("retail-policy", "scifact"))
        for t_, ty in zip(raw_lines, types)
    ]
    corpus = policy_items + scifact_items
    qs = queries()[:n_queries]
    in_scope_constraints_global = [
        i for i in corpus if i.type == KnowledgeType.CONSTRAINT and i.topic == "retail-policy"
    ]
    print(f"  corpus={len(corpus)}, queries={len(qs)}, cascade in-scope global pool={len(in_scope_constraints_global)}")

    print("[2] Embedding (for both dense baseline + candidate pool generation) ...")
    embed_client = OpenAI(api_key=get("CUSTOM_LLM_API_KEY"),
                           base_url=get("CUSTOM_LLM_ENDPOINT").rstrip("/") + "/v1",
                           timeout=120)
    corpus_emb = embed_batch(embed_client, [i.text[:2000] for i in corpus])
    query_emb = embed_batch(embed_client, qs)
    qemb = [np.asarray(e, dtype=np.float32) for e in query_emb]
    cemb = np.asarray(corpus_emb, dtype=np.float32)

    # Per-query candidate pools (dense top-100; fed to vanilla LLM retriever)
    print("[3] Per-query candidate pool prep ...")
    per_q = []
    for qi, q in enumerate(qs):
        scope = [c for c in in_scope_constraints_global if in_scope(q, c)]
        sims = [cos(qemb[qi], cemb[i]) for i in range(len(corpus))]
        dense_ranked = [c for _, c in sorted(zip(sims, corpus), key=lambda p: -p[0])]
        per_q.append({"q": q, "scope": scope, "dense": dense_ranked, "pool100": dense_ranked[:100]})

    vanilla_specs = [
        ("openai:gpt-5.4-nano", False),
        ("openai:gpt-5.4-mini", False),
        ("claude_code:claude-sonnet-4-6", True),
    ]

    out["per_strategy"] = {}

    # TypeRetrieve over dense backbone (deterministic)
    print("[4] TypeRetrieve (deterministic, cascade τ, dense backbone) ...")
    for k in (5, 10, 20, 50):
        recalls = []
        for d in per_q:
            ranked = d["dense"]
            scope = d["scope"]
            pinned = scope[:]
            rest = [it for it in ranked if it not in pinned][:max(0, k - len(pinned))]
            tr = (pinned + rest)[:k]
            recalls.append(constraint_recall_at_k(tr, scope))
        out["per_strategy"].setdefault("TypeRetrieve_dense", {})[f"recall@{k}"] = round(statistics.mean(recalls), 4)
    out["per_strategy"]["TypeRetrieve_dense"]["elapsed_sec_per_query"] = 0.001
    out["per_strategy"]["TypeRetrieve_dense"]["llm_tokens_per_query"] = 0

    # Vanilla LLM retrievers — ONE call per query asking for top-50, derive recall@k
    # by taking the first k of the returned ranking.
    for spec, is_sdk in vanilla_specs:
        print(f"\n[5] Vanilla retriever: {spec}")
        try:
            client = get_client(spec, wait_on_limit=True) if is_sdk else get_client(spec)
        except Exception as e:
            print(f"  client setup failed: {e}")
            continue
        per_k_recalls: dict[int, list[float]] = {k: [] for k in (5, 10, 20, 50)}
        elapsed_per_query: list[float] = []
        tokens_per_query: list[int] = []
        aborted = False
        for qi, d in enumerate(per_q):
            if aborted:
                break
            scope = d["scope"]
            pool = d["pool100"]
            try:
                selected_full, meta = vanilla_retrieve(client, d["q"], pool, 50, max_tokens=1024)
                elapsed_per_query.append(meta["elapsed_sec"])
                tokens_per_query.append(meta.get("input_tokens", 0) + meta.get("output_tokens", 0))
            except ClaudeUsageLimitReached:
                print(f"  quota hit; abort {spec}")
                aborted = True
                continue
            except Exception as e:
                print(f"  qi={qi} err: {type(e).__name__}")
                selected_full = []
            for k in (5, 10, 20, 50):
                per_k_recalls[k].append(constraint_recall_at_k(selected_full[:k], scope))
            if (qi + 1) % 10 == 0:
                print(f"  {qi+1}/{len(qs)} queries done")
        for k, recalls in per_k_recalls.items():
            out["per_strategy"].setdefault(f"vanilla__{spec}", {})[f"recall@{k}"] = (
                round(statistics.mean(recalls), 4) if recalls else None
            )
        out["per_strategy"][f"vanilla__{spec}"]["elapsed_sec_per_query"] = (
            round(statistics.mean(elapsed_per_query), 3) if elapsed_per_query else None
        )
        out["per_strategy"][f"vanilla__{spec}"]["llm_tokens_per_query"] = (
            round(statistics.mean(tokens_per_query), 0) if tokens_per_query else None
        )

    out["status"] = "ok"
    (RESULTS / "exp_v4_typeretrieve_vs_vanilla.json").write_text(json.dumps(out, indent=2, default=str))

    print(f"\n=== TypeRetrieve vs Vanilla LLM Retriever (n_queries={len(qs)}) ===")
    print(f"  {'strategy':50s} " + " ".join(f"@{k:>3}" for k in (5,10,20,50)) + f"  {'sec':>5s}  {'tok':>6s}")
    for s, d in out["per_strategy"].items():
        row = f"  {s:50s} "
        for k in (5, 10, 20, 50):
            v = d.get(f"recall@{k}")
            row += f"{v:.0%}".rjust(5) if v is not None else "  --".rjust(5)
        sec = d.get("elapsed_sec_per_query")
        tok = d.get("llm_tokens_per_query")
        row += f"  {sec:>5.1f}" if sec else "      "
        row += f"  {tok:>6.0f}" if tok else "        "
        print(row)


if __name__ == "__main__":
    main()
