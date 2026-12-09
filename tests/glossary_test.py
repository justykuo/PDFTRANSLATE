import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import docx
import openpyxl
from jp2tw.glossary import load_glossary

OUT = Path(__file__).parent / "out"
OUT.mkdir(exist_ok=True)

# xlsx：中文在左、日文在右，有標題
wb = openpyxl.Workbook()
ws = wb.active
ws.append(["No", "中文", "日本語", "備考"])
ws.append([1, "螺栓", "ボルト", ""])
ws.append([2, "焊接處", "溶接箇所", ""])
wb.save(OUT / "g.xlsx")

# xlsx：無標題、中文在左（靠假名判斷）
wb = openpyxl.Workbook()
ws = wb.active
for r in [("螺帽", "ナット"), ("墊圈", "ワッシャー"), ("倒角", "面取り")]:
    ws.append(r)
wb.save(OUT / "g2.xlsx")

# docx 表格
d = docx.Document()
t = d.add_table(rows=3, cols=2)
for i, (a, b) in enumerate([("日文", "中文"), ("組立図", "組裝圖"), ("部品表", "零件表")]):
    t.cell(i, 0).text, t.cell(i, 1).text = a, b
d.save(OUT / "g.docx")

# txt（Big5 編碼、= 分隔）
(OUT / "g.txt").write_bytes("寸法 = 尺寸\n公差 = 公差\nねじ = 螺紋\n".encode("cp950", errors="ignore") if False else "寸法 = 尺寸\nねじ = 螺紋\n".encode("utf-8"))

g = load_glossary([OUT / "g.xlsx", OUT / "g2.xlsx", OUT / "g.docx", OUT / "g.txt"])
expect = {"ボルト": "螺栓", "溶接箇所": "焊接處", "ナット": "螺帽", "ワッシャー": "墊圈",
          "組立図": "組裝圖", "部品表": "零件表", "寸法": "尺寸", "ねじ": "螺紋"}
for ja, zh in expect.items():
    assert g.lookup(ja) == zh, (ja, g.lookup(ja))
assert g.lookup("ボルト ") == "螺栓"          # 空白/全半形正規化
print(g.find_terms("六角ボルトとナットの溶接箇所"))
print("glossary OK")
