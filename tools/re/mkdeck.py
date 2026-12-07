#!/usr/bin/env python3
"""Make a test deck: a copy of an .eqd with every main-deck card replaced.
usage: mkdeck.py [--avatar ID] BASE.eqd OUT.eqd ARCHETYPE [ARCHETYPE...]
The new cards cycle through the given archetype IDs; the deck keeps its
size and quests, and its avatar unless --avatar is given (every copy of
the old avatar ID after the card list is replaced; IDs of the same size).  For LON_TEST_DECK<seat> in fake_server.py."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from lonproto import Reader, Writer

args = sys.argv[1:]
avatar = None
if args[:1] == ["--avatar"]:
    avatar, args = int(args[1]), args[2:]
base, out, arch = args[0], args[1], [int(a) for a in args[2:]]
d = open(base, "rb").read()
r = Reader(d)
r.header(), r.header()
for _ in range(4):
    r.str()
r.int()
n = r.int()
start = r.pos
pairs = [(r.int(), r.int()) for _ in range(n)]
w = Writer()
for i, (_, inst) in enumerate(pairs):
    w.int(arch[i % len(arch)]).int(inst)
tail = d[r.pos:]
if avatar:
    t = Reader(tail)
    for _ in range(3):
        t.int()
    assert t.int() == 1, "expected one avatar"
    old = t.int()
    enc = lambda v: bytes(Writer().int(v).buf)
    assert len(enc(old)) == len(enc(avatar)), "avatar IDs differ in size"
    print(f"avatar {old} -> {avatar}: {tail.count(enc(old))} copies")
    tail = tail.replace(enc(old), enc(avatar))
open(out, "wb").write(d[:start] + bytes(w.buf) + tail)
print(f"{out}: {n} cards -> {arch}")
