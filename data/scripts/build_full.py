"""Build the full AgentArtifactCorpus release for the Hugging Face Hub.

Manifest-driven. The crawler already produced ``artifacts.jsonl`` (one JSON
record per artefact) with full provenance: ``artifact_id`` (content sha256),
``repo_full_name``, ``path``, ``platform``, ``function``, ``authorship``,
``specificity``, ``size_bytes``, ``crawl_timestamp``, ``content_stats``. That
file IS the manifest; this script does not reconstruct provenance, it consumes it.

Two outputs (default ``data/hf_release/``):
  manifest/part-NNNNN.parquet  every in-scope artefact (metadata only) -- the
                               reconstruction index; rows exist even if the file
                               body was never materialised on disk.
  corpus/part-NNNNN.parquet    the subset whose body is on disk AND survives the
                               scrubber, WITH redacted ``text``.

Policy (set by the release owner):
  * Scope        : config families only (md / mdc / cursorrules by default);
                   junk paths (npm-cache, node_modules, .git, ...) are dropped.
  * Anonymity    : EVERY repo_slug is anonymised to a stable pseudonym; the GitHub
                   repo name is never published, regardless of licence. The only
                   link back is a private anon_map written outside the upload dir.
  * Duplicates   : kept at occurrence level. Each row carries ``dup_count``
                   (occurrences sharing its content hash) and ``is_duplicate``
                   (False on the first occurrence, True on the rest).
  * Redaction    : the validated scrubber from make_sample.py is applied to the
                   corpus text (size gate + secret scan + PII redaction). Files are
                   NOT dropped by licence; the repo licence is kept only as metadata.

Usage:
  python -m data.scripts.build_full \\
      --manifest ../data/raw/metadata/artifacts.jsonl \\
      --artifacts-root ./data/artifacts \\
      --out ./data/hf_release --families md,mdc,cursorrules

  python -m data.scripts.build_full --self-check      # offline, no manifest/network

Then push (https://huggingface.co/datasets/searchsim/AgentArtifactCorpus):
  huggingface-cli upload searchsim/AgentArtifactCorpus ./data/hf_release --repo-type dataset
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import sys
from collections import Counter

# Import the sibling scrubber directly, so this works whether invoked as a
# module (python -m data.scripts.build_full) or as a plain file.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from make_sample import family_of, redact, has_secret  # type: ignore  # noqa: E402

CARD_TEMPLATE = pathlib.Path(__file__).resolve().parent / "hf_dataset_card.md"
JUNK_RE = re.compile(
    r"(/\.npm-cache/|/_cacache/|/node_modules/|/\.git/|/dist/|/build/|"
    r"/\.cache/|/\.venv/|package-lock|sha512/)", re.I)
# Platforms whose config files are not always .md: windsurf/continue keep
# extensionless `rules`/`workflows`/`skills` files and yaml. Admit those too.
WIDEN_PLATFORMS = {"windsurf", "continue", "copilot"}
EXTRA_TEXT_EXTS = {"yaml", "yml", ""}  # admitted only for WIDEN_PLATFORMS ('' = extensionless)


def ext_of(name: str) -> str:
    """Lowercased extension, treating dotfiles like ``.cursorrules`` correctly."""
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def family_of_path(path: str) -> str:
    """Path-aware family. ``family_of`` only sees the filename, so cursor rules at
    ``.cursor/rules/*.mdc`` fall through to 'other'; recover them from the path."""
    name = path.rsplit("/", 1)[-1]
    fam = family_of(name)
    if fam != "other":
        return fam
    low = path.lower()
    if ext_of(name) in {"mdc", "cursorrules"} or ".cursor" in low:
        return "cursorrules"
    if ".windsurf" in low or ext_of(name) == "windsurfrules":
        return "windsurf"
    if ".continue" in low or ext_of(name) == "continuerules":
        return "continue"
    return "other"


def in_scope(rec: dict, families: set[str]) -> bool:
    """Config-families-only scope: keep the chosen extensions and drop junk trees;
    additionally admit windsurf/continue/copilot config files that aren't .md."""
    path = rec["path"]
    if JUNK_RE.search("/" + path):
        return False
    ext = ext_of(path.rsplit("/", 1)[-1])
    if ext in families:
        return True
    return rec.get("platform") in WIDEN_PLATFORMS and ext in EXTRA_TEXT_EXTS


def load_opt_outs(registry: pathlib.Path) -> set[tuple[str, str | None]]:
    out: set[tuple[str, str | None]] = set()
    if not registry.exists():
        return out
    for line in registry.read_text().splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        repo, _, fp = s.partition("\t")
        out.add((repo.strip(), fp.strip() or None))
    return out


def is_opted_out(slug: str, path: str, opt_outs) -> bool:
    return (slug, None) in opt_outs or (slug, path) in opt_outs


def anon_slug(slug: str) -> str:
    """Stable, non-identifying pseudonym for a repository (hides the GitHub name)."""
    return "anon/" + hashlib.sha256(slug.encode()).hexdigest()[:16]


def manifest_row(rec: dict, *, dup_count: int, is_duplicate: bool, repo_license) -> dict:
    """Metadata row (no text). Every ``repo_slug`` is anonymised: the GitHub repo name
    is never published. ``repo_license`` (SPDX) is kept because it is not identifying."""
    stats = rec.get("content_stats") or {}
    return {
        "id": rec["artifact_id"],
        "repo_slug": anon_slug(rec["repo_full_name"]),  # always anonymised
        "file_path": rec["path"],
        "family": family_of_path(rec["path"]),
        "platform": rec.get("platform"),
        "function": rec.get("function"),
        "authorship": rec.get("authorship"),
        "specificity": rec.get("specificity"),
        "size_bytes": rec.get("size_bytes"),
        "char_count": stats.get("char_count"),
        "crawl_timestamp": rec.get("crawl_timestamp"),
        "repo_license": repo_license,
        "anonymized": True,
        "dup_count": dup_count,
        "is_duplicate": is_duplicate,
    }


def scrub_text(path_on_disk: pathlib.Path):
    """Return (redacted_text, redactions) or (None, reason). Drops on read/size/secret;
    licensing is handled at row level (anonymise-or-keep), not here."""
    try:
        text = path_on_disk.read_text(errors="ignore")
    except OSError as e:
        return None, f"read-error: {e}"
    if not 200 <= len(text) <= 60_000:
        return None, f"size-out-of-range ({len(text)})"
    secret, why = has_secret(text)
    if secret:
        return None, f"secret-detected: {why}"
    cleaned, n_red = redact(text)
    return cleaned, n_red


def write_shard(rows, out_dir: pathlib.Path, idx: int, *, drop_cols=()):
    import pyarrow as pa
    import pyarrow.parquet as pq
    out_dir.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pylist(rows)
    for c in drop_cols:
        if c in table.column_names:
            table = table.drop([c])
    pq.write_table(table, out_dir / f"part-{idx:05d}.parquet", compression="zstd")


def run_build(args):
    families = {e.strip().lower() for e in args.families.split(",") if e.strip()}
    license_map = json.loads(args.license_map.read_text()) if args.license_map else None
    opt_outs = load_opt_outs(args.opt_out_registry)
    root = args.artifacts_root
    anon_map: dict[str, str] = {}  # anon_slug -> real repo, held back for opt-out compliance

    # Pass 1: count content hashes among in-scope, non-opted-out records (for dup_count).
    dup_total: Counter = Counter()
    n_scope = 0
    with open(args.manifest) as fh:
        for line in fh:
            rec = json.loads(line)
            if not in_scope(rec, families):
                continue
            if is_opted_out(rec["repo_full_name"], rec["path"], opt_outs):
                continue
            dup_total[rec["artifact_id"]] += 1
            n_scope += 1
    print(f"  in-scope artefacts: {n_scope} ({len(dup_total)} unique by content)")

    # Pass 2: emit manifest rows (all in-scope) + corpus rows (materialised + scrubbed).
    args.out.mkdir(parents=True, exist_ok=True)
    man_dir, corp_dir = args.out / "manifest", args.out / "corpus"
    man_shard, corp_shard = [], []
    man_idx = corp_idx = 0
    seen: set[str] = set()
    drops: Counter = Counter()
    n_material = redactions_total = n_optout = 0

    with open(args.manifest) as fh:
        for line in fh:
            rec = json.loads(line)
            slug, path = rec["repo_full_name"], rec["path"]
            if not in_scope(rec, families):
                continue
            if is_opted_out(slug, path, opt_outs):
                n_optout += 1
                continue
            aid = rec["artifact_id"]
            is_dup = aid in seen
            seen.add(aid)
            anon_map[anon_slug(slug)] = slug
            repo_lic = (license_map.get(slug) or "").lower() or None if license_map else None
            row = manifest_row(rec, dup_count=dup_total[aid], is_duplicate=is_dup,
                               repo_license=repo_lic)
            man_shard.append(row)

            disk = root / slug.replace("/", "__", 1) / path
            if disk.exists():
                cleaned, res = scrub_text(disk)  # keep all; only read/size/secret drop
                if cleaned is None:
                    drops[str(res).split(":")[0].split(" (")[0]] += 1  # collapse size buckets
                else:
                    corp_shard.append({**row, "text": cleaned,
                                       "char_len": len(cleaned), "redactions": res})
                    n_material += 1
                    redactions_total += res
            else:
                drops["not-materialised"] += 1

            if len(man_shard) >= args.shard_size:
                write_shard(man_shard, man_dir, man_idx); man_idx += 1; man_shard = []
            if len(corp_shard) >= args.shard_size:
                write_shard(corp_shard, corp_dir, corp_idx); corp_idx += 1; corp_shard = []
    if man_shard:
        write_shard(man_shard, man_dir, man_idx)
    if corp_shard:
        write_shard(corp_shard, corp_dir, corp_idx)

    if CARD_TEMPLATE.exists():
        (args.out / "README.md").write_text(CARD_TEMPLATE.read_text())
    # The reverse map is the ONLY link from anon_slug back to the real repo. It is
    # written OUTSIDE the upload dir so it is never published; maintainers keep it to
    # honour future opt-outs. Never add it to the Hugging Face dataset.
    args.anon_map.parent.mkdir(parents=True, exist_ok=True)
    args.anon_map.write_text(json.dumps(anon_map))
    stats = {
        "in_scope": n_scope, "unique_content": len(dup_total),
        "manifest_rows": n_scope, "corpus_rows": n_material,
        "opted_out": n_optout, "redactions_applied": redactions_total,
        "unique_repos_anonymized": len(anon_map),
        "corpus_drop_reasons": dict(drops), "families": sorted(families),
    }
    (args.out / "build_stats.json").write_text(json.dumps(stats, indent=2))
    print(f"done: manifest {n_scope}, corpus {n_material}, opted-out {n_optout}, "
          f"repos anonymised {len(anon_map)} -> {args.out}")
    print(f"  private repo map -> {args.anon_map}")
    print(f"  corpus drops: {dict(drops)}")


def self_check():
    """Offline regression check: fake manifest + fake disk. Exits non-zero on failure."""
    import tempfile
    fams = {"md", "mdc", "cursorrules"}
    P = lambda path, platform="universal": {"path": path, "platform": platform}  # noqa: E731
    # scope + family
    assert in_scope(P("AGENTS.md"), fams) and in_scope(P(".cursor/rules/x.mdc"), fams)
    assert not in_scope(P("src/app.ts"), fams), "code files must be out of scope"
    assert not in_scope(P(".claude/plugins/.npm-cache/_cacache/x"), fams), "junk must be dropped"
    # widened platforms: extensionless config admitted, images still dropped
    assert in_scope(P(".windsurf/rules", "windsurf"), fams), "windsurf config must be caught"
    assert not in_scope(P(".windsurf/logo.svg", "windsurf"), fams), "images stay out"
    assert family_of_path(".cursor/rules/x.mdc") == "cursorrules"
    assert family_of_path(".windsurf/rules/build.md") == "windsurf"
    assert family_of_path(".continue/rules/x.md") == "continue"

    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        (root / "alice__proj").mkdir()
        body = "license: MIT\n# rules\n" + ("Email dev@example.com now. " * 12)
        (root / "alice__proj" / "AGENTS.md").write_text(body)
        recs = [
            {"artifact_id": "hashA", "repo_full_name": "alice/proj", "path": "AGENTS.md",
             "platform": "universal", "function": "instruction", "size_bytes": len(body),
             "content_stats": {"char_count": len(body)}},
            {"artifact_id": "hashA", "repo_full_name": "bob/dup", "path": "AGENTS.md",
             "platform": "universal", "size_bytes": len(body), "content_stats": {}},  # dup body, no disk
            {"artifact_id": "hashB", "repo_full_name": "c/x", "path": "src/app.ts"},  # out of scope
        ]
        man = root / "artifacts.jsonl"
        man.write_text("\n".join(json.dumps(r) for r in recs))

        class A:
            manifest = man; artifacts_root = root; out = root / "hf"
            families = "md,mdc,cursorrules"; license_map = None
            anon_map = root / "anon_map.json"
            opt_out_registry = root / "nope.txt"; shard_size = 100
        run_build(A())

        import pyarrow.parquet as pq
        m = pq.read_table(A.out / "manifest" / "part-00000.parquet").to_pylist()
        c = pq.read_table(A.out / "corpus" / "part-00000.parquet").to_pylist()
        assert len(m) == 2, f"manifest should hold 2 in-scope rows (ts dropped), got {len(m)}"
        assert {r["is_duplicate"] for r in m} == {False, True}, "dup flag per occurrence"
        assert all(r["dup_count"] == 2 for r in m), "hashA appears twice"
        # every repo_slug is anonymised, and the real name never appears
        assert all(r["repo_slug"].startswith("anon/") and r["anonymized"] for r in m)
        assert not any("alice/proj" in r["repo_slug"] for r in m), "real repo name leaked"
        assert len(c) == 1, f"only alice/proj is materialised, got {len(c)}"
        assert c[0]["repo_slug"] == anon_slug("alice/proj")
        assert "dev@example.com" not in c[0]["text"] and c[0]["redactions"] >= 1
        assert "text" not in m[0], "manifest must not carry text"
        # the private reverse map exists and resolves the pseudonym
        amap = json.loads((A.anon_map).read_text())
        assert amap[anon_slug("alice/proj")] == "alice/proj", "reverse map must resolve"
    print("self-check OK")


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--self-check", action="store_true", help="run the offline regression check")
    p.add_argument("--manifest", type=pathlib.Path,
                   default=pathlib.Path("../data/raw/metadata/artifacts.jsonl"))
    p.add_argument("--artifacts-root", type=pathlib.Path, default=pathlib.Path("data/artifacts"))
    p.add_argument("--out", type=pathlib.Path, default=pathlib.Path("data/hf_release"))
    p.add_argument("--families", default="md,mdc,cursorrules,windsurfrules,continuerules")
    p.add_argument("--license-map", type=pathlib.Path, default=None,
                   help="JSON {'owner/repo': spdx} from the crawl; annotates repo_license only")
    p.add_argument("--anon-map", type=pathlib.Path, default=pathlib.Path("data/anon_map.json"),
                   help="private anon_slug->repo map for opt-outs; NEVER upload this")
    p.add_argument("--opt-out-registry", type=pathlib.Path,
                   default=pathlib.Path("data/opt_out_registry.txt"))
    p.add_argument("--shard-size", type=int, default=50_000)
    args = p.parse_args()
    if args.self_check:
        self_check()
    else:
        run_build(args)


if __name__ == "__main__":
    main()
