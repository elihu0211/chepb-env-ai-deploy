# Gotenberg 與公文字型（標楷體）

[← 文件索引](README.md)

類型：說明（含驗證指令）。適用：staging、prod 的 `chepb-gotenberg`。

## 為什麼

報告匯出的 Word／ODF 依公文體例指定標楷體（Word 端 `DFKai-SB`、ODF 端「標楷體」），但檔內只有字型名稱，不嵌字型檔。PDF 由同一份檔案經 Gotenberg（LibreOffice）轉出，轉出時用的是**容器自己的字型**；官方映像沒有標楷體，LibreOffice 找不到字型時不報錯，直接換成黑體，PDF 的版面與字形就不符公文。

## 怎麼做

`chepb-gotenberg` 跑自建的衍生映像：官方 Gotenberg 加上全字庫正楷體（family 名 `TW-Kai`，含 Ext-B、Ext-G 補罕用字），並用 fontconfig 別名把「標楷體」「DFKai-SB」導向它。轉出的 PDF 內嵌的是 TW-Kai 子集。

- 映像由程式碼庫建置（`gotenberg/`，tag 為 `gt-<16 位內容雜湊>`）；本庫的 `images:` 與 Image Updater 照其他自建映像處理。字型檔存在程式碼庫的 Generic Package Registry，以 sha256 釘版，建置不連外部主機；pod 也不下載任何東西（沒有 egress，字型隨映像）。
- 別名只作用於上述兩個名稱，其他字型的比對與備援不變：Noto CJK 仍是缺字型時的中文備援。TW-Kai 的版本號遠大於 Noto，fontconfig 在同分時以版本號較大者勝，不處理它會成為所有缺字型文件的備援，所以映像在掃描時把它的 `fontversion` 設為 0。
- 後端以 `REPORT_PDF_REQUIRED_FONTS`（預設 `TW-Kai`）檢查 PDF 真的內嵌了該字型，缺了回 `fonts_unavailable`，不輸出換字的 PDF。

## 授權

全字庫字型（數位發展部，資料集 <https://data.gov.tw/dataset/5961>）是二選一的單一授權：「政府資料開放授權條款－第 1 版」或「SIL Open Font License 1.1（OFL-1.1）」，不得同時兼具。本專案**選 OFL-1.1**：

- OFL-1.1 前言與條件 2 明文允許字型隨軟體打包、嵌入與再散布，條件是**每份副本附著作權聲明與授權全文**。映像把兩者放在 `/usr/local/share/fonts/chepb-tw-kai/OFL-1.1.txt`，字型檔本身的 name 表（nameID 0）也帶著原始著作權聲明。
- 嵌入 PDF 不受 OFL 約束：OFL 前言「requirement for fonts to remain under this license does not apply to any document created using the fonts」，官方 FAQ 1.12 明答可以嵌入文件（全部或子集）。匯出的公文不需要註記字型來源。
- 字型未修改；著作權聲明沒有宣告 Reserved Font Name。
- 若改選政府資料開放授權條款，須在使用字型的產品「明確標示出處」，且「未盡顯名標示義務者，視為自始未取得授權」；義務較重，所以不選。

## 驗證

字型在容器內解析（`fc-match` 的名稱語法把 `-` 當字級分隔，所以 `DFKai-SB`、`TW-Kai` 要寫成 `DFKai\-SB`、`TW\-Kai`）：

```bash
kubectl --context <ctx> -n <ns> exec deploy/chepb-gotenberg -- sh -c \
  "fc-match -f '%{file}\n' '標楷體'; fc-match -f '%{file}\n' 'DFKai\-SB'"
# 兩行都應是 /usr/local/share/fonts/chepb-tw-kai/TW-Kai.ttf
```

端到端（`port-forward` 後；樣本含標楷體的 docx 或 odt）：

```bash
curl -s -o out.pdf -F files=@sample.docx -F pdfa=PDF/A-2b http://localhost:3000/forms/libreoffice/convert
pdffonts out.pdf      # 應見 TW-Kai-98_1（emb=yes）；不應只有 Noto
```

## 更新字型或底圖

- 字型：在程式碼庫改 `gotenberg/build.env` 的 sha256（先用 `gotenberg/upload-asset.sh` 上傳新 tar）。內容雜湊變了，tag 就變，staging 自動上線，prod 走 `promote-prod`。
- Gotenberg 底圖：由程式碼庫的 Renovate 追 `gotenberg/Dockerfile` 的 digest；升底圖後重跑上面的驗證，並確認其他字型的轉出結果未變。
- 回退：prod 用 `rollback-prod`（見 [promote-prod.md](promote-prod.md)）；staging 把 `images:` 的 `gotenberg` 改回上一個 `gt-*` tag。
