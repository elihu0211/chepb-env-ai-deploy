# trivy config（CI 的 trivy-config job）的設定類豁免。
#
# 為什麼是 --ignore-policy 而不是 .trivyignore：flat 格式只能寫規則 ID，一條 AVD-KSV-0014 會蓋掉
# rendered/ 裡所有資源，包括日後新增、沒人審過的工作負載。行內 `# trivy:ignore:` 官方只支援
# Terraform／CloudFormation／Helm／Dockerfile，純 K8s YAML 無效，而且 kustomize 渲染會丟掉註解。
# VEX 官方只支援 vulnerability，不支援 misconfiguration。
#
# 機制：`trivy config --ignore-policy <本檔>`。每一筆 finding 都會丟進 `data.trivy.ignore` 求值
# （input 是 DetectedMisconfiguration，`input.Type == "misconfiguration"`）。這裡以「規則 ID ＋
# Message 裡的 kind／資源名稱（Message 有 namespace 時連 namespace）」鎖定，不在清單裡的資源一律
# 照常報出來。沒有到期日：綁的是具體資源，資源改名或拿掉就自然不再匹配。
#
# 格式規則（ci/scripts/check-trivy-ignore-policy.py 在 validate job 強制檢查）：
#   - 每筆一行：{"id": "KSV-NNNN", "msg": `^...`, ...}
#   - msg 必須以 ^ 開頭、不得含 .* 或 .+（避免一條 regex 蓋掉整個 kind）
#   - approved 每筆必須有非空 "why"；transitional 每筆必須有 "issue"（追蹤 issue URL）
#   - `ignore if` 只能有下面兩條
# ConfigMap 名稱一律容許可選的 kustomize hash 後綴 `(-[a-z0-9]{10})?`（configMapGenerator）。
#
# 範圍是本庫 rendered/（chepb 租戶）。叢集共用元件（NGF、node-sshd-optimizer 等）在 cluster-deploy，
# 它們的豁免不在這裡。
package trivy

import rego.v1

default ignore := false

ignore if {
	input.Type == "misconfiguration"
	some e in approved
	input.ID == e.id
	regex.match(e.msg, input.Message)
}

ignore if {
	input.Type == "misconfiguration"
	some e in transitional
	input.ID == e.id
	regex.match(e.msg, input.Message)
}

# ── 明確核准（已審查、理由成立）──────────────────────────────────────────────
approved := [
	{"id": "KSV-0053", "msg": `^Role 'chepb-developer' `, "why": "pods/exec 刻意開放給工程師 debug；roles.yaml 的 SECURITY NOTE 記錄決策與補償（k8s audit log）"},
]

# ── 過渡列舉（既有、未經審查，原本只是被全域 ID 豁免順手蓋掉）──────────────────
# 不是核准：列在這裡只為了不讓 trivy-config 立刻對所有 MR 全紅。每筆掛追蹤 issue，
# 補完 securityContext（或審查後確認為誤判、搬到 approved 並寫 why）就刪掉該行。
# 新增的工作負載不在這份清單裡，會被照常擋下——不要把新資源加進這裡。
transitional := [
	# KSV-0014 readOnlyRootFilesystem 未設（待補 securityContext）
	{"id": "KSV-0014", "msg": `^Container 'keycloak-config-cli' of Job 'chepb-keycloak-config-cli' `, "issue": "https://gitlab.com/thuaisse-lab/chepb-1150011621/-/issues/11"},
	{"id": "KSV-0014", "msg": `^Container 'litellm-proxy' of Deployment 'litellm-proxy' `, "issue": "https://gitlab.com/thuaisse-lab/chepb-1150011621/-/issues/11"},
	{"id": "KSV-0014", "msg": `^Container 'run-prisma-migrate' of Deployment 'litellm-proxy' `, "issue": "https://gitlab.com/thuaisse-lab/chepb-1150011621/-/issues/11"},
	{"id": "KSV-0014", "msg": `^Container 'modsecurity-crs' of Deployment 'chepb-waf' `, "issue": "https://gitlab.com/thuaisse-lab/chepb-1150011621/-/issues/11"},
	{"id": "KSV-0014", "msg": `^Container 'reaper' of CronJob 'stale-job-reaper' `, "issue": "https://gitlab.com/thuaisse-lab/chepb-1150011621/-/issues/11"},

	# KSV-0109 ConfigMap 疑似存放 secret（待審查；目前看來皆為字樣誤判）
	{"id": "KSV-0109", "msg": `^ConfigMap 'chepb-regulations-flags(-[a-z0-9]{10})?' in '(chepb|chepb-staging)' namespace `, "issue": "https://gitlab.com/thuaisse-lab/chepb-1150011621/-/issues/13"},
	{"id": "KSV-0109", "msg": `^ConfigMap 'litellm-config(-[a-z0-9]{10})?' in '(chepb|chepb-staging)' namespace `, "issue": "https://gitlab.com/thuaisse-lab/chepb-1150011621/-/issues/13"},
]
