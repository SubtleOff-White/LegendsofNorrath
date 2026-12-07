#!/usr/bin/env python3
"""Case value -> first log string (or first call) for a function that
switches on one register: compare chains (cmp REG,X / je), sub chains
(sub eax,N / je, after mov eax,REG or lea eax,[REG-X]), plain jump tables
(jmp [eax*4+T]) and byte-indexed ones (movzx ecx,BYTE [eax+B]; jmp [ecx*4+T]).
usage: switchnames.py ADDR_IN_FUNCTION REG [--all]
  e.g. 0x100d0610 ebx (Game::getPlayArea), 0x101e8055 ebx (EQActionNode keys)
--all: also list cases that share one target with many others (defaults)."""
import re, struct, sys, os, collections
W = os.path.join(os.path.dirname(os.path.abspath(__file__)), "work")
d = open(os.path.join(W, "..", "..", "..", "LegendsOfNorrath Client", "LegendsOfNorrath.dll"), "rb").read()
lines = open(os.path.join(W, "full.asm")).read().split("\n")
idx = {l[:8]: i for i, l in enumerate(lines) if len(l) > 9 and l[8] == ":"}


def u32(a):
    o = a - 0x10000000
    return struct.unpack("<I", d[o:o + 4])[0]


def s(a):
    o = a - 0x10000000
    if not (0x5ef000 <= o < 0x77a000):
        return None
    t = d[o:d.find(b"\0", o)]
    return t.decode("latin1") if len(t) > 2 and all(32 <= c < 127 for c in t) else None


def describe(a, n=40):
    """First log string (else first direct call) from a case's code."""
    i = idx.get("%08x" % a)
    if i is None:
        return "?"
    call = None
    for l in lines[i:i + n]:
        m = re.search(r"push   0x(10[5-7][0-9a-f]{5})", l)
        if m and s(int(m.group(1), 16)):
            return '"' + s(int(m.group(1), 16)) + '"'
        m = re.search(r"call   0x([0-9a-f]{8})", l)
        if m and call is None and m.group(1) not in ("100b7fd0", "100b82b0"):
            call = "call " + m.group(1)
        m = re.search(r"call   DWORD PTR \[e.x\+0x([0-9a-f]+)\]", l)
        if m and call is None:
            call = "vslot %d" % (int(m.group(1), 16) // 4)
        if re.search(r"\tret|\tjmp    0x", l):
            break
    return call or ""


def body_of(addr):
    i = idx["%08x" % addr]
    while "int3" not in lines[i - 1]:
        i -= 1
    out = []
    while i < len(lines) - 2:
        out.append(lines[i])
        i += 1
        if "int3" in lines[i] and "int3" in lines[i + 1]:
            break
    return out


def run(addr, reg, show_all=False):
    body = body_of(addr)
    ins = [l.split("\t")[-1].strip() for l in body]
    cases = {}
    for k, x in enumerate(ins):
        # compare chain on the register itself
        m = re.match(r"cmp\s+%s,0x([0-9a-f]+)$" % reg, x)
        if m and k + 1 < len(ins):
            mm = re.match(r"je\s+0x([0-9a-f]+)", ins[k + 1])
            if mm:
                cases[int(m.group(1), 16)] = int(mm.group(1), 16)
        # copy into a scratch register: mov r,REG or lea r,[REG-X] / [REG+X]
        m = re.match(r"(?:mov\s+(e.x),%s$|lea\s+(e.x),\[%s([-+])0x([0-9a-f]+)\])" % (reg, reg), x)
        if not m:
            continue
        r2 = m.group(1) or m.group(2)
        base = 0 if m.group(1) else (int(m.group(4), 16) if m.group(3) == "-" else -int(m.group(4), 16))
        limit = None
        for y in ins[k + 1:k + 40]:
            ms = re.match(r"(sub|add)\s+%s,0x([0-9a-f]+)$" % r2, y)
            if ms:
                v = int(ms.group(2), 16)
                base += v if ms.group(1) == "sub" else -v
                continue
            if re.match(r"(dec)\s+%s$" % r2, y):
                base += 1
                continue
            mj = re.match(r"je\s+0x([0-9a-f]+)", y)
            if mj:
                cases.setdefault(base, int(mj.group(1), 16))
                continue
            mc = re.match(r"cmp\s+%s,0x([0-9a-f]+)$" % r2, y)
            if mc:
                limit = int(mc.group(1), 16)
                continue
            mb = re.match(r"movzx\s+(e.x),BYTE PTR \[%s\+0x([0-9a-f]+)\]" % r2, y)
            if mb:
                btab = int(mb.group(2), 16)
                nxt = next(z for z in ins[k + 1:k + 40] if "jmp    DWORD PTR" in z)
                tab = int(re.search(r"\+0x([0-9a-f]+)\]", nxt).group(1), 16)
                for j in range((limit or 0) + 1):
                    b = d[btab - 0x10000000 + j]
                    cases.setdefault(base + j, u32(tab + 4 * b))
                break
            mt = re.match(r"jmp\s+DWORD PTR \[%s\*4\+0x([0-9a-f]+)\]" % r2, y)
            if mt:
                tab = int(mt.group(1), 16)
                for j in range((limit or 0) + 1):
                    cases.setdefault(base + j, u32(tab + 4 * j))
                break
            if re.match(r"(jmp|ret|call)", y):
                break
    count = collections.Counter(cases.values())
    for v in sorted(cases):
        t = cases[v]
        if count[t] > 4 and not show_all:
            continue
        print(v, hex(t), describe(t))


if __name__ == "__main__":
    run(int(sys.argv[1], 16), sys.argv[2], "--all" in sys.argv)
