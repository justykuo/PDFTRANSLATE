"""Gemini API：圖面 OCR（含文字位置）與日→繁中翻譯。"""
from __future__ import annotations

import io
import json
import os
import re
import time

DEFAULT_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3-flash-preview")

OCR_PROMPT = """You are an OCR engine for scanned Japanese engineering drawings (機械/建築/電気 図面).
Find EVERY piece of text in this image that contains Japanese characters (hiragana, katakana or kanji),
including title-block fields, notes (注記), labels, leader callouts, table cells and stamps.

Rules:
- Return one item per visual text line / label. Do NOT merge separate labels or table cells.
- "text": transcribe exactly as printed (keep numbers, symbols and Latin letters that are part of the same line).
- "box_2d": tight bounding box [ymin, xmin, ymax, xmax], normalized to 0-1000 relative to this image.
- "direction": reading direction of the characters (choose carefully!):
  * "lr": normal horizontal text, reading left-to-right (→).
  * "bt": rotated 90° sideways, reading BOTTOM-TO-TOP (↑). First character is at the BOTTOM, last character at the TOP; character tops face LEFT (you tilt your head LEFT to read it). Most vertical labels in JIS engineering drawings are "bt".
  * "tb_rot": rotated 90° sideways, reading TOP-TO-BOTTOM (↓). First character is at the TOP, last character at the BOTTOM; character tops face RIGHT (you tilt your head RIGHT to read it).
  * "tb_upright": traditional Japanese vertical writing (縦書き). Each character is UPRIGHT (NOT sideways), stacked top-to-bottom.
  * "rl": rotated 180° upside-down, reading right-to-left (←).
  * "angled": diagonal/oblique text (not 0°/90°/180°); also set "angle".
- "angle": ONLY used when direction="angled" — degrees counter-clockwise from horizontal (-180 to 180; positive = tilted upward to the right e.g. 45, negative = tilted downward to the right e.g. -45). Set 0 otherwise.
- "style": typeface family — "sans" (Gothic / CAD stroke font, ゴシック体), "serif" (Mincho, 明朝体), or "kai" (Kai / handwritten / brush / stamp, 楷書体・手書き).
- "weight": stroke thickness — "light" (細字), "normal" (標準), or "bold" (太字).
- "italic": true if the characters are slanted/oblique (斜体), else false.
- "align": text alignment within its label/cell — "left", "center", or "right".
- Skip text that has no Japanese characters at all (pure dimensions, numbers, Latin codes).
- If there is no Japanese text, return [].
"""

OCR_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "text": {"type": "STRING"},
            "box_2d": {"type": "ARRAY", "items": {"type": "INTEGER"}},
            "direction": {"type": "STRING", "enum": ["lr", "bt", "tb_rot", "tb_upright", "rl", "angled"]},
            "angle": {"type": "INTEGER"},
            "style": {"type": "STRING", "enum": ["sans", "serif", "kai"]},
            "weight": {"type": "STRING", "enum": ["light", "normal", "bold"]},
            "italic": {"type": "BOOLEAN"},
            "align": {"type": "STRING", "enum": ["left", "center", "right"]},
        },
        "required": ["text", "box_2d", "direction"],
    },
}

ORIENT_PROMPT = """Each numbered cell in this image shows a zoomed-in crop of text from a Japanese engineering drawing.
For each cell id, determine the EXACT orientation of the characters in that crop:
- "bt": characters are rotated 90° sideways and read BOTTOM-TO-TOP (↑). First character is at the BOTTOM; the TOP of each character faces LEFT (tilt head LEFT to read).
- "tb_rot": characters are rotated 90° sideways and read TOP-TO-BOTTOM (↓). First character is at the TOP; the TOP of each character faces RIGHT (tilt head RIGHT to read).
- "tb_upright": traditional vertical Japanese (縦書き). Characters are UPRIGHT (NOT rotated sideways), stacked top-to-bottom.
- "lr": normal horizontal text (single or multi-line), characters are upright and read left-to-right.

Look closely at the character shapes (e.g. horizontal strokes of 漢/ー/一/二/口/日, or Latin letters/digits) to be 100% certain whether character tops face LEFT ("bt"), RIGHT ("tb_rot"), or UP ("tb_upright"/"lr").
Return one entry for every cell id shown.
"""

ORIENT_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "id": {"type": "INTEGER"},
            "direction": {"type": "STRING", "enum": ["bt", "tb_rot", "tb_upright", "lr"]},
        },
        "required": ["id", "direction"],
    },
}

TRANSLATE_PROMPT = """你是專業的日文→繁體中文（台灣用語）工程圖面翻譯員。
請把下列 JSON 陣列中每個 "ja" 翻譯成繁體中文，填入 "zh"。

規則：
1. 必須優先使用「指定術語」中的譯法，術語表的用詞不可更改。
2. 使用台灣慣用的工程/機械/建築術語與繁體字，不可出現簡體字或日文假名。
3. 數字、尺寸、單位、符號、零件編號、英文代號保持原樣。
4. 譯文要簡短（圖面空間有限），不要加入解釋、括號註記或引號。
5. 若原文已經是可直接使用的中文（純漢字且意思相同），可轉為繁體後原樣輸出。
6. 每個 id 都必須回傳。

指定術語（日文 → 繁體中文）：
{terms}

待翻譯：
{items}
"""

TRANSLATE_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {"id": {"type": "INTEGER"}, "zh": {"type": "STRING"}},
        "required": ["id", "zh"],
    },
}


def _parse_json(text: str):
    text = (text or "").strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1)
    return json.loads(text)


class GeminiEngine:
    def __init__(self, api_key: str | None = None, model: str | None = None, log=print,
                 max_retries: int = 8):
        from google import genai
        from google.genai import types
        api_key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not api_key:
            raise RuntimeError("未設定 Gemini API Key（請設定環境變數 GEMINI_API_KEY 或使用 --api-key）")
        try:
            self.client = genai.Client(api_key=api_key,
                                       http_options=types.HttpOptions(api_version="v1beta"))
        except Exception:
            self.client = genai.Client(api_key=api_key)
        self.types = types
        self.model = model or DEFAULT_MODEL
        self.log = log
        self.max_retries = max_retries
        self._backups = None

    # ------------------------------------------------------------ 模型
    def list_models(self) -> list[str]:
        names = []
        for m in self.client.models.list():
            actions = getattr(m, "supported_actions", None) or []
            if actions and "generateContent" not in actions:
                continue
            names.append(m.name.split("/")[-1])
        return names

    @staticmethod
    def rank_models(names: list[str]) -> list[str]:
        """可用模型排序：gemini flash、非 lite/tts/image/live 等特殊用途，新版優先，同版正式版優先。"""
        bad = ("lite", "tts", "image", "live", "audio", "embedding", "thinking", "exp", "robotics",
               "computer", "8b", "deep-research", "research", "genie", "nano", "banana", "veo", "learnlm")
        def ver(n):
            m = re.search(r"gemini-(\d+(?:\.\d+)?)", n)
            return float(m.group(1)) if m else 0
        ok = [n for n in names if n.startswith("gemini") and not any(b in n for b in bad)]
        key = lambda n: ("flash" in n, ver(n), "preview" not in n, "latest" not in n, -len(n))
        return sorted(ok, key=key, reverse=True)

    @classmethod
    def pick_model(cls, names: list[str]) -> str | None:
        ranked = cls.rank_models(names)
        return ranked[0] if ranked else None

    def _backup_models(self) -> list[str]:
        if self._backups is None:
            try:
                ranked = self.rank_models(self.list_models())
                self._backups = [m for m in ranked if m != self.model][:3]
            except Exception as e:  # noqa: BLE001
                self.log(f"    ! 無法取得模型清單：{e}")
                self._backups = []
        return self._backups

    def _fallback_model(self) -> bool:
        try:
            names = self.list_models()
        except Exception as e:  # noqa: BLE001
            self.log(f"    ! 無法取得模型清單：{e}")
            return False
        new = self.pick_model(names)
        if not new or new == self.model:
            self.log(f"    ! 找不到可替代的模型。可用模型：{', '.join(names[:30])}")
            return False
        self.log(f"    → 模型 {self.model} 無法使用，自動改用 {new}")
        self.model = new
        self._backups = None
        return True

    def _call(self, contents, schema, high_res: bool = False):
        """呼叫 Gemini。伺服器忙碌(503/429/500)時會輪流改用備援模型並逐步拉長等待。"""
        import random
        types = self.types
        cfg = dict(response_mime_type="application/json", response_schema=schema, temperature=0)
        if high_res:
            cfg["media_resolution"] = types.MediaResolution.MEDIA_RESOLUTION_HIGH
        last_err = None
        busy = 0
        model = self.model
        for attempt in range(self.max_retries):
            try:
                try:
                    config = types.GenerateContentConfig(**cfg)
                except Exception:
                    cfg.pop("media_resolution", None)
                    config = types.GenerateContentConfig(**cfg)
                resp = self.client.models.generate_content(model=model, contents=contents, config=config)
                return _parse_json(resp.text)
            except Exception as e:  # noqa: BLE001
                last_err = e
                msg = str(e)
                if "API_KEY_INVALID" in msg or "PERMISSION_DENIED" in msg or " 401" in msg or " 403" in msg:
                    raise RuntimeError(f"API Key 無效或沒有權限：{msg[:200]}") from e
                if ("404" in msg or "NOT_FOUND" in msg) and model == self.model:
                    if self._fallback_model():
                        model = self.model
                        continue
                    raise RuntimeError(f"模型 {self.model} 不存在或不支援：{msg[:200]}") from e
                is_busy = any(k in msg for k in ("503", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED",
                                                  "500", "INTERNAL", "overloaded", "high demand"))
                short = msg.replace("\n", " ")[:110]
                if is_busy:
                    busy += 1
                    pool = [self.model] + self._backup_models()
                    nxt = pool[busy % len(pool)]
                    if nxt != model:
                        self.log(f"    ! {model} 忙碌中（{short}），改用 {nxt} 重試")
                        model = nxt
                        time.sleep(2)
                        continue
                wait = min(60, 3 * 2 ** min(attempt, 5)) + random.uniform(0, 3)
                self.log(f"    ! Gemini 呼叫失敗（{type(e).__name__}: {short}），{wait:.0f}s 後重試（{attempt + 1}/{self.max_retries}）")
                time.sleep(wait)
        raise RuntimeError(f"Gemini 呼叫失敗（已重試 {self.max_retries} 次）：{str(last_err)[:200]}")

    # ------------------------------------------------------------ OCR
    def ocr(self, image) -> list[dict]:
        """image: PIL.Image。回傳 [{text, box:(x0,y0,x1,y1) 像素, vertical}]"""
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        part = self.types.Part.from_bytes(data=buf.getvalue(), mime_type="image/png")
        data = self._call([part, OCR_PROMPT], OCR_SCHEMA, high_res=True)
        w, h = image.size
        out = []
        for it in data or []:
            box = it.get("box_2d") or []
            text = str(it.get("text", "")).strip()
            if len(box) != 4 or not text:
                continue
            y0, x0, y1, x1 = [max(0, min(1000, int(v))) for v in box]
            if x1 <= x0 or y1 <= y0:
                continue
            direction = str(it.get("direction", "") or "").lower()
            vertical = False
            angle = 0
            if direction == "bt":
                angle = 90
            elif direction == "tb_rot":
                angle = -90
            elif direction == "tb_upright":
                vertical = True
            elif direction == "rl":
                angle = 180
            elif direction == "angled":
                angle = int(it.get("angle", 0) or 0)
                angle = ((angle + 180) % 360) - 180
                if abs(angle) <= 5:
                    angle = 0
                elif abs(angle - 90) <= 5:
                    angle = 90
                elif abs(angle + 90) <= 5:
                    angle = -90
                elif abs(abs(angle) - 180) <= 5:
                    angle = 180
            elif not direction:
                # 相容舊格式
                vertical = bool(it.get("vertical", False))
                angle = 0 if vertical else int(it.get("angle", 0) or 0)
            style = str(it.get("style", "sans") or "sans").lower()
            if style not in ("sans", "serif", "kai"):
                style = "sans"
            weight = str(it.get("weight", "normal") or "normal").lower()
            if weight not in ("light", "normal", "bold"):
                weight = "normal"
            align = str(it.get("align", "left") or "left").lower()
            if align not in ("left", "center", "right"):
                align = "left"
            out.append({
                "text": text,
                "box": (x0 * w / 1000, y0 * h / 1000, x1 * w / 1000, y1 * h / 1000),
                "vertical": vertical,
                "angle": angle,
                "style": style,
                "weight": weight,
                "italic": bool(it.get("italic", False)),
                "align": align,
            })
        return out

    def classify_orientations(self, sheet_image) -> dict[int, str]:
        """針對放大後的直向文字拼圖，確認每格是 bt(90°) / tb_rot(-90°) / tb_upright(直書) / lr。"""
        buf = io.BytesIO()
        sheet_image.save(buf, format="PNG")
        part = self.types.Part.from_bytes(data=buf.getvalue(), mime_type="image/png")
        data = self._call([part, ORIENT_PROMPT], ORIENT_SCHEMA, high_res=True)
        out: dict[int, str] = {}
        for d in data or []:
            if "id" in d and d.get("direction") in ("bt", "tb_rot", "tb_upright", "lr"):
                out[int(d["id"])] = d["direction"]
        return out

    # ------------------------------------------------------------ 翻譯
    def translate(self, texts: list[str], terms: list[tuple[str, str]]) -> list[str]:
        items = [{"id": i, "ja": t} for i, t in enumerate(texts)]
        term_txt = "\n".join(f"{ja} → {zh}" for ja, zh in terms) or "（無）"
        prompt = TRANSLATE_PROMPT.format(terms=term_txt, items=json.dumps(items, ensure_ascii=False, indent=0))
        data = self._call([prompt], TRANSLATE_SCHEMA)
        result = {int(d["id"]): str(d.get("zh", "")).strip() for d in data or [] if "id" in d}
        return [result.get(i, "") for i in range(len(texts))]
