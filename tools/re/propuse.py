#!/usr/bin/env python3
"""propuse.py KEY [KEY...]: where the DLL reads a card property.
Finds `push KEY` (or `mov [esp+..],KEY`) followed within 4 instructions by an
indirect call (the property getters are virtual: vtable +0x4 / +0x54 ...),
and prints each site with the strings and named calls in the surrounding
function window (±60 instructions).  Needs work/full.asm (setup.sh)."""
import os, re, sys
H = os.path.dirname(os.path.abspath(__file__))
DLL = os.path.join(H, "..", "..", "LegendsOfNorrath Client", "LegendsOfNorrath.dll")
d = open(DLL, "rb").read()
lines = [l for l in open(os.path.join(H, "work", "full.asm")) if len(l) > 10 and l[8] == ":"]

import struct
e = struct.unpack("<I", d[0x3c:0x40])[0]; n = struct.unpack("<H", d[e + 6:e + 8])[0]
so = e + 24 + struct.unpack("<H", d[e + 20:e + 22])[0]
secs = [struct.unpack("<8sIIII", d[so + 40 * i:so + 40 * i + 24]) for i in range(n)]
def string_at(va):
    rva = va - 0x10000000
    for _, vs, v, rs, ro in secs:
        if v <= rva < v + min(vs, rs):
            o = rva - v + ro
            end = d.find(b"\0", o, o + 200)
            s = d[o:end] if end > 0 else b""
            if len(s) >= 3 and all(32 <= c < 127 for c in s):
                return s.decode()
    return None

def sites(key):
    pat = re.compile(r"(push   |,)0x%x$" % key)
    for i, l in enumerate(lines):
        if pat.search(l.rstrip()):
            nxt = "".join(lines[i + 1:i + 5])
            if re.search(r"call   (e[a-d]x|esi|edi|DWORD PTR \[e[a-d]x\+0x[0-9a-f]+\])\s", nxt):
                yield i

for key in map(int, sys.argv[1:]):
    found = list(sites(key))
    print(f"== {key} (0x{key:x}): {len(found)} read sites")
    for i in found:
        strs = []
        for l in lines[max(0, i - 60):i + 60]:
            for m in re.finditer(r"0x(10[5-7][0-9a-f]{5})\b", l):
                s = string_at(int(m.group(1), 16))
                if s and s not in strs:
                    strs.append(s)
        print("  ", lines[i][:8], "|", " | ".join(x[:50] for x in strs[:12]))
