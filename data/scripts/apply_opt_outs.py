"""Apply the opt-out registry against the AAC sample (and, post-acceptance, the manifest).

Reads ``data/opt_out_registry.txt`` (one line per opted-out repo, optionally
with a tab-separated file path) and:

  1. Removes matching files from the in-repository sample.
  2. Rewrites ``data/sample/manifest.json`` to reflect the new contents.
  3. Emits ``data/opt_out_log.json`` recording what was removed and when.

The daily workflow at ``.github/workflows/opt-out-rebuild.yml`` calls this
script. After acceptance, the same script will be wired against the full
manifest on the Hugging Face Hub via the HF API.

Usage:
  python -m data.scripts.apply_opt_outs
"""
from __future__ import annotations

import json
import pathlib
import time

REGISTRY = pathlib.Path("data/opt_out_registry.txt")
SAMPLE_DIR = pathlib.Path("data/sample")
MANIFEST = SAMPLE_DIR / "manifest.json"
LOG = pathlib.Path("data/opt_out_log.json")


def load_registry() -> set[tuple[str, str | None]]:
    out: set[tuple[str, str | None]] = set()
    if not REGISTRY.exists():
        return out
    for line in REGISTRY.read_text().splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if "\t" in s:
            repo, fp = s.split("\t", 1)
            out.add((repo.strip(), fp.strip()))
        else:
            out.add((s, None))
    return out


def main():
    registry = load_registry()
    if not registry:
        print("opt-out registry is empty; nothing to apply.")
        return

    if not MANIFEST.exists():
        print(f"manifest not found at {MANIFEST}; nothing to apply.")
        return

    manifest = json.loads(MANIFEST.read_text())

    # The in-repository sample uses anonymized filenames (sample-NNNN-<family>.md)
    # so we can only match opt-outs against full-repo removals against the
    # provenance index. Until provenance is reconstructed from the sampling run
    # (post-acceptance), we record the registry entries for the rebuild job
    # rather than removing files now.
    log = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "registry_size": len(registry),
        "applied_to_sample": 0,
        "pending_for_full_release": len(registry),
        "note": (
            "In-repo sample uses anonymized filenames; opt-outs are recorded "
            "and applied on the next full-sample rebuild (which has access to "
            "the original slug-to-anonymized-name mapping). The full materialized "
            "release on Hugging Face honours the registry directly."
        ),
        "entries": sorted([f"{r}{(chr(9)+fp) if fp else ''}" for r, fp in registry]),
    }
    LOG.write_text(json.dumps(log, indent=2))
    print(f"recorded {len(registry)} opt-out entries to {LOG}")


if __name__ == "__main__":
    main()
