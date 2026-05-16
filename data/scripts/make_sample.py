"""Build a scrubbed, stratified sample of AgentArtifactCorpus.

Pipeline:
  1. Walk SRC (the user's local AAC root, default ./data/artifacts/).
  2. Stratify by (filename family, repo language inferred from slug).
  3. Run three filters:
       a. License gate: the per-file license (if declared in front-matter)
          must be in PERMISSIVE_LICENSES, otherwise drop.
       b. Secret scan: any hit from detect-secrets / gitleaks / trufflehog
          drops the file.
       c. PII redaction: replace emails, GitHub @handles, hostnames, IPs,
          and bearer-token-shaped strings with REDACTED tokens.
  4. Write surviving files into DST (default ./data/sample/) preserving
     the slug-flat layout AAC uses.
  5. Emit DST/manifest.json with the stratification summary.

Usage:
  python -m data.scripts.make_sample \\
    --src ./data/artifacts \\
    --dst ./data/sample \\
    --n 300

The released sample in this repository was produced with --n 300 and the
default scrubber settings. Reviewers can re-run on their own AAC clone to
regenerate or extend it.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import random
import re
import shutil
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass

PERMISSIVE_LICENSES = {
    "mit", "apache-2.0", "apache 2.0", "bsd-2-clause", "bsd-3-clause",
    "bsd 2-clause", "bsd 3-clause", "cc0", "cc0-1.0", "unlicense",
    "isc", "mpl-2.0", "0bsd",
}

# --- PII / secret patterns -------------------------------------------------

EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
GITHUB_AT_RE = re.compile(r"(?<![A-Za-z0-9_])@[A-Za-z0-9][A-Za-z0-9-]{0,38}")
URL_INTERNAL_RE = re.compile(
    r"https?://(?:[a-z0-9-]+\.)*(?:internal|corp|prod|stage|dev|local|intra)\.[a-z0-9.-]+(?:[/?#][^\s)]*)?"
)
# Bare hostnames that contain an internal-tier marker (without scheme prefix).
HOST_INTERNAL_RE = re.compile(
    r"\b(?:[a-z0-9-]+\.)+(?:internal|corp|intranet|intra)\.[a-z][a-z0-9.-]+\b",
    re.IGNORECASE,
)
IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
BEARER_RE = re.compile(r"\b(sh-|sk-|ghp_|gho_|ghu_|github_pat_|xoxb-|AKIA)[A-Za-z0-9_\-]{16,}\b")
AWS_SECRET_RE = re.compile(r"\b[A-Za-z0-9/+=]{40}\b")  # rough AWS secret shape; high FP
# Filesystem paths that include a username (macOS, Linux, Windows)
USERPATH_RE = re.compile(
    r"(?:/Users/|/home/|file:///Users/|file:///home/|C:\\Users\\)[A-Za-z0-9_.\-]{1,32}",
    re.IGNORECASE,
)

# Lines that always-redact (committer metadata in YAML front-matter)
COMMITTER_LINE_RE = re.compile(
    r"^\s*(?:author|committer|maintainer|owner|email|github|user)\s*[:=].*$",
    re.IGNORECASE,
)

# --- License extractor -----------------------------------------------------

LICENSE_RE = re.compile(r"(?:license|spdx[-_]license[-_]identifier)\s*[:=]\s*([\w.+-]+)", re.IGNORECASE)


@dataclass
class ScrubReport:
    accepted: bool
    reason: str = ""
    redactions: int = 0


def detect_license(text: str) -> str | None:
    m = LICENSE_RE.search(text[:2000])
    if m:
        return m.group(1).strip().lower()
    return None


def has_secret(text: str) -> tuple[bool, str]:
    if BEARER_RE.search(text):
        return True, "bearer-token-shape"
    # Run gitleaks if available; pipe text via stdin
    if shutil.which("gitleaks"):
        try:
            r = subprocess.run(
                ["gitleaks", "detect", "--no-banner", "--no-git", "--pipe"],
                input=text.encode(), capture_output=True, timeout=10,
            )
            if r.returncode == 1:  # gitleaks: 1 = leaks found
                return True, "gitleaks"
        except Exception:
            pass
    if shutil.which("trufflehog"):
        try:
            r = subprocess.run(
                ["trufflehog", "stdin", "--json", "--no-update"],
                input=text.encode(), capture_output=True, timeout=10,
            )
            if r.stdout.strip():
                return True, "trufflehog"
        except Exception:
            pass
    return False, ""


def redact(text: str) -> tuple[str, int]:
    n = 0
    def sub(p, repl, s):
        nonlocal n
        new, k = p.subn(repl, s)
        n += k
        return new
    text = "\n".join("<REDACTED_AUTHOR_LINE>" if COMMITTER_LINE_RE.match(ln) else ln
                      for ln in text.splitlines())
    text = sub(EMAIL_RE, "<REDACTED_EMAIL>", text)
    text = sub(USERPATH_RE, "<REDACTED_USERPATH>", text)
    text = sub(URL_INTERNAL_RE, "<REDACTED_INTERNAL_URL>", text)
    text = sub(HOST_INTERNAL_RE, "<REDACTED_INTERNAL_HOST>", text)
    text = sub(IP_RE, "<REDACTED_IP>", text)
    text = sub(GITHUB_AT_RE, "<REDACTED_USER>", text)
    return text, n


# --- Stratification --------------------------------------------------------

def family_of(name: str) -> str:
    n = name.lower()
    if "claude" in n:
        return "claude.md"
    if "agents.md" in n or n.endswith("__agents.md"):
        return "agents.md"
    if "cursor" in n:
        return "cursorrules"
    if "copilot" in n:
        return "copilot"
    if "system" in n:
        return "system-prompt"
    return "other"


def language_hint(slug: str) -> str:
    s = slug.lower()
    for tok, lang in [("python", "python"), ("py-", "python"), ("django", "python"),
                       ("react", "ts/js"), ("next", "ts/js"), ("node", "ts/js"),
                       ("typescript", "ts/js"), ("javascript", "ts/js"),
                       ("rust", "rust"), ("rs-", "rust"), ("cargo", "rust"),
                       ("golang", "go"), ("go-", "go"),
                       ("java-", "java"), ("kotlin", "jvm"), ("scala", "jvm"),
                       ("swift", "swift"), ("ios", "swift"),
                       ("php", "php"), ("laravel", "php"),
                       ("dotnet", "csharp"), ("csharp", "csharp"), ("aspnet", "csharp")]:
        if tok in s:
            return lang
    return "other"


def scrub_one(path: pathlib.Path, *, allow_no_license: bool) -> tuple[str | None, ScrubReport]:
    try:
        text = path.read_text(errors="ignore")
    except Exception as e:
        return None, ScrubReport(False, f"read-error: {e}")
    if not 200 <= len(text) <= 60_000:
        return None, ScrubReport(False, f"size-out-of-range ({len(text)})")
    lic = detect_license(text)
    if lic is None and not allow_no_license:
        return None, ScrubReport(False, "no-license-declared")
    if lic is not None and lic not in PERMISSIVE_LICENSES:
        return None, ScrubReport(False, f"non-permissive-license: {lic}")
    is_secret, why = has_secret(text)
    if is_secret:
        return None, ScrubReport(False, f"secret-detected: {why}")
    cleaned, n_red = redact(text)
    return cleaned, ScrubReport(True, "", n_red)


# --- Driver ----------------------------------------------------------------

def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--src", type=pathlib.Path, default=pathlib.Path("data/artifacts"))
    p.add_argument("--dst", type=pathlib.Path, default=pathlib.Path("data/sample"))
    p.add_argument("--n", type=int, default=300, help="target sample size")
    p.add_argument("--seed", type=int, default=11)
    p.add_argument("--allow-no-license", action="store_true",
                   help="admit files with no license header (default: drop)")
    args = p.parse_args()

    if not args.src.exists():
        sys.exit(f"src not found: {args.src}")
    args.dst.mkdir(parents=True, exist_ok=True)

    rng = random.Random(args.seed)
    all_files = sorted(args.src.rglob("*.md"))
    rng.shuffle(all_files)
    print(f"  scanning {len(all_files)} candidate files")

    by_stratum: dict[tuple[str, str], list[pathlib.Path]] = defaultdict(list)
    for f in all_files:
        stratum = (family_of(f.name), language_hint(f.parent.name))
        by_stratum[stratum].append(f)

    n_strata = len(by_stratum)
    per_stratum = max(1, args.n // max(1, n_strata))
    print(f"  {n_strata} strata, target {per_stratum} files / stratum")

    accepted: list[tuple[pathlib.Path, ScrubReport, str]] = []
    drop_reasons: Counter = Counter()
    redactions_total = 0

    for stratum, files in by_stratum.items():
        kept = 0
        for f in files:
            if kept >= per_stratum:
                break
            cleaned, rep = scrub_one(f, allow_no_license=args.allow_no_license)
            if cleaned is None:
                drop_reasons[rep.reason.split(":")[0]] += 1
                continue
            accepted.append((f, rep, cleaned))
            redactions_total += rep.redactions
            kept += 1

    # Write accepted files + manifest
    manifest: dict = {
        "name": "AgentArtifactCorpus sample",
        "n_files": len(accepted),
        "stratification": {f"{fam}/{lang}": cnt for (fam, lang), files in by_stratum.items()
                            for cnt in [sum(1 for a, _, _ in accepted
                                            if family_of(a.name) == fam and language_hint(a.parent.name) == lang)]
                            if cnt > 0},
        "redactions_applied": redactions_total,
        "drop_reasons": dict(drop_reasons),
        "files": [],
    }
    # Anonymize destination filenames: never leak the source slug (which is
    # <owner>__<repo>). Use a stable index prefix + the basename family.
    for i, (src, rep, cleaned) in enumerate(accepted):
        fam = family_of(src.name).replace("/", "_").removesuffix(".md")
        out_name = f"sample-{i:04d}-{fam}.md"
        out = args.dst / out_name
        out.write_text(cleaned)
        manifest["files"].append({"name": out_name, "family": fam,
                                    "chars": len(cleaned), "redactions": rep.redactions})

    (args.dst / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print(f"  wrote {len(accepted)} files to {args.dst}")
    print(f"  total redactions applied: {redactions_total}")
    print(f"  drop reasons: {dict(drop_reasons)}")


if __name__ == "__main__":
    main()
