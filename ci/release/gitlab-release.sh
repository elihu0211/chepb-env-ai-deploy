#!/usr/bin/env bash
set -euo pipefail

# 為剛建好的 prod/vX.Y.Z 建 GitLab Release（Releases API，CI_JOB_TOKEN 認證）：原生的晉升紀錄與 changelog。
# Releases API 沒有 environment 欄位，以 asset link 連到 environment production 與這次的 job。
#
# Usage: gitlab-release.sh <tag> <description.md>
#   PROMOTE_DRY_RUN=true 時只印出要建的內容。

TAG="${1:?Usage: $0 <tag> <description.md>}"
NOTES="${2:?description.md}"
payload="$(TAG="$TAG" NOTES="$NOTES" python3 - <<'PY'
import json, os
print(json.dumps({
    "tag_name": os.environ["TAG"],
    "name": os.environ["TAG"],
    "description": open(os.environ["NOTES"], encoding="utf-8").read(),
    "assets": {"links": [
        {"name": "Environment production", "url": f"{os.environ['CI_PROJECT_URL']}/-/environments?search=production", "link_type": "other"},
        {"name": f"Job {os.environ['CI_JOB_NAME']}", "url": os.environ["CI_JOB_URL"], "link_type": "other"},
    ]},
}, ensure_ascii=False))
PY
)"
if [ "${PROMOTE_DRY_RUN:-false}" = true ]; then
  echo "dry-run：不建 GitLab Release，內容如下"
  printf '%s\n' "$payload"
  exit 0
fi
curl -fsS -X POST -H "JOB-TOKEN: ${CI_JOB_TOKEN:?}" -H "Content-Type: application/json" \
  --data "$payload" "${CI_API_V4_URL:?}/projects/${CI_PROJECT_ID:?}/releases" \
  | python3 -c 'import json,sys;d=json.load(sys.stdin);print("已建 GitLab Release", d["tag_name"], d["_links"]["self"])'
