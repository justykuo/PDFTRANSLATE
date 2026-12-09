"""簡易視窗介面：python -m jp2tw.gui"""
from __future__ import annotations

import os
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from . import pipeline
from .glossary import Glossary, load_glossary

GLOSS_TYPES = [("對照檔", "*.xlsx *.xlsm *.xls *.csv *.tsv *.txt *.docx *.pdf"), ("所有檔案", "*.*")]


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("PDF 圖面 日文 → 繁體中文")
        self.geometry("820x600")
        self.q: queue.Queue = queue.Queue()
        self.v_pdf = tk.StringVar()
        self.v_gloss = tk.StringVar()
        self.v_out = tk.StringVar()
        self.v_review = tk.StringVar()
        self.v_key = tk.StringVar(value=os.environ.get("GEMINI_API_KEY", ""))
        self.v_model = tk.StringVar(value=os.environ.get("GEMINI_MODEL", "gemini-3-flash-preview"))
        self.v_dpi = tk.IntVar(value=200)
        self.v_tile = tk.IntVar(value=1600)
        self.v_pages = tk.StringVar()

        f = ttk.Frame(self, padding=10)
        f.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)
        r = 0

        def row(label, var, cmd=None, show=None):
            nonlocal r
            ttk.Label(f, text=label).grid(row=r, column=0, sticky="w", pady=3)
            ttk.Entry(f, textvariable=var, show=show).grid(row=r, column=1, sticky="ew", padx=5)
            if cmd:
                ttk.Button(f, text="瀏覽…", command=cmd).grid(row=r, column=2)
            r += 1

        row("PDF 圖面", self.v_pdf, self.pick_pdf)
        row("中日對照檔（可多個，以 ; 分隔）", self.v_gloss, self.pick_gloss)
        row("輸出 PDF", self.v_out, self.pick_out)
        row("校對 Excel（重新套用用）", self.v_review, self.pick_review)
        row("Gemini API Key", self.v_key, show="*")
        ttk.Label(f, text="模型").grid(row=r, column=0, sticky="w", pady=3)
        self.cb_model = ttk.Combobox(f, textvariable=self.v_model)
        self.cb_model.grid(row=r, column=1, sticky="ew", padx=5)
        ttk.Button(f, text="查詢可用模型", command=self.load_models).grid(row=r, column=2)
        r += 1

        opt = ttk.Frame(f)
        opt.grid(row=r, column=0, columnspan=3, sticky="w", pady=5)
        ttk.Label(opt, text="DPI").pack(side="left")
        ttk.Spinbox(opt, from_=100, to=400, increment=50, textvariable=self.v_dpi, width=6).pack(side="left", padx=5)
        ttk.Label(opt, text="切塊像素").pack(side="left")
        ttk.Spinbox(opt, from_=800, to=3000, increment=200, textvariable=self.v_tile, width=6).pack(side="left", padx=5)
        ttk.Label(opt, text="頁碼(空白=全部)").pack(side="left")
        ttk.Entry(opt, textvariable=self.v_pages, width=12).pack(side="left", padx=5)
        r += 1

        btns = ttk.Frame(f)
        btns.grid(row=r, column=0, columnspan=3, sticky="w", pady=5)
        self.b_run = ttk.Button(btns, text="① 辨識＋翻譯＋輸出", command=self.start_translate)
        self.b_run.pack(side="left", padx=3)
        self.b_apply = ttk.Button(btns, text="② 依校對 Excel 重新輸出（不呼叫 API）", command=self.start_apply)
        self.b_apply.pack(side="left", padx=3)
        r += 1

        self.log_box = ScrolledText(f, height=20, font=("Consolas", 10))
        self.log_box.grid(row=r, column=0, columnspan=3, sticky="nsew")
        f.rowconfigure(r, weight=1)
        self.after(100, self.poll)

    # ---------------------------------------------------------------- pickers
    def pick_pdf(self):
        p = filedialog.askopenfilename(filetypes=[("PDF", "*.pdf")])
        if p:
            self.v_pdf.set(p)
            stem = Path(p)
            self.v_out.set(str(stem.with_name(stem.stem + "_繁中.pdf")))
            self.v_review.set(str(stem.with_name(stem.stem + "_繁中.review.xlsx")))

    def pick_gloss(self):
        ps = filedialog.askopenfilenames(filetypes=GLOSS_TYPES)
        if ps:
            self.v_gloss.set(";".join(ps))

    def pick_out(self):
        p = filedialog.asksaveasfilename(defaultextension=".pdf", filetypes=[("PDF", "*.pdf")])
        if p:
            self.v_out.set(p)
            self.v_review.set(str(Path(p).with_suffix(".review.xlsx")))

    def pick_review(self):
        p = filedialog.askopenfilename(filetypes=[("Excel", "*.xlsx")])
        if p:
            self.v_review.set(p)

    # ---------------------------------------------------------------- run
    def log(self, msg):
        self.q.put(str(msg))

    def poll(self):
        while not self.q.empty():
            msg = self.q.get()
            if msg == "__DONE__":
                self.b_run.state(["!disabled"])
                self.b_apply.state(["!disabled"])
                continue
            self.log_box.insert("end", msg + "\n")
            self.log_box.see("end")
        self.after(100, self.poll)

    def _gloss(self) -> Glossary:
        files = [s.strip() for s in self.v_gloss.get().split(";") if s.strip()]
        return load_glossary(files, log=self.log) if files else Glossary()

    def _thread(self, fn):
        self.b_run.state(["disabled"])
        self.b_apply.state(["disabled"])

        def wrap():
            try:
                fn()
                self.log("✔ 完成")
            except Exception as e:  # noqa: BLE001
                self.log(f"✘ 錯誤：{e}")
            finally:
                self.q.put("__DONE__")
        threading.Thread(target=wrap, daemon=True).start()

    def load_models(self):
        def job():
            from .gemini import GeminiEngine
            eng = GeminiEngine(api_key=self.v_key.get().strip() or None, log=self.log)
            names = eng.list_models()
            best = eng.pick_model(names)
            self.after(0, lambda: self.cb_model.configure(values=names))
            if best:
                self.after(0, lambda: self.v_model.set(best))
            self.log(f"可用模型：{', '.join(names)}")
            self.log(f"建議使用：{best}")
        self._thread(job)

    def start_translate(self):
        if not self.v_pdf.get() or not self.v_out.get():
            messagebox.showwarning("提示", "請選擇 PDF 與輸出路徑")
            return

        def job():
            from .gemini import GeminiEngine
            engine = GeminiEngine(api_key=self.v_key.get().strip() or None,
                                  model=self.v_model.get().strip() or None, log=self.log)
            pipeline.run(self.v_pdf.get(), self._gloss(), self.v_out.get(), engine,
                         dpi=self.v_dpi.get(), tile_px=self.v_tile.get(),
                         pages=self.v_pages.get() or None,
                         review_path=self.v_review.get() or None, log=self.log)
        self._thread(job)

    def start_apply(self):
        if not (self.v_pdf.get() and self.v_review.get() and self.v_out.get()):
            messagebox.showwarning("提示", "請選擇 PDF、校對 Excel 與輸出路徑")
            return

        def job():
            items = pipeline.read_review(self.v_review.get())
            gl = self._gloss()
            for it in items:
                hit = gl.lookup(it.text)
                if hit is not None:
                    it.translation, it.source, it.apply = hit, "對照表", True
            pipeline.render_pdf(self.v_pdf.get(), items, self.v_out.get(),
                                None, self.log)
        self._thread(job)


def main():
    App().mainloop()


if __name__ == "__main__":
    main()
