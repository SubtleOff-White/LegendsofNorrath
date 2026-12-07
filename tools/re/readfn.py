#!/usr/bin/env python3
"""Summarize a deserializer (vtable slot 9) for a class or an address:
stream reads, nullable/object reads, container reads, version compares,
and calls into other functions (one line each).
usage: readfn.py ClassName|0xADDR [...]"""
import json, os, re, sys
WORK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "work")
v = json.load(open(os.path.join(WORK, "vtables.json")))
lines = open(os.path.join(WORK, "full.asm")).read().split("\n")
addr = {l[:8]: i for i, l in enumerate(lines) if len(l) > 9 and l[8] == ":"}
PRIM = {"10097620": "INT", "100976e0": "peek", "10097a00": "STR", "10097a90": "BYTE",
        "10097ac0": "U16", "10097af0": "U32", "10097960": "INT64",
        "10084d80": "NULLABLE-OBJ", "10097780": "begin-container(count)",
        "10097790": "end-container", "10094970": "factory", "10177400": "MAP-ITEM(key,obj)"}
def func(a):
    i = addr[a]; out = []
    while i < len(lines):
        l = lines[i]; out.append(l); i += 1
        if re.search(r"\tret", l) and i < len(lines) and ("int3" in lines[i] or not lines[i].strip()):
            # keep going if a later jump targets beyond (crude): stop at padding
            break
        if len(out) > 600: break
    return out
def summ(a):
    for l in func(a):
        parts = l.split("\t")
        if len(parts) < 3: continue
        ins = parts[2]
        m = re.search(r"call\s+0x([0-9a-f]{8})", ins)
        if m:
            t = m.group(1); print("  ", parts[0], PRIM.get(t, "call " + t)); continue
        if re.search(r"call\s+(e[a-d]x|esi|edi)", ins) or "call   DWORD PTR [e" in ins:
            print("  ", parts[0], "vcall", ins.split()[-1]); continue
        m = re.search(r"lea\s+e.x,\[e(si|di|bx|bp)\+(0x[0-9a-f]+)\]", ins)
        if m: print("  ", parts[0], "   field", m.group(2)); continue
        if re.match(r"cmp", ins) and "esp" in ins: print("  ", parts[0], "   ", ins)
        if ins.startswith("ret"): print("  ", parts[0], "ret")
for arg in sys.argv[1:]:
    if arg.startswith("0x"):
        a = arg[2:]
    else:
        a = v[".?AV%s@@" % arg][0][1][9][2:]
    print("####", arg, a); summ(a)
