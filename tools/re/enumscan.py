#!/usr/bin/env python3
"""Card enum names (card type, trait, keyword, rarity, item slot, class)
from the DLL, written to tools/lon_enums.json for carddata.py.

The deck builder's filter panel (eqfilterpanel.cpp) and a few other dialogs
build their lists like this:
    push "PUID:ui.eqfilterpanel.cpp.kTacticCardType"
    (lea ...)
    push "Tactic"
    call 0x1025d600            ; translate
    ...
    push 0x111b1               ; 70065
    call 0x10407e00            ; add (name, ID)
so each PUID string is followed by the English name and then the ID.
Artists (card property 71169) are a separate map at 0x1078d6e0 (session 23),
keyword links another at 0x1078d6d4 (session 44):
    push "Clint Langley" / lea / push / mov ecx,0x1078d6e0 /
    mov [esp+0xc],0x111bf / call 0x10143240     ; map[70079] = name
IDs
are only unique within one enum (70001 is the trait Orc, the class Fighter
and the item slot Primary), so the PUID's suffix picks the table.

usage: enumscan.py        (needs work/full.asm from setup.sh)"""
import json, os, re, sys

H = os.path.dirname(os.path.abspath(__file__))
ASM = os.path.join(H, "work", "full.asm")
DLL = os.path.join(H, "..", "..", "LegendsOfNorrath Client", "LegendsOfNorrath.dll")
OUT = os.path.join(H, "..", "lon_enums.json")

# PUID suffix -> table.  Numbered PUIDs (eqfilterpanel.cpp.2 ...) repeat the
# named ones, except Light/Shadow (56/57), which are the alignment.
TABLES = [
    (re.compile(r"\.k\w+CardType$"), "card_type"),
    (re.compile(r"\.k\w+Trait$"), "trait"),
    (re.compile(r"\.(k\w+Keyword|immobileKeyword)$"), "keyword"),
    (re.compile(r"\.(k\w+Rarity|ultraRare)$"), "rarity"),
    (re.compile(r"\.k\w+Restriction$"), "slot"),
    (re.compile(r"\.k\w+Archetype$"), "class"),
    (re.compile(r"eqfilterpanel\.cpp\.(56|57)$"), "alignment"),
]


def main():
    dll = open(DLL, "rb").read()

    def string(addr):
        o = addr - 0x10000000
        if not 0 <= o < len(dll):
            return None
        t = dll[o:dll.find(b"\0", o)]
        try:
            t = t.decode()
        except UnicodeDecodeError:
            return None
        return t if t and t.isprintable() and len(t) < 80 else None

    push = re.compile(r"\tpush\s+0x([0-9a-f]+)$")
    lines = open(ASM).read().split("\n")
    tables = {name: {} for _, name in TABLES}
    for i, line in enumerate(lines):
        m = push.search(line)
        puid = m and string(int(m.group(1), 16))
        if not puid or not puid.startswith("PUID:"):
            continue
        table = next((t for rx, t in TABLES if rx.search(puid)), None)
        if not table:
            continue
        name = k = None
        for k in range(i + 1, i + 4):
            m = push.search(lines[k])
            if m:
                name = string(int(m.group(1), 16))
                break
        if not name:
            continue
        for j in range(k + 1, k + 12):
            m = push.search(lines[j])
            if m:
                v = int(m.group(1), 16)
                if 1000 <= v < 200000:
                    tables[table].setdefault(str(v), name)
                break
    # Artist map (0x1078d6e0) and keyword link map (0x1078d6d4, session 44:
    # map[70487] = '<a href="msg:15696">Hosted Raid Boss</a>', the blue link
    # line on a card; names keywords the filter panel lacks): the name push
    # and the ID store are within 5 lines of "mov ecx,MAP".
    tables["artist"] = {}
    tables["keyword_msg"] = {}            # keyword -> glossary message ID
    store = re.compile(r"mov\s+DWORD PTR \[esp\+0xc\],0x([0-9a-f]+)$")
    link = re.compile(r'<a href="msg:(\d+)">(.+)</a>$')
    for i, line in enumerate(lines):
        mp = line.rstrip()[-10:]
        if not line.rstrip().endswith(("mov    ecx,0x1078d6e0", "mov    ecx,0x1078d6d4")):
            continue
        name = v = None
        for k in range(i - 5, i + 5):
            m = push.search(lines[k])
            if m and k < i and string(int(m.group(1), 16)):
                name = string(int(m.group(1), 16))
            m = store.search(lines[k])
            if m and k > i - 3:
                v = int(m.group(1), 16)
        if not (name and v):
            continue
        if mp == "0x1078d6e0":
            tables["artist"].setdefault(str(v), name)
        elif link.match(name):
            msg, kw = link.match(name).groups()
            tables["keyword"].setdefault(str(v), kw)
            tables["keyword_msg"].setdefault(str(v), int(msg))
    with open(OUT, "w") as f:
        json.dump({t: dict(sorted(d.items(), key=lambda kv: int(kv[0])))
                   for t, d in tables.items()}, f, indent=1)
    print(OUT, {t: len(d) for t, d in tables.items()}, file=sys.stderr)


if __name__ == "__main__":
    main()
