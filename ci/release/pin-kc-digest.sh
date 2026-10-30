#!/usr/bin/env bash
set -euo pipefail
# Pins a new @sha256 digest + repo name + tag into base/kustomization.yaml's kc images: entry.
# Companion to build-kc's post-push capture (see .gitlab-ci.yml): closes the loop so a
# Renovate-triggered KC base bump doesn't need a manual log-read + hand edit.
#
# name/tag are pinned here too, not just digest — a 2026-08-05 incident showed why: the sibling
# script for backend/frontend/embedding (set-image-tag.sh) only ever touched newTag, leaving
# newName pointed at a registry the project had already migrated away from; the next tag bump
# resolved to a digest/tag that only existed on the new host while newName still said the old
# one, and prod went straight to ImagePullBackOff. Writing all three together from the same
# build's own IMAGE_TAGS_OVERRIDE closes that drift class for kc permanently, instead of relying
# on someone remembering to hand-edit newName "the next time this job succeeds" (see
# overlays/{staging,prod}/kustomization.yaml's same-day history for how that manual step got
# missed).
#
# Since the k8s-image-name-indirection change, kc's digest lives in the kustomization.yaml
# images: entry's `digest:` field (not inline in statefulset.yaml's `image:` line anymore).
# base/kustomization.yaml currently has exactly one images: entry (kc's), so direct matches on
# newName:/newTag:/digest: are sufficient — add name: kc-scoped matching if a second
# digest-pinned image ever joins this block.
#
# Usage: pin-kc-digest.sh <kustomization.yaml> <new-digest (sha256:...)> <new-name> <new-tag>

FILE="${1:?usage: pin-kc-digest.sh <kustomization.yaml> <new-digest> <new-name> <new-tag>}"
DIGEST="${2:?new digest, e.g. sha256:abcd...}"
NAME="${3:?new repo name, e.g. registry.envdev.thu.edu.tw/thuaisse-lab/chepb-1150011621/kc}"
TAG="${4:?new tag, e.g. 26.7.0-events-0.57}"

[ -f "$FILE" ] || { echo "pin-kc-digest.sh: file not found: $FILE" >&2; exit 1; }

case "$DIGEST" in
  sha256:*) ;;
  *) echo "pin-kc-digest.sh: digest must start with 'sha256:', got: $DIGEST" >&2; exit 1 ;;
esac

sed -E -i.bak \
  -e "s#^([[:space:]]*newName:[[:space:]]*).*#\1${NAME}#" \
  -e "s#^([[:space:]]*newTag:[[:space:]]*).*#\1${TAG}#" \
  -e "s#^([[:space:]]*digest:[[:space:]]*)sha256:[a-f0-9]{64}#\1${DIGEST}#" \
  "$FILE"
rm -f "$FILE.bak"

# Post-condition: all three requested values must now be present (guards against any of the
# three fields' format silently changing and leaving the file unedited).
for expected in "$DIGEST" "$NAME" "$TAG"; do
  if ! grep -qF "$expected" "$FILE"; then
    echo "pin-kc-digest.sh: post-condition failed — '$expected' absent in $FILE after edit" \
         "(did the newName:/newTag:/digest: field format change?)" >&2
    exit 1
  fi
done
