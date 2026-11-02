#!/usr/bin/env bash
set -euo pipefail

# 寫回新 Keycloak Digest 至 base/kustomization.yaml 並 Push 提交
KUSTOMIZATION=infra/k8s/apps/base/kustomization.yaml
if [ -z "${KC_IMAGE_DIGEST:-}" ]; then
  echo "No KC_IMAGE_DIGEST from build-kc (job absent or produced none) — nothing to pin." >&2
  exit 0
fi
: "${KC_IMAGE_NAME:?build-kc dotenv missing KC_IMAGE_NAME — see build-kc-image.sh}"
: "${KC_IMAGE_TAG:?build-kc dotenv missing KC_IMAGE_TAG — see build-kc-image.sh}"
bash "$CI_PROJECT_DIR/infra/delivery/release/pin-kc-digest.sh" "$KUSTOMIZATION" "$KC_IMAGE_DIGEST" "$KC_IMAGE_NAME" "$KC_IMAGE_TAG"

if git diff --exit-code -- "$KUSTOMIZATION"; then
  echo "KC digest already up to date, skipping commit."
else
  git add "$KUSTOMIZATION"
  git commit -m "ci: pin new KC image digest ($KC_IMAGE_DIGEST)"
  git push origin "HEAD:${CI_COMMIT_REF_NAME}"
fi
