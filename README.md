# PDF 圖面 日文 → 繁體中文 翻譯工具（jp2tw）

用你的**中日對照檔**作為指定術語，把掃描版 PDF 圖面裡的日文改成繁體中文。原本的日文會用跟底色相同的色塊蓋掉，再把中文寫在原來的位置，所以版面不會跑掉。

## 運作流程

```
PDF ──► 每頁轉成影像（預設 200 DPI，大圖會自動切塊）
     ──► Gemini 辨識日文、文字位置、方向（水平／旋轉任意角度／直書）與字型樣態（黑體／明體／楷體、粗細、斜體、對齊）
     ──► 先查對照表（完全相符就直接用）
         查不到的交給 Gemini 翻譯（只把出現過的對照表術語附上，要求它照用）
     ──► 依原文字方向以貼合色塊蓋掉原文（斜向文字只蓋斜條，不遮到旁邊線條），再依原方向與字型樣態寫入中文
     ──► 輸出：翻好的 PDF ＋ 校對用 Excel
```

## 安裝

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
$env:GEMINI_API_KEY = "你的金鑰"     # 到 https://aistudio.google.com/apikey 申請
```

## 使用方式

### 視窗介面
```powershell
.\.venv\Scripts\python -m jp2tw.gui      # 或直接點兩下 run_gui.bat
```

### 命令列
```powershell
# ① 辨識、翻譯、輸出（會呼叫 API）
.\.venv\Scripts\python -m jp2tw translate 圖面.pdf -g 對照表.xlsx 補充詞彙.csv

# ② 改好校對 Excel 以後重新輸出（不會呼叫 API，也不花費用）
.\.venv\Scripts\python -m jp2tw apply 圖面.pdf 圖面_繁中.review.xlsx -g 對照表.xlsx

# 檢查對照檔有沒有正確讀進來
.\.venv\Scripts\python -m jp2tw glossary 對照表.xlsx
```

`translate` 常用參數：

| 參數 | 說明 |
|---|---|
| `-o` | 輸出 PDF 的路徑（預設是 `原檔名_繁中.pdf`） |
| `--pages 1,3-5` | 只處理指定的頁碼 |
| `--dpi 200` | 掃描解析度。字很小可以調到 300 |
| `--tile 1600` | 切塊大小（像素）。字很小時調小，例如 1200，辨識會比較準，但呼叫次數會變多 |
| `--model` | Gemini 模型（預設 `gemini-3-flash-preview`，也可以用環境變數 `GEMINI_MODEL` 指定） |
| `--font` | 中文字型檔，例如 `C:\Windows\Fonts\kaiu.ttf` |
| `--pad 1.0` | 覆蓋色塊往外多蓋幾點 |

## 對照檔格式

| 格式 | 說明 |
|---|---|
| `.xlsx` `.xlsm` `.xls` | 讀所有工作表 |
| `.csv` `.tsv` `.txt` | 編碼（UTF-8／Big5／Shift-JIS）和分隔符號（Tab、`,`、`=`、`→`、`|`、`:`）都會自動判斷 |
| `.docx` | 讀表格，也讀「日文=中文」這種格式的段落 |
| `.pdf` | 讀文字型 PDF 裡的表格或文字 |

**欄位判斷方式**：先找標題列（日文／日本語／JP 和 中文／繁中／TW…），找不到就看哪一欄假名比較多，那一欄當日文。所以中文欄放左邊或右邊都可以，有沒有標題列也沒關係。

## 校對 Excel（`*.review.xlsx`）

- **譯文校對**工作表：每段文字一列，包含頁碼、原文、譯文、來源、是否套用、直書、**角度、字體、粗細、斜體、對齊**、座標和顏色。
  - 來源用顏色標示：白色是對照表、黃色是 Gemini、紅色是未翻譯。
  - 可以直接改「繁中譯文」；「套用」填 N 就保留原文；角度、字體（`sans`/`serif`/`kai` 或 黑體/明體/楷體）、粗細（`light`/`normal`/`bold` 或 細/標準/粗）、斜體、對齊、座標都可以手動微調，改完按 `apply` 重新輸出即可。
- **新詞**工作表：列出 AI 翻譯的字串，確認沒問題後可以複製回你的對照表，下次就會直接命中。

## 注意事項

- 覆蓋是加一層色塊在上面，原本掃描影像裡的日文像素其實還在（看不到而已）。
- 辨識和位置準不準，要看掃描品質和字的大小。字太小或框偏掉時，請調整 `--dpi` 和 `--tile`，或直接在校對表修改座標後用 `apply` 重新輸出。
- 離線測試（用假引擎跑，不需要 API 金鑰）：`python tests\offline_test.py`、`python tests\glossary_test.py`
