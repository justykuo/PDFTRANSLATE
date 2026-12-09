"""離線測試：產生模擬掃描圖面 PDF（含旋轉、斜角、直書、黑體/明體/楷體、粗細、斜體、對齊），
以假 OCR/翻譯引擎驗證整個流程與排版還原（不需 API Key）。"""
import sys
from pathlib import Path

import pymupdf as fitz
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from jp2tw import pipeline  # noqa: E402
from jp2tw.glossary import load_glossary  # noqa: E402

OUT = Path(__file__).parent / "out"
OUT.mkdir(exist_ok=True)
DPI = 150
W, H = int(420 / 25.4 * DPI), int(297 / 25.4 * DPI)   # A3 橫式

# (文字, x, y, 字高px, dict of style/direction)
LABELS = [
    ("組立図", 1900, 1550, 64, dict(vertical=False, angle=0, style="sans", weight="bold", italic=False, align="center")),
    ("材質：SS400　表面処理：亜鉛めっき", 150, 120, 36, dict(vertical=False, angle=0, style="sans", weight="normal", italic=False, align="left")),
    ("注記：指示なき面取りはC0.5とする", 150, 200, 36, dict(vertical=False, angle=0, style="serif", weight="normal", italic=False, align="left")),
    ("重要警告：高温注意", 150, 280, 40, dict(vertical=False, angle=0, style="serif", weight="bold", italic=False, align="left")),
    ("手書き備考（楷書斜体）", 150, 360, 40, dict(vertical=False, angle=0, style="kai", weight="normal", italic=True, align="left")),
    ("細字メモ", 150, 440, 36, dict(vertical=False, angle=0, style="sans", weight="light", italic=False, align="left")),
    ("ボルト M10", 900, 700, 40, dict(vertical=False, angle=0, style="sans", weight="normal", italic=False, align="left")),
    ("溶接箇所", 1500, 400, 40, dict(vertical=False, angle=90, style="sans", weight="normal", italic=False, align="center")),
    ("断面図 A-A", 1700, 400, 40, dict(vertical=False, angle=-90, style="sans", weight="bold", italic=False, align="center")),
    ("斜め注記45度", 1050, 1150, 40, dict(vertical=False, angle=45, style="sans", weight="normal", italic=False, align="center")),
    ("傾斜文字", 1500, 1150, 40, dict(vertical=False, angle=-30, style="sans", weight="normal", italic=True, align="left")),
    ("縦書き注意", 2300, 300, 42, dict(vertical=True, angle=0, style="serif", weight="normal", italic=False, align="center")),
]

gloss_csv = OUT / "glossary.csv"
gloss_csv.write_text(
    "組立図,組裝圖\n材質,材質\n表面処理,表面處理\n亜鉛めっき,鍍鋅\nボルト,螺栓\n溶接箇所,焊接處\n面取り,倒角\n",
    encoding="utf-8",
)


def _draw_rotated(img: Image.Image, text: str, cx: int, cy: int, font, angle: int):
    tmp = Image.new("RGBA", (900, 200), (255, 255, 255, 0))
    td = ImageDraw.Draw(tmp)
    bb = td.textbbox((0, 0), text, font=font)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    td.text((-bb[0], -bb[1]), text, font=font, fill=(0, 0, 0, 255))
    cropped = tmp.crop((0, 0, tw + 2, th + 2))
    rot = cropped.rotate(angle, expand=True, resample=Image.BICUBIC)
    x0, y0 = cx - rot.width // 2, cy - rot.height // 2
    img.paste(rot, (x0, y0), rot)
    return (x0, y0, x0 + rot.width, y0 + rot.height)


def make_display_image():
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    d.rectangle([40, 40, W - 40, H - 40], outline="black", width=4)
    d.rectangle([1800, 1500, W - 40, H - 40], outline="black", width=3)
    d.line([300, 900, 1400, 900], fill="black", width=2)
    # 在 45 度文字旁畫一條平行的斜線，驗證方向性覆蓋框不會把旁邊的圖面線蓋掉
    d.line([920, 1340, 1260, 1000], fill=(0, 120, 220), width=3)
    truth = []
    for text, x, y, sz, meta in LABELS:
        font_file = r"C:\Windows\Fonts\msmincho.ttc" if meta["style"] == "serif" else r"C:\Windows\Fonts\msgothic.ttc"
        font = ImageFont.truetype(font_file, sz)
        if meta["vertical"]:
            yy = y
            for ch in text:
                d.text((x, yy), ch, font=font, fill="black")
                yy += sz
            box = (x, y, x + sz, yy)
        elif meta["angle"] != 0:
            box = _draw_rotated(img, text, x, y, font, meta["angle"])
        else:
            d.text((x, y), text, font=font, fill="black")
            box = d.textbbox((x, y), text, font=font)
        truth.append({"text": text, "box": box, **meta})
    return img, truth


class FakeEngine:
    def __init__(self, truth):
        self.truth = truth

    def ocr(self, image):
        sx, sy = image.size[0] / W, image.size[1] / H
        return [{
            **t,
            "box": (t["box"][0] * sx, t["box"][1] * sy, t["box"][2] * sx, t["box"][3] * sy),
        } for t in self.truth]

    def translate(self, texts, terms):
        d = {
            "注記：指示なき面取りはC0.5とする": "註：未標示之倒角為C0.5",
            "材質：SS400　表面処理：亜鉛めっき": "材質：SS400　表面處理：鍍鋅",
            "重要警告：高温注意": "重要警告：高溫注意",
            "手書き備考（楷書斜体）": "手寫備註（楷體斜體）",
            "細字メモ": "細字備忘",
            "ボルト M10": "螺栓 M10",
            "断面図 A-A": "剖面圖 A-A",
            "斜め注記45度": "斜角註記45度",
            "傾斜文字": "傾斜文字(斜體)",
            "縦書き注意": "直書注意",
        }
        return [d.get(t, t) for t in texts]


img, truth = make_display_image()
img.save(OUT / "display.png")
pw, ph = W * 72 / DPI, H * 72 / DPI
doc = fitz.open()
p1 = doc.new_page(width=pw, height=ph)
p1.insert_image(p1.rect, filename=str(OUT / "display.png"))
img.rotate(90, expand=True).save(OUT / "rot.png")
p2 = doc.new_page(width=ph, height=pw)
p2.insert_image(p2.rect, filename=str(OUT / "rot.png"))
p2.set_rotation(90)
src = OUT / "sample_scan.pdf"
doc.save(src)
doc.close()

cache_file = OUT / "sample_scan_繁中.ocr.json"
if cache_file.exists():
    cache_file.unlink()

gl = load_glossary([gloss_csv])
engine = FakeEngine(truth)
items = pipeline.run(str(src), gl, str(OUT / "sample_scan_繁中.pdf"), engine, dpi=DPI, tile_px=5000)

with fitz.open(OUT / "sample_scan_繁中.pdf") as d:
    for i, page in enumerate(d):
        page.get_pixmap(dpi=80).save(OUT / f"result_p{i + 1}.png")

# 校對表回讀 → apply（確認角度/字體/粗細/斜體/對齊完整保留）
items2 = pipeline.read_review(str(OUT / "sample_scan_繁中.review.xlsx"))
assert len(items2) == len(items)
for a, b in zip(items, items2):
    assert (a.angle, a.style, a.weight, a.italic, a.align, a.vertical) == (
        b.angle, b.style, b.weight, b.italic, b.align, b.vertical
    ), (a, b)
pipeline.render_pdf(str(src), items2, str(OUT / "apply_test.pdf"), None, print)
print("ALL OK")
