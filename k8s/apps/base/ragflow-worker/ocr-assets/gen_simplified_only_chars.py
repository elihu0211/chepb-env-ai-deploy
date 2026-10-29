"""由辨識模型的字表導出「簡體專有字」清單，供 worker 鉤子在解碼層禁用（text_only/simplified_only_chars.txt）。

用法（在本目錄）：
    uv run --with hanzidentifier --with onnxruntime python gen_simplified_only_chars.py <PP-OCRv6_rec_small.onnx> \\
        > ../text_only/simplified_only_chars.txt
PP-OCRv6 的字表內嵌在 ONNX 中繼資料的 ``character``（rapidocr 解碼用的就是這份），模型檔在 rapidocr 3.10 wheel 的
rapidocr/models/。繁簡共用字（台、并…）與無法判定的字不收，所以不會誤傷繁體。換辨識模型時重新產生並檢查差異。
"""

import sys

import hanzidentifier as h
import onnxruntime as ort


def main() -> None:
    session = ort.InferenceSession(sys.argv[1], providers=["CPUExecutionProvider"])
    chars = session.get_modelmeta().custom_metadata_map["character"].splitlines()
    sys.stdout.write("".join(c for c in chars if len(c) == 1 and h.identify(c) == h.SIMPLIFIED))


if __name__ == "__main__":
    main()
