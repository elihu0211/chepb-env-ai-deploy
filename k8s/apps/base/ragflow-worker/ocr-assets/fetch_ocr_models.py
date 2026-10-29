"""建置映像時下載 PP-OCRv5 mobile 偵測模型並驗 sha256，放進 <site-packages 目錄>/rapidocr/models。

辨識用的 PP-OCRv6 small（``PP-OCRv6_rec_small.onnx``，字表內嵌在 ONNX 中繼資料）隨 rapidocr 3.10 的 wheel
附帶，wheel 已由 requirements-ocr.txt 的 sha256 釘死，不另外下載。檔名要等於 rapidocr 預設模型清單網址的
檔名，rapidocr 才會用本機檔（同名且 sha256 相符就不下載）。字型只有視覺化才用，3.10 起不在初始化時檢查。

只在 docker build 執行（需要對外連線）；執行期 worker 不下載任何東西。任何一個檔案雜湊對不上就讓
建置失敗，不留半套模型。
"""

import hashlib
import sys
import urllib.request
from pathlib import Path

BASE = "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0"
# (相對路徑, 存檔名, sha256)
FILES = [
    (
        "onnx/PP-OCRv5/det/ch_PP-OCRv5_det_mobile.onnx",
        "ch_PP-OCRv5_det_mobile.onnx",
        "4d97c44a20d30a81aad087d6a396b08f786c4635742afc391f6621f5c6ae78ae",
    ),
]


def main() -> int:
    models_dir = Path(sys.argv[1]) / "rapidocr" / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    for rel, name, sha in FILES:
        target = models_dir / name
        with urllib.request.urlopen(f"{BASE}/{rel}", timeout=120) as resp:  # noqa: S310
            data = resp.read()
        got = hashlib.sha256(data).hexdigest()
        if got != sha:
            print(f"FATAL: {name} sha256 {got} != {sha}", file=sys.stderr)
            return 1
        target.write_bytes(data)
        print(f"ok {name} {len(data)} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
