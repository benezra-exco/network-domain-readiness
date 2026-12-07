"""Write one tab of an .xlsx as {"values": [[...], ...]} (the shape of Google Sheets get_values), rows and columns from A1.

Used for partners whose approval file is an Excel file in Drive (the Sheets connector can't read those).
Usage: python3 xlsx_values.py <file.xlsx> "<tab name>" <out.json>
"""
import json
import re
import sys
import zipfile
from xml.etree import ElementTree as ET

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def col_index(ref):
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group(0):
        n = n * 26 + ord(ch) - 64
    return n - 1


def tab_values(path, tab):
    z = zipfile.ZipFile(path)
    wb = ET.fromstring(z.read("xl/workbook.xml"))
    rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
    sheets = {s.get("name").strip().lower(): rels[s.get(REL)] for s in wb.find("m:sheets", NS)}
    target = sheets.get(tab.strip().lower())
    if not target:
        sys.exit(f'No tab "{tab}". Tabs: {", ".join(sheets)}')
    target = target.lstrip("/")
    target = target if target.startswith("xl/") else "xl/" + target
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", NS):
            shared.append("".join(t.text or "" for t in si.iter(f"{{{NS['m']}}}t")))
    rows = {}
    for r in ET.fromstring(z.read(target)).iter(f"{{{NS['m']}}}row"):
        ri = int(r.get("r")) - 1
        cells = {}
        for c in r.findall("m:c", NS):
            t, v = c.get("t"), c.find("m:v", NS)
            if t == "inlineStr":
                val = "".join(x.text or "" for x in c.iter(f"{{{NS['m']}}}t"))
            elif v is None:
                continue
            elif t == "s":
                val = shared[int(v.text)]
            else:
                val = v.text or ""
            cells[col_index(c.get("r"))] = val
        if cells:
            rows[ri] = cells
    out = []
    for ri in range(max(rows) + 1 if rows else 0):
        cells = rows.get(ri, {})
        out.append([cells.get(ci, "") for ci in range(max(cells) + 1 if cells else 0)])
    return out


if __name__ == "__main__":
    src, tab, dst = sys.argv[1:4]
    with open(dst, "w") as f:
        json.dump({"values": tab_values(src, tab)}, f)
