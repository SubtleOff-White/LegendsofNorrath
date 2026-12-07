import os
WORK=os.path.join(os.path.dirname(os.path.abspath(__file__)),"work")
DLL=os.path.join(os.path.dirname(os.path.abspath(__file__)),"..","..","LegendsOfNorrath Client","LegendsOfNorrath.dll")
# Map MSVC RTTI class names -> vtables (32-bit, image base 0x10000000, RVA == file offset for these sections)
import struct, sys, re, json
d = open(DLL,'rb').read()
B = 0x10000000
u = lambda o: struct.unpack_from('<I', d, o)[0]
RD0, RD1 = 0x5ef000, 0x77a000          # .rdata
TX0, TX1 = 0x1000, 0x5ef000            # .text
# type descriptors: vtable ptr, spare(0), ".?AV...@@"
tds = {}
for m in re.finditer(rb'\.\?A[VU][A-Za-z0-9_@?$]+@@\0', d):
    tds[B + m.start() - 8] = m.group()[:-1].decode()
# complete object locators: sig 0, offset, cdOffset, pTypeDescriptor, pClassHierarchy
cols = {}
for o in range(RD0, RD1 - 20, 4):
    if u(o) == 0:
        td = u(o + 12)
        if td in tds and u(o + 4) < 0x1000:
            # secondary vtables (multiple inheritance) are keyed "Name@offset"
            cols[B + o] = tds[td] + ('' if u(o + 4) == 0 else '@%x' % u(o + 4))
# vtables: [COL ptr][fn...] -> vtable starts after the COL pointer
vt = {}
for o in range(RD0, RD1 - 4, 4):
    c = u(o)
    if c in cols:
        fns = []
        p = o + 4
        while TX0 + B <= u(p) < TX1 + B:
            fns.append(u(p)); p += 4
        if fns: vt.setdefault(cols[c], []).append((B + o + 4, fns))
json.dump({k: [(hex(a), [hex(f) for f in fs]) for a, fs in v] for k, v in vt.items()}, open(os.path.join(WORK,'vtables.json'), 'w'))
print(len(tds), len(cols), len(vt))
