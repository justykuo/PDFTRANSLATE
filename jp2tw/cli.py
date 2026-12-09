"""命令列介面。

  python -m jp2tw translate 圖面.pdf -g 對照表.xlsx [-o 輸出.pdf]
  python -m jp2tw apply     圖面.pdf 輸出.review.xlsx [-o 輸出.pdf] [-g 新對照表.xlsx]
  python -m jp2tw glossary  對照表.xlsx            # 檢查對照表是否讀取正確
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import pipeline
from .glossary import Glossary, load_glossary


def _default_out(pdf: str) -> str:
    p = Path(pdf)
    return str(p.with_name(p.stem + "_繁中.pdf"))


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(prog="jp2tw", description="PDF 圖面日文 → 繁體中文（參考中日對照檔）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    t = sub.add_parser("translate", help="OCR + 翻譯 + 輸出 PDF 與校對表")
    t.add_argument("pdf")
    t.add_argument("-g", "--glossary", nargs="*", default=[], help="中日對照檔（可多個）")
    t.add_argument("-o", "--output")
    t.add_argument("--review", help="校對 Excel 路徑（預設：輸出檔名.review.xlsx）")
    t.add_argument("--pages", help="頁碼，如 1,3-5")
    t.add_argument("--dpi", type=int, default=200, help="OCR 掃描解析度（預設 200）")
    t.add_argument("--tile", type=int, default=1600, help="OCR 切塊像素邊長（預設 1600，文字越小可調越小）")
    t.add_argument("--model", default=None, help="Gemini 模型（預設 gemini-3-flash-preview，或環境變數 GEMINI_MODEL）")
    t.add_argument("--api-key", default=None)
    t.add_argument("--font", default=None, help="中文字型檔（預設微軟正黑體）")
    t.add_argument("--pad", type=float, default=1.0, help="白底覆蓋框外擴點數")

    a = sub.add_parser("apply", help="依（修改後的）校對 Excel 重新產生 PDF，不呼叫 API")
    a.add_argument("pdf")
    a.add_argument("review")
    a.add_argument("-o", "--output")
    a.add_argument("-g", "--glossary", nargs="*", default=[], help="以新對照表覆寫命中的譯文")
    a.add_argument("--font", default=None)
    a.add_argument("--pad", type=float, default=1.0)

    g = sub.add_parser("glossary", help="檢查對照檔讀取結果")
    g.add_argument("files", nargs="+")
    g.add_argument("-n", type=int, default=20, help="顯示前 n 筆")

    args = ap.parse_args(argv)

    if args.cmd == "glossary":
        gl = load_glossary(args.files)
        for i, (k, v) in enumerate(gl.entries.items()):
            if i >= args.n:
                break
            print(f"  {gl.originals[k]}  →  {v}")
        return 0

    gloss = load_glossary(args.glossary) if args.glossary else Glossary()

    if args.cmd == "translate":
        from .gemini import GeminiEngine
        engine = GeminiEngine(api_key=args.api_key, model=args.model)
        print(f"Gemini 模型：{engine.model}")
        pipeline.run(args.pdf, gloss, args.output or _default_out(args.pdf), engine,
                     dpi=args.dpi, tile_px=args.tile, pages=args.pages, font=args.font,
                     review_path=args.review, pad=args.pad)
        return 0

    if args.cmd == "apply":
        items = pipeline.read_review(args.review)
        if len(gloss):
            n = 0
            for it in items:
                hit = gloss.lookup(it.text)
                if hit is not None and hit != it.translation:
                    it.translation, it.source, it.apply = hit, "對照表", True
                    n += 1
            print(f"依新對照表更新 {n} 筆譯文")
        pipeline.render_pdf(args.pdf, items, args.output or _default_out(args.pdf),
                            args.font, print, pad=args.pad)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
