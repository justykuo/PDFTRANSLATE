"""主流程：PDF → 影像 → OCR → 翻譯（對照表優先）→ 覆蓋改寫 PDF，並輸出校對用 Excel。"""
from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, asdict, field
from pathlib import Path

import pymupdf as fitz
import numpy as np
from PIL import Image

from .glossary import Glossary, KANA_RE, has_japanese, normalize

FONT_FAMILIES = {
    ("sans", "normal"): [
        r"C:\Windows\Fonts\msjh.ttc",      # 微軟正黑體
        r"C:\Windows\Fonts\msjh.ttf",
        "/System/Library/Fonts/PingFang.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    ],
    ("sans", "bold"): [
        r"C:\Windows\Fonts\msjhbd.ttc",    # 微軟正黑體 粗體
        r"C:\Windows\Fonts\msjhbd.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    ],
    ("sans", "light"): [
        r"C:\Windows\Fonts\msjhl.ttc",     # 微軟正黑體 細體
        r"C:\Windows\Fonts\msjhl.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Light.ttc",
    ],
    ("serif", "normal"): [
        r"C:\Windows\Fonts\mingliu.ttc",   # 細明體
        r"C:\Windows\Fonts\mingliub.ttc",
        "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
    ],
    ("serif", "bold"): [
        "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc",
    ],
    ("kai", "normal"): [
        r"C:\Windows\Fonts\kaiu.ttf",      # 標楷體
    ],
}

FONT_CANDIDATES = (
    FONT_FAMILIES[("sans", "normal")]
    + FONT_FAMILIES[("serif", "normal")]
    + FONT_FAMILIES[("kai", "normal")]
)


@dataclass
class TextItem:
    page: int                      # 1-based
    text: str                      # 日文原文
    box: tuple                     # (x0, y0, x1, y1) 以 PDF 點為單位（顯示方向座標）
    vertical: bool = False         # 傳統直書（縦書き）
    angle: int = 0                 # 旋轉角度（逆時針，-180~180；0=水平、90=下往上、-90=上往下）
    style: str = "sans"            # 字體：sans(黑體) / serif(明體) / kai(楷體)
    weight: str = "normal"         # 粗細：light / normal / bold
    italic: bool = False           # 斜體
    align: str = "left"            # 對齊：left / center / right
    bg: str = "#FFFFFF"            # 覆蓋底色
    fg: str = "#000000"            # 文字顏色
    translation: str = ""
    source: str = ""               # 對照表 / Gemini / 部分對照 / 略過 / 未翻譯
    apply: bool = True


# ====================================================================== OCR
def _tile_grid(length: int, tile: int, overlap: int) -> list[tuple[int, int, int, int]]:
    """回傳 [(start, end, core_start, core_end)]。"""
    if length <= tile:
        return [(0, length, 0, length)]
    n = math.ceil((length - overlap) / (tile - overlap))
    starts = [round(i * (length - tile) / (n - 1)) for i in range(n)]
    spans = [(s, s + tile) for s in starts]
    res = []
    for i, (s, e) in enumerate(spans):
        cs = 0 if i == 0 else (s + spans[i - 1][1]) / 2
        ce = length if i == n - 1 else (spans[i + 1][0] + e) / 2
        res.append((s, e, cs, ce))
    return res


def _iou(a, b) -> float:
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    if inter == 0:
        return 0.0
    area = lambda r: (r[2] - r[0]) * (r[3] - r[1])
    return inter / min(area(a), area(b))


def _to_hex(rgb) -> str:
    return "#%02X%02X%02X" % tuple(int(max(0, min(255, v))) for v in rgb[:3])


def _estimate_colors(arr: np.ndarray, box) -> tuple[str, str]:
    """以框四周像素中位數估計底色；框內最暗 5% 估計字色。"""
    h, w = arr.shape[:2]
    x0, y0, x1, y1 = [int(round(v)) for v in box]
    x0, y0, x1, y1 = max(0, x0 - 2), max(0, y0 - 2), min(w, x1 + 2), min(h, y1 + 2)
    if x1 - x0 < 2 or y1 - y0 < 2:
        return "#FFFFFF", "#000000"
    region = arr[y0:y1, x0:x1].reshape(-1, 3)
    border = np.concatenate([arr[y0, x0:x1], arr[y1 - 1, x0:x1], arr[y0:y1, x0], arr[y0:y1, x1 - 1]])
    bg = np.median(border, axis=0)
    lum = region.mean(axis=1)
    k = max(1, len(lum) // 20)
    dark = region[np.argsort(lum)[:k]]
    fg = np.median(dark, axis=0)
    if bg.mean() - fg.mean() < 60:          # 對比太低，退回黑字
        fg = np.array([0, 0, 0])
    if bg.mean() > 225:                     # 接近白色就直接用白色
        bg = np.array([255, 255, 255])
    if fg.mean() < 90 and np.ptp(fg) < 40:  # 偏灰黑一律用純黑
        fg = np.array([0, 0, 0])
    return _to_hex(bg), _to_hex(fg)


def _verify_vertical_items(engine, img: Image.Image, kept: list[dict], log) -> None:
    """針對高大於寬或判為 90°/直書的文字框，放大拼成對照圖做一次精確方向確認。"""
    cands = []
    for idx, it in enumerate(kept):
        if not has_japanese(it["text"]):
            continue
        x0, y0, x1, y1 = it["box"]
        bw, bh = max(1.0, x1 - x0), max(1.0, y1 - y0)
        is_tall = bh > bw * 1.35 and len(it["text"].strip()) >= 2
        is_vert = bool(it.get("vertical")) or abs(int(it.get("angle", 0) or 0)) == 90
        if is_tall or is_vert:
            cands.append(idx)
    if not cands:
        return

    if hasattr(engine, "classify_orientations"):
        from PIL import ImageDraw, ImageFont
        W, H = img.size
        try:
            lbl_font = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", 22)
        except Exception:
            lbl_font = ImageFont.load_default()
        batch_size = 16
        fixed = 0
        for b in range(0, len(cands), batch_size):
            batch = cands[b:b + batch_size]
            crops = []
            for idx in batch:
                x0, y0, x1, y1 = kept[idx]["box"]
                pad = 6
                cx0, cy0 = max(0, int(x0) - pad), max(0, int(y0) - pad)
                cx1, cy1 = min(W, int(x1) + pad), min(H, int(y1) + pad)
                crop = img.crop((cx0, cy0, cx1, cy1))
                cw, ch = max(1, crop.width), max(1, crop.height)
                # 放大使字形清晰可辨，但限制單格最大尺寸
                scale = min(3.0, max(1.0, 90.0 / min(cw, ch)), 460.0 / max(cw, ch))
                if scale > 1.05:
                    crop = crop.resize((max(1, int(cw * scale)), max(1, int(ch * scale))), Image.BICUBIC)
                crops.append(crop)
            cols = min(8, len(crops))
            rows = math.ceil(len(crops) / cols)
            cell_w = max(max(c.width for c in crops) + 24, 110)
            cell_h = max(c.height for c in crops) + 44
            sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), "white")
            draw = ImageDraw.Draw(sheet)
            for i, crop in enumerate(crops):
                r, c = divmod(i, cols)
                ox, oy = c * cell_w, r * cell_h
                draw.rectangle([ox, oy, ox + cell_w - 1, oy + cell_h - 1], outline=(180, 180, 180), width=1)
                draw.text((ox + 8, oy + 4), f"#{i}", fill=(200, 0, 0), font=lbl_font)
                px = ox + (cell_w - crop.width) // 2
                py = oy + 32 + (cell_h - 36 - crop.height) // 2
                sheet.paste(crop, (px, py))
            try:
                log(f"    方向複檢（{len(batch)} 處直向文字）")
                res = engine.classify_orientations(sheet)
                for i, idx in enumerate(batch):
                    d = res.get(i)
                    if not d:
                        continue
                    it = kept[idx]
                    old = (it.get("vertical", False), int(it.get("angle", 0) or 0))
                    if d == "bt":
                        it["vertical"], it["angle"] = False, 90
                    elif d == "tb_rot":
                        it["vertical"], it["angle"] = False, -90
                    elif d == "tb_upright":
                        it["vertical"], it["angle"] = True, 0
                    elif d == "lr":
                        it["vertical"], it["angle"] = False, 0
                    if (it["vertical"], it["angle"]) != old:
                        fixed += 1
            except Exception as e:  # noqa: BLE001
                log(f"    ! 方向複檢略過（{str(e)[:100]}）")
        if fixed:
            log(f"    → 修正 {fixed} 處直向/90° 文字方向")
        return

    # 無方向複檢能力時（例如離線測試），以幾何比例作保底
    for idx in cands:
        it = kept[idx]
        x0, y0, x1, y1 = it["box"]
        bw, bh = max(1.0, x1 - x0), max(1.0, y1 - y0)
        if not it.get("vertical") and int(it.get("angle", 0) or 0) == 0:
            if bh > bw * 1.6 and bh / bw >= len(it["text"].strip()) * 0.55:
                it["angle"] = 90


def ocr_page(engine, page: fitz.Page, dpi: int, tile_px: int, log) -> list[TextItem]:
    zoom = dpi / 72
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    arr = np.asarray(img)
    W, H = img.size
    overlap = max(200, int(tile_px * 0.18))
    xs, ys = _tile_grid(W, tile_px, overlap), _tile_grid(H, tile_px, overlap)
    raw: list[dict] = []
    total = len(xs) * len(ys)
    k = 0
    for (ty0, ty1, cy0, cy1) in ys:
        for (tx0, tx1, cx0, cx1) in xs:
            k += 1
            log(f"    OCR 區塊 {k}/{total}")
            tile = img.crop((tx0, ty0, tx1, ty1))
            for it in engine.ocr(tile):
                bx0, by0, bx1, by1 = it["box"]
                box = (bx0 + tx0, by0 + ty0, bx1 + tx0, by1 + ty0)
                cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
                if cx0 <= cx < cx1 and cy0 <= cy < cy1:
                    raw.append({**it, "box": box})
    # 去除重複
    kept: list[dict] = []
    for it in raw:
        dup = next((o for o in kept if _iou(o["box"], it["box"]) > 0.6
                    and (normalize(o["text"]) in normalize(it["text"]) or normalize(it["text"]) in normalize(o["text"]))), None)
        if dup is None:
            kept.append(it)
        elif len(it["text"]) > len(dup["text"]):
            kept[kept.index(dup)] = it
    _verify_vertical_items(engine, img, kept, log)
    items = []
    for it in kept:
        if not has_japanese(it["text"]):
            continue
        bg, fg = _estimate_colors(arr, it["box"])
        box_pt = tuple(round(v / zoom, 2) for v in it["box"])
        items.append(TextItem(
            page=page.number + 1, text=it["text"], box=box_pt,
            vertical=it.get("vertical", False),
            angle=int(it.get("angle", 0) or 0),
            style=it.get("style", "sans"),
            weight=it.get("weight", "normal"),
            italic=bool(it.get("italic", False)),
            align=it.get("align", "left"),
            bg=bg, fg=fg,
        ))
    items.sort(key=lambda t: (t.box[1], t.box[0]))
    return items


# ====================================================================== 翻譯
def _partial_substitute(text: str, gloss: Glossary) -> str:
    out = unicodedata_nfkc(text)
    for ja, zh in gloss.find_terms(text, limit=200):
        out = out.replace(unicodedata_nfkc(ja), zh)
    return out


def unicodedata_nfkc(s: str) -> str:
    import unicodedata
    return unicodedata.normalize("NFKC", s)


def translate_items(items: list[TextItem], gloss: Glossary, engine, log, batch_size: int = 30) -> None:
    pending: dict[str, list[TextItem]] = {}
    for it in items:
        if not has_japanese(it.text):
            it.source, it.translation, it.apply = "略過", it.text, False
            continue
        hit = gloss.lookup(it.text)
        if hit is not None:
            it.translation, it.source = hit, "對照表"
            continue
        pending.setdefault(normalize(it.text), []).append(it)

    log(f"對照表直接命中 {sum(1 for i in items if i.source == '對照表')} 筆，需 AI 翻譯 {len(pending)} 種字串")
    keys = list(pending)
    for b in range(0, len(keys), batch_size):
        batch_keys = keys[b:b + batch_size]
        texts = [pending[k][0].text for k in batch_keys]
        if engine is None:
            results = [_partial_substitute(t, gloss) for t in texts]
            src = "部分對照"
        else:
            terms: dict[str, str] = {}
            for t in texts:
                for ja, zh in gloss.find_terms(t):
                    terms[ja] = zh
            log(f"  Gemini 翻譯 {b + 1}-{b + len(texts)} / {len(keys)}（引用術語 {len(terms)} 筆）")
            try:
                results = engine.translate(texts, list(terms.items())[:400])
                src = "Gemini"
            except Exception as e:  # noqa: BLE001
                log(f"  ! 此批翻譯失敗（{str(e)[:120]}），先以對照表部分替換，標為「未翻譯」")
                results = [_partial_substitute(t, gloss) for t in texts]
                src = "未翻譯"
        for k, zh in zip(batch_keys, results):
            for it in pending[k]:
                it.translation = zh
                it.source = src if zh and not KANA_RE.search(zh) else "未翻譯"
                if not zh or it.source == "未翻譯":
                    it.apply = False

    for it in items:
        if it.apply and normalize(it.translation) == normalize(it.text):
            it.apply = False   # 譯文與原文相同時保留原圖，不覆蓋


# ====================================================================== 輸出 PDF
def find_font(user_font: str | None = None) -> str | None:
    for p in ([user_font] if user_font else []) + FONT_CANDIDATES:
        if p and os.path.exists(p):
            return p
    return None


def resolve_fonts(user_font: str | None = None) -> dict[tuple[str, str], str]:
    """回傳各 (style, weight) 對應的字型檔路徑。若使用者指定 --font，一律使用該字型。"""
    if user_font and os.path.exists(user_font):
        return {("sans", "normal"): user_font}
    found: dict[tuple[str, str], str] = {}
    for key, paths in FONT_FAMILIES.items():
        for p in paths:
            if os.path.exists(p):
                found[key] = p
                break
    return found


def _hex_rgb(h: str) -> tuple[float, float, float]:
    h = (h or "#000000").lstrip("#")
    try:
        return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    except ValueError:
        return (0, 0, 0)


def _oriented_box(box: tuple, angle: int, orig_text: str) -> tuple[float, float, float, float]:
    """依軸對齊框與旋轉角度（逆時針度數），推算中心點與沿字方向的 (cx, cy, L, T)。"""
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    W, H = max(1.0, x1 - x0), max(1.0, y1 - y0)
    a = angle % 180
    if a == 0:
        return cx, cy, W, H
    if a == 90:
        return cx, cy, H, W
    rad = math.radians(a)
    c, s = abs(math.cos(rad)), abs(math.sin(rad))
    denom = c * c - s * s
    L = T = 0.0
    if abs(denom) > 0.25:
        L = (W * c - H * s) / denom
        T = (H * c - W * s) / denom
    if L <= 0 or T <= 0 or T > L * 1.5:
        total = (W + H) / (c + s)
        aspect = max(1.2, len(orig_text.strip()) * 0.95)
        T = max(4.0, min(min(W, H) * 0.85, total / (1.0 + aspect)))
        L = max(T, total - T)
    return cx, cy, L, T


def _split_balanced(text: str, n: int) -> list[str]:
    """將文字平均切成 n 行（盡量不切斷英數字詞）。"""
    if n <= 1:
        return [text]
    tokens, buf = [], ""
    for ch in text:
        if ch.isascii() and ch.isalnum() or ch in ".-/φΦ±°":
            buf += ch
        else:
            if buf:
                tokens.append(buf)
                buf = ""
            tokens.append(ch)
    if buf:
        tokens.append(buf)
    total = sum(len(t) for t in tokens)
    target = total / n
    lines, cur = [], ""
    for t in tokens:
        if cur and len(cur) + len(t) / 2 > target * (len(lines) + 1) - sum(len(l) for l in lines) and len(lines) < n - 1:
            lines.append(cur)
            cur = ""
        cur += t
    lines.append(cur)
    lines = [l.strip() for l in lines if l.strip()]
    return lines or [text]


class Renderer:
    def __init__(self, font_path: str | None = None, min_font: float = 2.0, pad: float = 1.0):
        self.font_map = resolve_fonts(font_path)
        self._fonts: dict[str, fitz.Font] = {}
        self._fallback_font = fitz.Font("cjk")
        self.min_font = min_font
        self.pad = pad

    def _pick_font(self, style: str, weight: str) -> tuple[str, str | None, fitz.Font, bool]:
        """回傳 (fontname, fontfile, Font, synth_bold)。"""
        s = style if style in ("sans", "serif", "kai") else "sans"
        w = weight if weight in ("light", "normal", "bold") else "normal"
        synth_bold = False
        path = self.font_map.get((s, w))
        if not path and w == "bold":
            path = self.font_map.get((s, "normal")) or self.font_map.get(("sans", "bold")) or self.font_map.get(("sans", "normal"))
            # 若沒找到該字體專屬粗體檔，改以描邊模擬粗體
            if path != self.font_map.get((s, "bold")) and path != self.font_map.get(("sans", "bold")):
                synth_bold = True
        if not path and w == "light":
            path = self.font_map.get((s, "normal")) or self.font_map.get(("sans", "light")) or self.font_map.get(("sans", "normal"))
        if not path:
            path = self.font_map.get((s, "normal")) or self.font_map.get(("sans", "normal"))
        if not path:
            return "china-t", None, self._fallback_font, (w == "bold")
        key = f"TC_{s}_{w}" if (s, w) in self.font_map else f"TC_{abs(hash(path)) % 100000}"
        if key not in self._fonts:
            self._fonts[key] = fitz.Font(fontfile=path)
        return key, path, self._fonts[key], synth_bold

    def _fit_horizontal(self, font: fitz.Font, text: str, w: float, h: float):
        best = (0, [text])
        max_lines = max(1, min(6, len(text)))
        for n in range(1, max_lines + 1):
            lines = _split_balanced(text, n)
            widest = max(font.text_length(l, fontsize=1) for l in lines) or 1
            fs = min(h / (len(lines) * 1.15), w * 0.98 / widest)
            if fs > best[0] * 1.08:    # 只有明顯變大才換行
                best = (fs, lines)
        return best

    def _fit_vertical(self, text: str, w: float, h: float):
        best = (0, [text])
        for n in range(1, max(1, min(4, len(text))) + 1):
            cols = _split_balanced(text, n)
            longest = max(len(c) for c in cols)
            fs = min(w / (len(cols) * 1.1), h / (longest * 1.02))
            if fs > best[0] * 1.08:
                best = (fs, cols)
        return best

    def _text_morph(self, pt: fitz.Point, rot: int, angle: int, italic: bool):
        if angle == 0 and not italic:
            return None
        if italic:
            shear = fitz.Matrix(1, 0, 0.22, 1, 0, 0)
            m = fitz.Matrix(-rot) * shear * fitz.Matrix(angle + rot)
        else:
            m = fitz.Matrix(angle)
        return (pt, m)

    def draw(self, page: fitz.Page, item: TextItem, registered: set[str]) -> None:
        fontname, fontpath, font, synth_bold = self._pick_font(item.style, item.weight)
        if fontpath and fontname not in registered:
            page.insert_font(fontname=fontname, fontfile=fontpath)
            registered.add(fontname)

        x0, y0, x1, y1 = item.box
        derot = page.derotation_matrix
        bg_rgb = _hex_rgb(item.bg)
        angle = 0 if item.vertical else int(item.angle or 0)

        if item.vertical or angle % 90 == 0:
            cover = fitz.Rect(x0 - self.pad, y0 - self.pad, x1 + self.pad, y1 + self.pad)
            page.draw_rect(cover * derot, color=None, fill=bg_rgb, overlay=True, width=0)
        else:
            cx, cy, L, T = _oriented_box(item.box, angle, item.text)
            rad = math.radians(angle)
            ux, uy = math.cos(rad), -math.sin(rad)
            vx, vy = math.sin(rad), math.cos(rad)
            hl, ht = L / 2 + self.pad, T / 2 + self.pad
            pts = [
                fitz.Point(cx + s1 * hl * ux + s2 * ht * vx, cy + s1 * hl * uy + s2 * ht * vy) * derot
                for s1, s2 in ((-1, -1), (1, -1), (1, 1), (-1, 1))
            ]
            page.draw_polyline(pts, color=None, fill=bg_rgb, closePath=True, overlay=True, width=0)

        text = item.translation.strip()
        if not text:
            return

        color = _hex_rgb(item.fg)
        rot = page.rotation
        asc = font.ascender if font.ascender else 0.88
        desc = font.descender if font.descender else -0.12
        extra = dict(fill=color, render_mode=2, border_width=0.035) if synth_bold else dict(render_mode=0)

        if item.vertical and len(text) > 1:
            w, h = x1 - x0, y1 - y0
            fs, cols = self._fit_vertical(text, w, h)
            fs = max(fs, self.min_font)
            col_w = fs * 1.1
            total_w = col_w * len(cols)
            right = x1 - (w - total_w) / 2
            for ci, col in enumerate(cols):
                cx = right - col_w * (ci + 0.5)
                y = y0 + (h - len(col) * fs * 1.02) / 2
                for ch in col:
                    cw = font.text_length(ch, fontsize=fs)
                    pt = fitz.Point(cx - cw / 2, y + fs * (asc / (asc - desc))) * derot
                    morph = self._text_morph(pt, rot, 0, item.italic)
                    page.insert_text(pt, ch, fontname=fontname, fontsize=fs,
                                     color=color, rotate=rot, morph=morph, overlay=True, **extra)
                    y += fs * 1.02
            return

        cx, cy, L, T = _oriented_box(item.box, angle, item.text)
        rad = math.radians(angle)
        ux, uy = math.cos(rad), -math.sin(rad)
        vx, vy = math.sin(rad), math.cos(rad)

        fs, lines = self._fit_horizontal(font, text, L, T)
        fs = max(fs, self.min_font)
        line_h = fs * 1.15
        top_lv = -(line_h * len(lines)) / 2
        for li, line in enumerate(lines):
            lw = font.text_length(line, fontsize=fs)
            if item.align == "center":
                start_lu = -lw / 2
            elif item.align == "right":
                start_lu = L / 2 - lw
            else:
                start_lu = -L / 2
            lv = top_lv + line_h * li + (line_h - fs) / 2 + fs * (asc / (asc - desc))
            disp_pt = fitz.Point(cx + start_lu * ux + lv * vx, cy + start_lu * uy + lv * vy)
            pt = disp_pt * derot
            morph = self._text_morph(pt, rot, angle, item.italic)
            page.insert_text(pt, line, fontname=fontname, fontsize=fs,
                             color=color, rotate=rot, morph=morph, overlay=True, **extra)


def render_pdf(src_pdf: str, items: list[TextItem], out_pdf: str, font_path: str | None, log,
               pad: float = 1.0) -> int:
    renderer = Renderer(font_path, pad=pad)
    doc = fitz.open(src_pdf)
    by_page: dict[int, list[TextItem]] = {}
    for it in items:
        if it.apply and it.translation.strip():
            by_page.setdefault(it.page, []).append(it)
    n = 0
    for pno, page_items in sorted(by_page.items()):
        if pno < 1 or pno > len(doc):
            continue
        page = doc[pno - 1]
        page.clean_contents()
        registered: set[str] = set()
        for it in page_items:
            renderer.draw(page, it, registered)
            n += 1
    doc.save(out_pdf, garbage=3, deflate=True)
    doc.close()
    log(f"已寫入 {n} 處譯文 → {out_pdf}")
    return n


# ====================================================================== 校對 Excel
REVIEW_HEADERS = [
    "頁", "日文原文", "繁中譯文", "來源", "套用(Y/N)", "直書",
    "角度", "字體", "粗細", "斜體", "對齊",
    "x0", "y0", "x1", "y1", "底色", "字色",
]

_STYLE_ALIAS = {"黑體": "sans", "黑体": "sans", "明體": "serif", "明体": "serif", "楷體": "kai", "楷体": "kai"}
_WEIGHT_ALIAS = {"細": "light", "细": "light", "標準": "normal", "标准": "normal", "粗": "bold"}
_ALIGN_ALIAS = {"左": "left", "中": "center", "置中": "center", "右": "right"}


def write_review(items: list[TextItem], path: str, gloss: Glossary | None = None) -> None:
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "譯文校對"
    ws.append(REVIEW_HEADERS)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="305496")
    fills = {"Gemini": "FFF2CC", "部分對照": "FCE4D6", "未翻譯": "F8CBAD", "略過": "EDEDED"}
    for it in items:
        ws.append([
            it.page, it.text, it.translation, it.source, "Y" if it.apply else "N",
            "Y" if it.vertical else "N", it.angle, it.style, it.weight,
            "Y" if it.italic else "N", it.align,
            *it.box, it.bg, it.fg,
        ])
        color = fills.get(it.source)
        if color:
            for c in ws[ws.max_row][:5]:
                c.fill = PatternFill("solid", fgColor=color)
    for col, width in zip("ABCDEFGHIJKLMNOPQ", [5, 40, 40, 10, 9, 6, 6, 8, 8, 6, 8, 8, 8, 8, 8, 9, 9]):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "B2"
    for row in ws.iter_rows(min_row=2, max_col=3):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")

    # 新詞清單：AI 翻譯的詞，方便補進對照表
    ws2 = wb.create_sheet("新詞(可加入對照表)")
    ws2.append(["日文", "中文", "出現次數"])
    counts: dict[str, list] = {}
    for it in items:
        if it.source in ("Gemini", "部分對照", "未翻譯"):
            counts.setdefault(it.text, [it.translation, 0])[1] += 1
    for ja, (zh, cnt) in sorted(counts.items(), key=lambda x: -x[1][1]):
        ws2.append([ja, zh, cnt])
    ws2.column_dimensions["A"].width = 40
    ws2.column_dimensions["B"].width = 40
    wb.save(path)


def read_review(path: str) -> list[TextItem]:
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb["譯文校對"] if "譯文校對" in wb.sheetnames else wb.worksheets[0]
    rows = list(ws.iter_rows(values_only=True))
    header = [str(h or "").strip() for h in rows[0]]
    idx = {h: header.index(h) for h in REVIEW_HEADERS if h in header}
    items = []
    for r in rows[1:]:
        if r is None or r[idx["頁"]] in (None, ""):
            continue
        g = lambda k, d="": (r[idx[k]] if k in idx and r[idx[k]] is not None else d)
        st = str(g("字體", "sans")).strip().lower()
        st = _STYLE_ALIAS.get(st, st)
        wt = str(g("粗細", "normal")).strip().lower()
        wt = _WEIGHT_ALIAS.get(wt, wt)
        al = str(g("對齊", "left")).strip().lower()
        al = _ALIGN_ALIAS.get(al, al)
        items.append(TextItem(
            page=int(g("頁")), text=str(g("日文原文")), translation=str(g("繁中譯文")),
            source=str(g("來源")), apply=str(g("套用(Y/N)", "Y")).strip().upper() != "N",
            vertical=str(g("直書", "N")).strip().upper() == "Y",
            angle=int(float(g("角度", 0) or 0)),
            style=st if st in ("sans", "serif", "kai") else "sans",
            weight=wt if wt in ("light", "normal", "bold") else "normal",
            italic=str(g("斜體", "N")).strip().upper() == "Y",
            align=al if al in ("left", "center", "right") else "left",
            box=(float(g("x0")), float(g("y0")), float(g("x1")), float(g("y1"))),
            bg=str(g("底色", "#FFFFFF")), fg=str(g("字色", "#000000")),
        ))
    return items


# ====================================================================== 一鍵流程
def parse_pages(spec: str | None, n: int) -> list[int]:
    if not spec:
        return list(range(1, n + 1))
    pages = set()
    for part in spec.replace("，", ",").split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-")
            pages.update(range(int(a), int(b) + 1))
        elif part:
            pages.add(int(part))
    return sorted(p for p in pages if 1 <= p <= n)


def run(pdf: str, glossary: Glossary, out_pdf: str, engine, *, dpi: int = 200, tile_px: int = 1600,
        pages: str | None = None, font: str | None = None, review_path: str | None = None,
        pad: float = 1.0, log=print) -> list[TextItem]:
    fmap = resolve_fonts(font)
    if font:
        log(f"使用指定字型：{font}")
    elif fmap:
        desc = ", ".join(f"{s}/{w}={Path(p).name}" for (s, w), p in sorted(fmap.items()))
        log(f"字型對應：{desc}")
    else:
        log("使用字型：內建 CJK 字型")
    doc = fitz.open(pdf)
    page_list = parse_pages(pages, len(doc))
    # OCR 暫存：每辨識完一頁就存檔，中斷後重跑會跳過已完成的頁
    cache_path = Path(out_pdf).with_suffix(".ocr.json")
    sig = {"v": 3, "pdf": os.path.abspath(pdf), "size": os.path.getsize(pdf), "dpi": dpi, "tile": tile_px}
    cache: dict = {"sig": sig, "pages": {}}
    if cache_path.exists():
        try:
            old = json.loads(cache_path.read_text(encoding="utf-8"))
            if old.get("sig") == sig:
                cache = old
                log(f"讀入 OCR 暫存（已完成 {len(cache['pages'])} 頁）：{cache_path.name}")
        except Exception:  # noqa: BLE001
            pass
    items: list[TextItem] = []
    failed: list[int] = []
    for pno in page_list:
        key = str(pno)
        if key in cache["pages"]:
            found = [TextItem(**{**d, "box": tuple(d["box"])}) for d in cache["pages"][key]]
            log(f"第 {pno}/{len(doc)} 頁：使用暫存（{len(found)} 段）")
        else:
            log(f"第 {pno}/{len(doc)} 頁：辨識文字中…")
            try:
                found = ocr_page(engine, doc[pno - 1], dpi, tile_px, log)
            except Exception as e:  # noqa: BLE001
                log(f"  ! 第 {pno} 頁辨識失敗，先跳過（{str(e)[:120]}）")
                failed.append(pno)
                continue
            cache["pages"][key] = [asdict(t) for t in found]
            cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
            log(f"  找到 {len(found)} 段日文")
        items.extend(found)
    doc.close()
    if failed:
        log(f"※ 辨識失敗的頁：{', '.join(map(str, failed))}。稍後再執行一次即可只補跑這些頁。")
    translate_items(items, glossary, engine, log)
    review_path = review_path or str(Path(out_pdf).with_suffix(".review.xlsx"))
    write_review(items, review_path, glossary)
    log(f"校對表 → {review_path}")
    render_pdf(pdf, items, out_pdf, font, log, pad=pad)
    return items
