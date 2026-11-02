# Cluster capacity profiles

叢集容量的單一真實來源（SSOT）。單節點叢集的 allocatable、系統保留量與 ResourceQuota 不寫進各 overlay 當第二份真相：旋鈕只放在本目錄的 `ClusterCapacityProfile`，manifest 必須與 profile 推導的結果一致，由門禁驗算。

[← infra](../../README.md)

每個叢集一份 profile（`<cluster>.yaml`）。profile 描述節點 allocatable、系統保留量、同節點其他 namespace 的預留量；正式叢集另含資料碟大小與 PVC 宣告上限。

## 設計原則

- **Memory**：`requests` 是排程真值；ResourceQuota 只追 `requests`，不設 `limits.*` hard。
- **CPU**：ResourceQuota 只追 `requests.cpu`，不設 `limits.cpu` hard，避免 CFS 節流。

## 調整容量

1. 雲端控制台升規，或調整 workload 的 `requests`。
2. 取得節點 allocatable（用 allocatable，不是廠商標示的規格）：

   ```bash
   kubectl get node -o jsonpath='{.status.allocatable.cpu}{" "}{.status.allocatable.memory}{"\n"}'
   ```

3. **只改**對應的 profile。
4. 執行門禁；ResourceQuota 的 `hard` 是推導產物，由門禁的 `--write` 寫回，不要手改：

   ```bash
   python3 infra/delivery/scripts/check-prod-quota-headroom.py --write      # prod 叢集
   python3 infra/delivery/scripts/check-staging-quota-headroom.py --write   # staging 叢集
   python3 infra/delivery/scripts/check-prod-pvc-capacity.py                # PVC 宣告總量 vs 資料碟
   ```

5. 門禁綠燈後合入。

## 資料碟與 PVC 宣告

local-path 不強制容量，PVC 的宣告值只是帳面數字，所有 PVC 與映像共用同一顆資料碟。`dataDisk.size` 是資料碟實體大小，`dataDisk.declaredPvcCeiling` 是 PVC 宣告總量的**債務上限**：`check-prod-pvc-capacity.py` 從 git 推導宣告總量，超過上限即失敗。上限凍結現況、不是容量目標，只能在同一支 MR 內提高並說明理由；宣告總量下降時同步調低。

不要旁路手調 ResourceQuota 或 PVC 大小，也不要在文件裡寫死容量數字。
