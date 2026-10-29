# 辨字（ONNX Runtime；偵測 PP-OCRv5 mobile、辨識 PP-OCRv6 small）所需的套件與模型，供 ragflow worker 的
# initContainer 複製進 emptyDir。
#
# 為什麼不是 FROM infiniflow/ragflow：那個基底映像有 36 層、展開約 10GB，而 CI runner 的 Buildah 用
# vfs 儲存驅動（那台機器擋 unshare，用不了 overlay）。vfs 沒有寫時複製，每一層都完整複製一次 rootfs，
# 三次建置都死在拉基底映像的中途（no space left on device）。這個映像只含新增的檔案，worker 本體仍用
# 上游映像（digest 不變），所以建置不碰基底。
#
# 為什麼是 rapidocr（ONNX Runtime）而不是 paddleocr：paddleocr 需要 paddlepaddle（約 1GB）與系統的
# libgomp，上游映像兩者都沒有；rapidocr 是純 Python 套件，推論走 worker 映像已有的 onnxruntime，模型是
# 官方 PP-OCR 的 ONNX 匯出。DeepDOC 內建的 det／rec 是簡體字表，所以不用它。
#
# 偵測 PP-OCRv5 mobile、辨識 PP-OCRv6 small（2026-10-28 起；之前辨識是 v5 server，v5 mobile 辨識會整個丟掉
# 「一」「二」「工」等字所以沒用）。staging worker 同映像、同 cgroup 3 核（i7-14700KF），數位 PDF 25 份 1096 框、
# 20906 字，以文字層為正解：v5 server 辨識 1902.5 秒、字元錯誤率 2.98%；v6 small 28.9 秒、2.43%。v6 small 的
# 辨識模型與字表隨 rapidocr 3.10 的 wheel 附帶；v6 偵測沒評估過，不換。
#
# 套件與模型全部以 sha256 釘死（requirements-ocr.txt、fetch_ocr_models.py）。--no-deps：worker 映像已有
# numpy／opencv／shapely／pyclipper／pyyaml／tqdm／pillow／requests，讓 rapidocr 自己拉依賴會把 numpy
# 升到 2.x、與 RAGFlow 其他套件衝突。四個套件都是純 Python（antlr4 為 sdist，建置時編成純 Python 輪），
# 與 worker 的 Python 3.13 版本無關，但建置階段仍用 3.13 以對齊位元碼與語法。
#
# 升級 checklist：
#   1. 改 requirements-ocr.txt（uv pip compile --generate-hashes --no-deps）與 fetch_ocr_models.py 的 URL／sha256；
#      換辨識模型時用 gen_simplified_only_chars.py 重新產生 text_only/simplified_only_chars.txt
#   2. 合併進 main 後 CI 以內容定址 tag（scripts/ci/ocr-assets-tag.sh）建置推送；MR pipeline 只建不推
#   3. 另開 MR 把新 digest 釘進 statefulset.yaml 的 copy-ocr-assets initContainer（執行期改動跟著這支 MR 走）
FROM docker.io/library/python:3.13-slim@sha256:70729b46c69b4f1e97c4822c1af3df53a1476cf5ddc6c087c0c10bc3a5678c2f AS build

WORKDIR /build
COPY requirements-ocr.txt fetch_ocr_models.py ./
RUN pip install --no-cache-dir uv==0.13.0 \
    && uv pip install --target /out/site-packages --no-cache --no-deps --require-hashes -r requirements-ocr.txt \
    && python fetch_ocr_models.py /out/site-packages

FROM docker.io/library/busybox:1.38@sha256:fd8d9aa63ba2f0982b5304e1ee8d3b90a210bc1ffb5314d980eb6962f1a9715d
COPY --from=build /out/site-packages /ocr/site-packages
CMD ["sh", "-c", "cp -a /ocr/site-packages/. /opt/ocr/"]
