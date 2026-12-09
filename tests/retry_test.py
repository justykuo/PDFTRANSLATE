import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
time.sleep = lambda s: None
from google.genai import types
from jp2tw.gemini import GeminiEngine as G


class R:
    text = '[{"id":0,"zh":"螺栓"}]'


class X:
    def __init__(self, n):
        self.name = "models/" + n
        self.supported_actions = ["generateContent"]


class M:
    def __init__(self):
        self.calls = []

    def generate_content(self, model, contents, config):
        self.calls.append(model)
        if model == "gemini-3.8-flash":
            raise Exception("503 UNAVAILABLE This model is currently experiencing high demand")
        return R()

    def list(self):
        return [X(n) for n in ["gemini-3.8-flash", "gemini-3.5-flash", "gemini-2.5-flash",
                               "gemini-3.8-flash-lite", "deep-research-max-preview-04-2026", "genie-4"]]


class C:
    models = M()


e = G.__new__(G)
e.types, e.client, e.model, e.log, e.max_retries, e._backups = types, C(), "gemini-3.8-flash", print, 8, None
assert e.translate(["ボルト"], []) == ["螺栓"]
print("calls:", C.models.calls)
print("rank:", G.rank_models([x.name.split("/")[-1] for x in C.models.list()]))
print("retry OK")
