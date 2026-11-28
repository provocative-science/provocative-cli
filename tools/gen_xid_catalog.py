"""Regenerate src/provocative_cli/gpu/xid_catalog.py from NVIDIA's Xid Catalog spreadsheet.

Usage:  python3 -I tools/gen_xid_catalog.py Xid-Catalog.xlsx > src/provocative_cli/gpu/xid_catalog.py

Download the spreadsheet from https://docs.nvidia.com/deploy/xid-errors/ first. Stdlib only.
"""

import re
import sys
import xml.etree.ElementTree as ET
import zipfile

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
SHEET = "xl/worksheets/sheet2.xml"  # "Type (XID/SXID) | Code | Mnemonic | Applies to ... | actions"
RETRIEVED = sys.argv[2] if len(sys.argv) > 2 else "2026-11-27"


def col(ref):
    n = 0
    for ch in "".join(c for c in ref if c.isalpha()):
        n = n * 26 + ord(ch) - 64
    return n - 1


def clean(s, n):
    s = re.sub(r"\s+", " ", (s or "").split("\n")[0]).strip()
    s = re.split(r"(?<=[a-z\)])\. ", s)[0]
    return s[:n]


def rows(path):
    z = zipfile.ZipFile(path)
    shared = ["".join(t.text or "" for t in si.iter(f"{{{NS['m']}}}t"))
              for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", NS)]
    for r in ET.fromstring(z.read(SHEET)).findall(".//m:sheetData/m:row", NS)[1:]:
        vals = {}
        for c in r.findall("m:c", NS):
            v = c.find("m:v", NS)
            if v is not None:
                vals[col(c.get("r"))] = shared[int(v.text)] if c.get("t") == "s" else v.text
        if vals.get(0, "").strip().upper() != "XID":
            continue
        try:
            code = int(str(vals.get(1)).strip())
        except ValueError:
            continue
        yield code, {k: (vals.get(i) or "").strip() for k, i in
                     (("mnemonic", 2), ("h", 4), ("b", 5), ("inop", 8), ("invest", 9), ("name", 11))}


def main():
    out = [
        '"""NVIDIA Xid catalog, condensed: code -> (mnemonic, name, in-operation action, '
        'investigatory action).',
        "",
        "Generated from NVIDIA's Xid Catalog spreadsheet",
        f"(https://docs.nvidia.com/deploy/xid-errors/, retrieved {RETRIEVED}). Only short identifiers",
        "are kept; see the catalog for the full trigger conditions and the action-class definitions.",
        'Regenerate with tools/gen_xid_catalog.py rather than hand-editing."""',
        "",
        "from typing import Dict, Tuple",
        "",
        'CATALOG_URL = "https://docs.nvidia.com/deploy/xid-errors/"',
        f'CATALOG_RETRIEVED = "{RETRIEVED}"',
        "",
        "XID: Dict[int, Tuple[str, str, str, str]] = {",
    ]
    for code, v in sorted(rows(sys.argv[1])):
        name = clean(v["name"], 70)
        if name.lower() == "unused" and v["b"].upper() != "YES" and v["h"].upper() != "YES":
            continue
        mn = clean(v["mnemonic"].split("/")[0], 60)
        out.append(f"    {code}: ({mn!r}, {name!r}, {clean(v['inop'], 40)!r}, {clean(v['invest'], 40)!r}),")
    out.append("}")
    print("\n".join(out))


if __name__ == "__main__":
    main()
