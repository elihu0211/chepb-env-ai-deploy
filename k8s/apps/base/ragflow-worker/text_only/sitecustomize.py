"""Worker 行程啟動時把辨字換成 rapidocr（PP-OCRv5 偵測＋PP-OCRv6 辨識），版面與表格模型不載入。探針 argv 含 /probe/，不會 import deepdoc。"""

import sys

import chepb_text_only_pdf


def _load():
    import deepdoc.parser.pdf_parser as parser
    import deepdoc.vision as vision

    return vision, parser


chepb_text_only_pdf.install(sys.argv, _load)
