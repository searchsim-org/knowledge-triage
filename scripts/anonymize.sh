#!/usr/bin/env bash
# Prepare an anonymous-friendly zip of this repository for upload to
# anonymous.4open.science (used during double-blind review).
#
# What this does:
#   1. Copies the repository to a staging directory, excluding .git, .venv,
#      caches, secrets, and the raw artefacts directory.
#   2. Replaces the canonical repository URL with an anonymised placeholder
#      across all text files (the canonical URL identifies the authors).
#   3. Produces submission.review.zip ready for upload to anonymous.4open.science.
#
# Run from the repository root:
#   bash scripts/anonymize.sh

set -euo pipefail

CANONICAL_URL="https://github.com/searchsim-org/knowledge-triage"
CANONICAL_SLUG="searchsim-org/knowledge-triage"
PLACEHOLDER_URL="https://anonymous.4open.science/r/knowledge-triage-anon"
PLACEHOLDER_SLUG="anonymous-author/knowledge-triage-anon"

STAGE_DIR="${TMPDIR:-/tmp}/knowledge-triage-anon-$$"
OUT_ZIP="submission.review.zip"

if [[ ! -f "pyproject.toml" || ! -d "knowledge_triage" ]]; then
    echo "error: run this script from the repository root." >&2
    exit 1
fi

echo "  staging at ${STAGE_DIR}"
rsync -a \
    --exclude '.git/' \
    --exclude '.venv/' \
    --exclude '__pycache__/' \
    --exclude '*.pyc' \
    --exclude 'data_cache/' \
    --exclude 'data/artifacts/' \
    --exclude '.env' \
    --exclude '.env.*' \
    --exclude '*.review.zip' \
    --exclude '.DS_Store' \
    --exclude '.anonymized/' \
    ./ "${STAGE_DIR}/"

# Restore .env.example explicitly (rsync excluded by .env.*)
[[ -f ".env.example" ]] && cp .env.example "${STAGE_DIR}/.env.example"

echo "  rewriting canonical URL"
# Use grep to find candidates, then sed in place. Limit to text files.
find "${STAGE_DIR}" -type f \
    \( -name '*.md' -o -name '*.py' -o -name '*.toml' -o -name '*.yml' \
       -o -name '*.yaml' -o -name '*.txt' -o -name '*.cfg' -o -name '*.ini' \) \
    -print0 | while IFS= read -r -d '' f; do
    if grep -qE "(${CANONICAL_URL}|${CANONICAL_SLUG})" "$f"; then
        # macOS sed needs an empty backup arg; this idiom is portable.
        if [[ "$(uname)" == "Darwin" ]]; then
            sed -i '' -e "s|${CANONICAL_URL}|${PLACEHOLDER_URL}|g" \
                       -e "s|${CANONICAL_SLUG}|${PLACEHOLDER_SLUG}|g" "$f"
        else
            sed -i -e "s|${CANONICAL_URL}|${PLACEHOLDER_URL}|g" \
                    -e "s|${CANONICAL_SLUG}|${PLACEHOLDER_SLUG}|g" "$f"
        fi
    fi
done

echo "  verifying no canonical URL survived"
if grep -rqE "(${CANONICAL_URL}|${CANONICAL_SLUG})" "${STAGE_DIR}"; then
    echo "error: canonical URL still present after rewrite." >&2
    grep -rE "(${CANONICAL_URL}|${CANONICAL_SLUG})" "${STAGE_DIR}" | head -5 >&2
    exit 2
fi

echo "  producing ${OUT_ZIP}"
( cd "${STAGE_DIR}" && zip -qr "${OLDPWD}/${OUT_ZIP}" . )

rm -rf "${STAGE_DIR}"

bytes=$(stat -f%z "${OUT_ZIP}" 2>/dev/null || stat -c%s "${OUT_ZIP}")
mb=$(awk -v b="${bytes}" 'BEGIN { printf "%.1f", b/1024/1024 }')
echo "  done: ${OUT_ZIP} (${mb} MB)"
echo
echo "Next step: upload ${OUT_ZIP} to https://anonymous.4open.science"
echo "and use the returned hash URL in the submission."
