"""中日對照詞彙表載入器。

支援格式：.xlsx / .xlsm / .xls / .csv / .tsv / .txt / .docx / .pdf
自動判斷哪一欄是日文、哪一欄是中文：
  1. 先看標題列關鍵字（日文/日本語/JP/JA ；中文/繁中/TW/ZH/CH）
  2. 若無標題，依「假名比例」判斷：假名較多的欄位視為日文
"""
from __future__ import annotations

import csv
import io
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

KANA_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF\u31F0-\u31FF\uFF66-\uFF9F]")
CJK_RE = re.compile(r"[\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF]")

JP_HEADER = ("日文", "日語", "日语", "日本語", "日本语", "japanese", "jp", "ja", "jpn", "原文")
ZH_HEADER = ("中文", "繁中", "繁體", "繁体", "華語", "chinese", "zh", "tw", "cht", "ch", "譯文", "译文", "翻譯", "翻译")

LINE_SEPARATORS = ["\t", "=>", "->", "→", "＝", "=", "|", "｜", ",", "，", "：", ":"]


def normalize(text: str) -> str:
    """NFKC 正規化並移除空白，用於比對。"""
    text = unicodedata.normalize("NFKC", str(text))
    return re.sub(r"\s+", "", text)


def has_japanese(text: str) -> bool:
    """含假名或漢字即視為可能需要翻譯的日文。"""
    return bool(KANA_RE.search(text) or CJK_RE.search(text))


@dataclass
class Glossary:
    entries: dict[str, str] = field(default_factory=dict)     # 正規化日文 -> 中文
    originals: dict[str, str] = field(default_factory=dict)   # 正規化日文 -> 原始日文
    _sorted_keys: list[str] | None = None

    def add(self, jp: str, zh: str) -> None:
        jp_s, zh_s = str(jp).strip(), str(zh).strip()
        if not jp_s or not zh_s:
            return
        key = normalize(jp_s)
        if not key:
            return
        self.entries[key] = zh_s
        self.originals[key] = jp_s
        self._sorted_keys = None

    def merge(self, other: "Glossary") -> None:
        for k, v in other.entries.items():
            self.entries[k] = v
            self.originals[k] = other.originals.get(k, k)
        self._sorted_keys = None

    def __len__(self) -> int:
        return len(self.entries)

    def lookup(self, text: str) -> str | None:
        return self.entries.get(normalize(text))

    def find_terms(self, text: str, limit: int = 50) -> list[tuple[str, str]]:
        """找出文字中出現的詞彙（長詞優先，避免短詞重複）。"""
        if self._sorted_keys is None:
            self._sorted_keys = sorted(self.entries, key=len, reverse=True)
        norm = normalize(text)
        found: list[tuple[str, str]] = []
        covered = [False] * len(norm)
        for key in self._sorted_keys:
            if len(key) > len(norm):
                continue
            start = norm.find(key)
            hit = False
            while start != -1:
                if not all(covered[start:start + len(key)]):
                    for i in range(start, start + len(key)):
                        covered[i] = True
                    hit = True
                start = norm.find(key, start + 1)
            if hit:
                found.append((self.originals[key], self.entries[key]))
                if len(found) >= limit:
                    break
        return found


# ---------------------------------------------------------------- 讀檔
def _read_text_file(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16", "cp950", "big5hkscs", "cp932", "gb18030"):
        try:
            text = raw.decode(enc)
            if enc == "utf-16" and not raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
                continue
            return text
        except (UnicodeDecodeError, UnicodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def _split_line(line: str) -> list[str]:
    for sep in LINE_SEPARATORS:
        if sep in line:
            parts = [p.strip() for p in line.split(sep)]
            parts = [p for p in parts if p]
            if len(parts) >= 2:
                return parts
    parts = re.split(r"\s{2,}", line.strip())
    if len(parts) >= 2:
        return parts
    return [line.strip()]


def _rows_from_text(text: str, delimited: bool) -> list[list[str]]:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if delimited:
        sample = "\n".join(lines[:50])
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters="\t,;|")
            return [r for r in csv.reader(io.StringIO("\n".join(lines)), dialect)]
        except csv.Error:
            pass
    return [_split_line(ln) for ln in lines]


def _rows_from_xlsx(path: Path) -> list[list[list[str]]]:
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    sheets = []
    for ws in wb.worksheets:
        rows = []
        for row in ws.iter_rows(values_only=True):
            cells = ["" if c is None else str(c) for c in row]
            if any(c.strip() for c in cells):
                rows.append(cells)
        sheets.append(rows)
    wb.close()
    return sheets


def _rows_from_xls(path: Path) -> list[list[list[str]]]:
    import xlrd
    book = xlrd.open_workbook(str(path))
    sheets = []
    for sh in book.sheets():
        rows = []
        for r in range(sh.nrows):
            cells = [str(c.value) if c.value is not None else "" for c in sh.row(r)]
            if any(c.strip() for c in cells):
                rows.append(cells)
        sheets.append(rows)
    return sheets


def _rows_from_docx(path: Path) -> list[list[list[str]]]:
    import docx
    doc = docx.Document(str(path))
    groups = []
    for table in doc.tables:
        rows = [[cell.text.strip() for cell in row.cells] for row in table.rows]
        groups.append([r for r in rows if any(r)])
    para_text = "\n".join(p.text for p in doc.paragraphs)
    if para_text.strip():
        groups.append(_rows_from_text(para_text, delimited=False))
    return groups


def _rows_from_pdf(path: Path) -> list[list[list[str]]]:
    import pymupdf as fitz
    groups = []
    with fitz.open(str(path)) as doc:
        for page in doc:
            try:
                for tab in page.find_tables().tables:
                    rows = [[(c or "").strip() for c in r] for r in tab.extract()]
                    groups.append([r for r in rows if any(r)])
            except Exception:
                pass
            groups.append(_rows_from_text(page.get_text(), delimited=False))
    return groups


# ---------------------------------------------------------------- 欄位判斷
def _match_header(cell: str, keys: tuple[str, ...]) -> bool:
    c = normalize(cell).lower()
    if not c or len(c) > 12:
        return False
    return any(k == c or (len(k) > 1 and k in c) for k in keys)


def _detect_columns(rows: list[list[str]]) -> tuple[int, int, int] | None:
    """回傳 (日文欄, 中文欄, 資料起始列)。"""
    rows = [r for r in rows if len([c for c in r if str(c).strip()]) >= 2]
    if not rows:
        return None
    # 1) 標題列
    for hi, row in enumerate(rows[:5]):
        jp_col = next((i for i, c in enumerate(row) if _match_header(c, JP_HEADER)), None)
        zh_col = next((i for i, c in enumerate(row) if i != jp_col and _match_header(c, ZH_HEADER)), None)
        if jp_col is not None and zh_col is not None:
            return jp_col, zh_col, hi + 1
    # 2) 依假名比例
    ncols = max(len(r) for r in rows)
    kana_score, cjk_count = [0.0] * ncols, [0] * ncols
    for r in rows[:500]:
        for i, c in enumerate(r):
            c = str(c)
            if not c.strip():
                continue
            if CJK_RE.search(c) or KANA_RE.search(c):
                cjk_count[i] += 1
            if KANA_RE.search(c):
                kana_score[i] += 1
    text_cols = [i for i in range(ncols) if cjk_count[i] > 0]
    if len(text_cols) < 2:
        return None
    jp_col = max(text_cols, key=lambda i: (kana_score[i], -i))
    rest = [i for i in text_cols if i != jp_col]
    zh_col = min(rest, key=lambda i: (kana_score[i], abs(i - jp_col)))
    if kana_score[jp_col] == kana_score[zh_col]:
        jp_col, zh_col = sorted((jp_col, zh_col))   # 無法判斷時，預設左日右中
    return jp_col, zh_col, 0


def _add_rows(gloss: Glossary, rows: list[list[str]], log) -> None:
    det = _detect_columns(rows)
    if det is None:
        return
    jp_col, zh_col, start = det
    n = 0
    for r in rows[start:]:
        if len(r) > max(jp_col, zh_col):
            jp, zh = str(r[jp_col]).strip(), str(r[zh_col]).strip()
            if jp and zh:
                gloss.add(jp, zh)
                n += 1
    log(f"  ‧ 讀入 {n} 筆（日文欄 {jp_col + 1}，中文欄 {zh_col + 1}）")


def load_glossary(paths, log=print) -> Glossary:
    """載入一或多個對照檔。"""
    if isinstance(paths, (str, Path)):
        paths = [paths]
    gloss = Glossary()
    for p in paths:
        path = Path(p)
        if not path.exists():
            raise FileNotFoundError(f"找不到對照檔：{path}")
        log(f"載入對照檔：{path.name}")
        ext = path.suffix.lower()
        if ext in (".xlsx", ".xlsm"):
            groups = _rows_from_xlsx(path)
        elif ext == ".xls":
            groups = _rows_from_xls(path)
        elif ext == ".docx":
            groups = _rows_from_docx(path)
        elif ext == ".pdf":
            groups = _rows_from_pdf(path)
        elif ext in (".csv", ".tsv"):
            groups = [_rows_from_text(_read_text_file(path), delimited=True)]
        else:
            groups = [_rows_from_text(_read_text_file(path), delimited=False)]
        for rows in groups:
            _add_rows(gloss, rows, log)
    log(f"對照詞彙合計 {len(gloss)} 筆")
    return gloss
