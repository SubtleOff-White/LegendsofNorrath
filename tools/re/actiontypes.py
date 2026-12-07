#!/usr/bin/env python3
"""ActionNode action types (field 0x10, first int after the property map):
ActionNode::evaluate (0x10023f70) switches on the type (1..95 via a byte
table + jump table; 999; >999 -> EQ types) and calls a vtable slot.  Print
type -> slot -> EQActionNode function -> first log strings in it."""
import json, os, re, struct
W = os.path.join(os.path.dirname(os.path.abspath(__file__)), "work")
d = open(os.path.join(W, "..", "..", "..", "LegendsOfNorrath Client", "LegendsOfNorrath.dll"), "rb").read()
lines = open(os.path.join(W, "full.asm")).read().split("\n")
idx = {l[:8]: i for i, l in enumerate(lines) if len(l) > 9 and l[8] == ":"}
v = json.load(open(os.path.join(W, "vtables.json")))
def u32(a): o = a - 0x10000000; return struct.unpack("<I", d[o:o + 4])[0]
def s(a):
    o = a - 0x10000000
    if not (0x5ef000 <= o < 0x77a000): return None
    t = d[o:d.find(b"\0", o)]
    return t.decode("latin1") if len(t) > 2 and all(32 <= c < 127 for c in t) else None
def strs(fa, n=3, depth=1):
    out = []
    i = idx.get("%08x" % fa)
    if i is None: return out
    for l in lines[i:i + 300]:
        m = re.search(r"push   0x(10[5-7][0-9a-f]{5})", l)
        if m and s(int(m.group(1), 16)): out.append(s(int(m.group(1), 16)))
        if len(out) >= n or ("int3" in l): break
    return out
def case_target(addr):
    """slot offset loaded at a case body (mov eax,[edx+OFF])"""
    i = idx["%08x" % addr]
    for l in lines[i:i + 6]:
        m = re.search(r"mov    eax,DWORD PTR \[edx\+0x([0-9a-f]+)\]", l)
        if m: return int(m.group(1), 16) // 4
    return None
def table(cls):
    vt = v[".?AV%s@@" % cls][0][1]
    out = {}
    for t in range(1, 96):
        b = d[0x241fc + t - 1]
        tgt = u32(0x10024184 + 4 * b)
        slot = case_target(tgt)
        if slot is None: continue
        fa = int(vt[slot], 16)
        out[t] = (slot, fa, strs(fa))
    return out
if __name__ == "__main__":
    for t, (slot, fa, ss) in table("EQActionNode").items():
        print(t, slot, hex(fa), " | ".join(ss))
