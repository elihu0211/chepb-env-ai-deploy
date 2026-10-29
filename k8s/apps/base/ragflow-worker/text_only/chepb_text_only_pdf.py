"""這個 worker 的辨字直接接在 ``OCR()``，用 rapidocr（PP-OCRv5 偵測、PP-OCRv6 辨識），不載入 DeepDOC 的 onnx。

``RAGFlowPdfParser`` 與 ``qa`` 的 PDF 解析都在建立時呼叫 ``OCR()``。那個建構子原本會載入
``det.onnx`` 與 ``rec.onnx``（簡體字表）。解析器被建立之前把 ``OCR`` 換成
rapidocr 的 PP-OCRv5 mobile 偵測與 PP-OCRv6 small 辨識（ONNX Runtime，繁簡共用同一組模型與字表）。
回傳形狀跟解析器現在讀的一樣：``detect`` 是框、``recognize_batch`` 是字串。
版面與表格類別仍不載入模型，對應步驟只標閱讀順序。

模型在第一次辨字時才建立。探針是另一個 Python 行程，argv 含 ``/probe/`` 時直接返回，
不 import deepdoc，也不 import rapidocr。引擎載入失敗直接拋錯，不回傳空結果。

辨識從 PP-OCRv5 server 換成 PP-OCRv6 small（2026-10-28，staging 數位 PDF 25 份 1096 框、20906 字，以文字層為正解）：
字元錯誤率 2.95% → 2.30%，頓號「、」從漏掉約一半到幾乎全辨出；辨識耗時見 ocr-assets/Dockerfile。

辨識模型是簡、繁、日、英共用的單一模型，繁體掃描會混出少量簡體專有字（预、页、费…，約每千字 4 至 5 個）。
解碼層在取最大機率前，把字表中「簡體專有字」與少數非臺灣用字（``_NON_TAIWAN_VARIANTS``）的機率設為 0
（``simplified_only_chars.txt`` 由 hanzidentifier 自辨識模型字表導出，繁簡共用字如「台」不受影響）：
引擎原生就不輸出這些字，不對輸出文字做轉換。

PP-OCRv6 small 已知但不處理的差異：中文詞之間的連字號「-」辨成「一」（v5 也會，字形同為一橫，沒有語境無法分辨）；
「≧」辨成「≥」（字表兩者都有，正解裡也有「≥」，禁用會改壞那些）；「，」偶爾辨成「·」（v5 在模擬掃描同樣次數，
禁用「·」只會換成「・」「：」或丟掉標點）。三者都只動到標點與符號位置，對檢索影響小。
"""

from __future__ import annotations

import contextlib
import math
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

_INSTALLED = False
# 辨識輸入寬度的下限（高固定 48），維持 rapidocr／PaddleOCR 的預設 320，不要降低：
# 降到 224 在調查頁上快 1.6 倍，但與 320 的輸出有 6 處差異（小數點、數字混淆、短框丟字），降到 160 以下更多
# （_shared-outputs/investigations/2026-10-22-ocr-slow-root-cause）。品質優先於這點速度，加速只走不改輸出的批次辨識。
_REC_MIN_WIDTH = 320
_REC_BATCH_NUM = 6
# 字表裡有、但臺灣不用的異體字。hanzidentifier 把它們判為繁體，簡體禁字擋不到，在解碼層一併禁用。
# 凈（淨）：PP-OCRv6 small 在數位 PDF 的乾淨渲染上把「淨」辨成「凈」17／36 次；禁用後 36／36 正確，其他框輸出不變。
_NON_TAIWAN_VARIANTS = "凈"
# 不含漢字的辨字結果，分數低於此值就丟棄。PP-OCRv6 small 會在真實掃描的裝訂線、空框幻覺出英數雜字
# （OMG、HPDU…，24 頁中 17 框，分數都在 0.59 以下）；數位 PDF 正解裡辨對的英數框分數最低 0.95。
# 含漢字的框不設門檻（理由見 _PpOcr.drop_score）。
_NON_HAN_MIN_SCORE = 0.6
_Loader = Callable[[], tuple[Any, Any]]


def is_probe(argv: list[str]) -> bool:
    return "/probe/" in " ".join(argv)


def layouts_rec(self, zm, drop=True):
    """把每頁的辨字框收成閱讀順序，不呼叫版面模型。"""
    pages = self.boxes
    if pages and isinstance(pages[0], dict):
        pages = [pages]
    flat: list[dict] = []
    for page_boxes in pages:
        for box in page_boxes:
            box["layout_type"] = "text"
            box["layoutno"] = "0"
            offset = self.page_cum_height[int(box["page_number"]) - 1]
            box["top"] += offset
            box["bottom"] += offset
            flat.append(box)
    self.boxes = flat
    self.page_layout = [[] for _ in getattr(self, "page_images", ())]


def table_transformer_job(self, zm, auto_rotate=True):
    """不呼叫表格結構辨識。"""
    self.tb_cpns = []


class _NoOnnx:
    def __init__(self, *_args, **_kwargs) -> None:
        return None

    def __call__(self, *_args, **_kwargs):
        raise RuntimeError("layout or table model must not run")


class _RapidDet:
    """rapidocr 的文字偵測，回傳形狀對齊 ``dt_polys``。"""

    def __init__(self, text_det: Any) -> None:
        self._text_det = text_det

    def predict(self, img):
        boxes = self._text_det(img).boxes
        return {"dt_polys": [] if boxes is None else boxes}


class _RapidRec:
    """rapidocr 的文字辨識，一次一批裁切圖（rapidocr 內部依寬度排序、同批補到最寬那張）。"""

    def __init__(self, text_rec: Any, rec_input: Any) -> None:
        self._text_rec = text_rec
        self._rec_input = rec_input

    def predict_batch(self, imgs: list) -> list[dict]:
        if not imgs:
            return []
        out = self._text_rec(self._rec_input(img=list(imgs)))
        if len(out.txts) != len(imgs):
            raise RuntimeError(f"recognition returned {len(out.txts)} results for {len(imgs)} crops")
        return [{"rec_text": text, "rec_score": float(score)} for text, score in zip(out.txts, out.scores, strict=True)]


def _onnx_threads() -> int:
    """ONNX Runtime 的執行緒數對齊容器的 CPU 配額。

    預設會開成主機核心數；cgroup 配額遠小於它時（staging 為 28 核主機、配額 5），執行緒被節流，
    同一頁辨字慢了約十倍。cgroup v2 的 ``cpu.max`` 是「配額 週期」或 ``max``。
    """
    cores = os.cpu_count() or 1
    with contextlib.suppress(OSError, ValueError):
        quota, period = Path("/sys/fs/cgroup/cpu.max").read_text().split()
        if quota != "max":
            cores = min(cores, math.ceil(int(quota) / int(period)))
    return max(cores, 1)


def _banned_char_indices(char_to_index: dict[str, int], chars_path: Path | None = None) -> list[int]:
    """字表中簡體專有字與非臺灣用字的索引。簡體清單缺失或沒有任何一個字在字表中就拋錯，不退回不受限的解碼。"""
    path = chars_path or Path(__file__).with_name("simplified_only_chars.txt")
    simplified = path.read_text(encoding="utf-8")
    indices = [char_to_index[c] for c in simplified if c in char_to_index]
    if not indices:
        raise RuntimeError(f"no simplified-only characters found in the recognition dictionary: {path}")
    return indices + [char_to_index[c] for c in _NON_TAIWAN_VARIANTS if c in char_to_index]


def _has_han(text: str) -> bool:
    return any("㐀" <= ch <= "鿿" or "豈" <= ch <= "﫿" for ch in text)


class _BanChars:
    """包住 CTC 解碼：取最大機率前，把被禁字的機率設為 0。其餘屬性轉給原解碼器。"""

    def __init__(self, inner: Any, indices: list[int]) -> None:
        self._inner = inner
        self._indices = indices

    def __getattr__(self, name: str):
        return getattr(self._inner, name)

    def __call__(self, preds, *args, **kwargs):
        preds = preds.copy()
        preds[:, :, self._indices] = 0.0
        return self._inner(preds, *args, **kwargs)


def _default_ppocr_engine():
    from rapidocr import ModelType, OCRVersion, RapidOCR
    from rapidocr.ch_ppocr_rec.typings import TextRecInput

    engine = RapidOCR(
        params={
            # 偵測沿用 PP-OCRv5 mobile（v6 偵測沒評估過）。rapidocr 3.10 的預設 model_type 是 v6 才有的 small，
            # v5 不明寫 mobile 會拋 Unsupported config。
            "Det.ocr_version": OCRVersion.PPOCRV5,
            "Det.model_type": ModelType.MOBILE,
            # 辨識 PP-OCRv6 small：比 v5 server 字元錯誤率低、快約 4 倍，頓號也辨得出來（量測見模組說明）。
            "Rec.ocr_version": OCRVersion.PPOCRV6,
            "Rec.model_type": ModelType.SMALL,
            "EngineConfig.onnxruntime.intra_op_num_threads": _onnx_threads(),
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        }
    )
    # rapidocr 3.10 起模型延遲到第一次辨字才建，建構完 text_det／text_rec 是 None，要自己載入。
    text_det = engine._load_det_model()
    text_rec = engine._load_rec_model()
    text_rec.rec_image_shape = [3, 48, _REC_MIN_WIDTH]
    text_rec.rec_batch_num = _REC_BATCH_NUM
    decoder = text_rec.postprocess_op
    text_rec.postprocess_op = _BanChars(decoder, _banned_char_indices(decoder.dict))
    return _RapidDet(text_det), _RapidRec(text_rec, TextRecInput)


def _mapping(item: Any) -> dict:
    if item is None:
        return {}
    if isinstance(item, dict):
        return item
    data = getattr(item, "json", None)
    if isinstance(data, dict):
        inner = data.get("res", data)
        if isinstance(inner, dict):
            return inner
    out: dict = {}
    for key in ("dt_polys", "rec_text", "rec_score", "rec_texts", "rec_scores"):
        if hasattr(item, key):
            out[key] = getattr(item, key)
            continue
        try:
            out[key] = item[key]
        except Exception:
            continue
    return out


def _unwrap(result: Any) -> dict:
    if result is None or isinstance(result, dict):
        return _mapping(result)
    if isinstance(result, (list, tuple)):
        if not result:
            return {}
        return _mapping(result[0])
    return _mapping(result)


def _rec_pair(result: Any) -> tuple[str, float]:
    item = _unwrap(result)
    if "rec_text" in item or "rec_score" in item:
        return str(item.get("rec_text") or ""), float(item.get("rec_score") or 0)
    texts = item.get("rec_texts") or []
    scores = item.get("rec_scores") or []
    if not texts:
        return "", 0.0
    score = float(scores[0]) if scores else 0.0
    return str(texts[0]), score


def _sorted_boxes(dt_boxes):
    boxes = list(dt_boxes)
    boxes.sort(key=lambda box: (float(box[0][1]), float(box[0][0])))
    for i in range(len(boxes) - 1):
        for j in range(i, -1, -1):
            same_line = abs(float(boxes[j + 1][0][1]) - float(boxes[j][0][1])) < 10
            further_left = float(boxes[j + 1][0][0]) < float(boxes[j][0][0])
            if same_line and further_left:
                boxes[j], boxes[j + 1] = boxes[j + 1], boxes[j]
            else:
                break
    return boxes


def _tolist(box):
    if hasattr(box, "tolist"):
        return box.tolist()
    return [[float(point[0]), float(point[1])] for point in box]


class _PpOcr:
    """PP-OCRv5 mobile 偵測、PP-OCRv6 small 辨識。不建立 DeepDOC 的 ``det.onnx``／``rec.onnx``。

    含漢字的結果分數門檻是 0，對齊官方 ``text_rec_score_thresh``；DeepDOC 的 0.5 會把繁體低分但辨對的字清掉。
    不含漢字的結果另有 ``_NON_HAN_MIN_SCORE``，擋掃描雜訊上的幻覺英數。
    """

    drop_score = 0.0
    engine_factory = None

    @classmethod
    def _keep(cls, text: str, score: float) -> bool:
        if score < cls.drop_score:
            return False
        return _has_han(text) or score >= _NON_HAN_MIN_SCORE

    def __init__(self, *_args, **_kwargs) -> None:
        self._det = None
        self._rec = None

    def _models(self):
        if self._det is None:
            factory = type(self).engine_factory or _default_ppocr_engine
            self._det, self._rec = factory()
        return self._det, self._rec

    def _recognize(self, img_list) -> list[tuple[str, float]]:
        if not img_list:
            return []
        _det, rec = self._models()
        return [_rec_pair(result) for result in rec.predict_batch(img_list)]

    def detect(self, img, device_id=None):
        if img is None:
            return None
        det, _rec = self._models()
        polys = _unwrap(det.predict(img)).get("dt_polys")
        if polys is None or len(polys) == 0:
            return []
        boxes = _sorted_boxes(polys)
        return [(box, ("", 0)) for box in boxes]

    def recognize(self, ori_im, box, device_id=None):
        crop = self.get_rotate_crop_image(ori_im, box)
        text, score = self._recognize([crop])[0]
        return text if self._keep(text, score) else ""

    def recognize_batch(self, img_list, device_id=None):
        return [text if self._keep(text, score) else "" for text, score in self._recognize(img_list)]

    def get_rotate_crop_image(self, img, points):
        import cv2
        import numpy as np

        points = np.array(points, dtype=np.float32)
        if len(points) != 4:
            raise ValueError("shape of points must be 4*2")
        width = int(
            max(
                np.linalg.norm(points[0] - points[1]),
                np.linalg.norm(points[2] - points[3]),
            )
        )
        height = int(
            max(
                np.linalg.norm(points[0] - points[3]),
                np.linalg.norm(points[1] - points[2]),
            )
        )
        width = max(width, 1)
        height = max(height, 1)
        standard = np.float32([[0, 0], [width, 0], [width, height], [0, height]])
        matrix = cv2.getPerspectiveTransform(points, standard)
        crop = cv2.warpPerspective(
            img,
            matrix,
            (width, height),
            borderMode=cv2.BORDER_REPLICATE,
            flags=cv2.INTER_CUBIC,
        )
        if crop.shape[0] * 1.0 / max(crop.shape[1], 1) < 1.5:
            return crop
        candidates = [crop, np.rot90(crop, k=3), np.rot90(crop, k=1)]
        scores = [score for _text, score in self._recognize(candidates)]
        return candidates[scores.index(max(scores))]

    def get_rotate_crop_images(self, img, boxes):
        """RAGFlow v0.27 起 ``pdf_parser`` 對文字層取不到字的框改呼叫這個複數版；逐框交給單數版，直條框照樣試三個方向。"""
        return [self.get_rotate_crop_image(img, points) for points in boxes]

    def __call__(self, img, device_id=0, cls=True):
        time_dict = {"det": 0, "rec": 0, "cls": 0, "all": 0}
        if img is None:
            return None, None, time_dict
        detected = self.detect(img, device_id)
        if not detected:
            return None, None, time_dict
        crops = [self.get_rotate_crop_image(img, box) for box, _ignored in detected]
        kept = []
        for (box, _ignored), (text, score) in zip(detected, self._recognize(crops)):
            if text and self._keep(text, score):
                kept.append((_tolist(box), (text, score)))
        return kept


def apply(vision: Any, parser: Any) -> None:
    """把 vision 與 pdf_parser 上的辨字換成 PP-OCRv5；版面與表格仍不載入模型。"""
    real_table = vision.TableStructureRecognizer

    class _NoTable(_NoOnnx):
        @staticmethod
        def is_caption(bx):
            return real_table.is_caption(bx)

    for module in (vision, parser):
        module.OCR = _PpOcr
        module.LayoutRecognizer = _NoOnnx
        module.AscendLayoutRecognizer = _NoOnnx
        module.TableStructureRecognizer = _NoTable
    parser.RAGFlowPdfParser._layouts_rec = layouts_rec
    parser.RAGFlowPdfParser._table_transformer_job = table_transformer_job


def install(argv: list[str], loader: _Loader) -> None:
    """探針行程不呼叫 ``loader``。``loader`` 由 worker 的 sitecustomize 提供，裡面才 import deepdoc。"""
    global _INSTALLED
    if _INSTALLED or is_probe(argv):
        return
    vision, parser = loader()
    apply(vision, parser)
    _INSTALLED = True
