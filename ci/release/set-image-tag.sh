#!/usr/bin/env bash
set -euo pipefail
# Name-scoped, prefix-agnostic kustomization image-tag setter.
#
# Sets newTag for exactly the image whose `name:` equals IMAGE (matched literally), leaving every
# other image in the same images: block untouched — regardless of the current tag value. This
# handles both the one-time legacy (staging-* / sha-*) → content-tag migration and steady-state
# content-tag → content-tag bumps, idempotently. It is used instead of a global
# `sed s|newTag:...|...|g` so backend/embedding can carry per-image content tags while frontend
# keeps its commit-sha tag in the very same block.
#
# Since the k8s-image-name-indirection change, `name:` is a short alias (e.g. `backend`) and an
# optional `newName:` line (the full registry path) may sit between `name:` and `newTag:` — the
# matcher stays armed across that line instead of requiring `newTag:` to immediately follow `name:`.
#
# Usage: set-image-tag.sh <kustomization.yaml> <image-name> <new-tag>

FILE="${1:?usage: set-image-tag.sh <kustomization.yaml> <image-name> <new-tag>}"
IMAGE="${2:?image name}"
TAG="${3:?new tag}"

[ -f "$FILE" ] || { echo "set-image-tag.sh: file not found: $FILE" >&2; exit 1; }

awk -v image="$IMAGE" -v tag="$TAG" '
  {
    # Replace the newTag line for the matched name line, tolerating an intervening newName: line.
    if (armed && $0 ~ /^[[:space:]]*newTag:[[:space:]]*/) {
      sub(/newTag:.*/, "newTag: " tag)
      armed = 0
      print
      next
    }
    if (armed && $0 ~ /^[[:space:]]*newName:[[:space:]]*/) {
      print
      next
    }
    armed = 0
    # Strip a leading "  - " / "  " then compare the name value literally (avoids regex metachar
    # pitfalls in the registry path, and the `.*backend$` false-match on resources like
    # `- ../../base/backend`, which have no `name:` and so never compare equal here anyway).
    line = $0
    sub(/^[[:space:]]*-?[[:space:]]*/, "", line)
    if (line == "name: " image) armed = 1
    print
  }
' "$FILE" > "$FILE.tmp"
mv "$FILE.tmp" "$FILE"

# Post-condition: the requested tag must now be present (guards against a renamed image / shifted
# structure silently leaving the file unchanged).
if ! grep -qF "newTag: $TAG" "$FILE"; then
  echo "set-image-tag.sh: post-condition failed — 'newTag: $TAG' absent in $FILE after edit" \
       "(is image name '$IMAGE' still in the images: block?)" >&2
  exit 1
fi
