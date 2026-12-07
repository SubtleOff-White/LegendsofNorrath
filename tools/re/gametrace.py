#!/usr/bin/env python3
"""Decode the game commands in a C++ server log made with LON_HEXDUMP=1.

  gametrace.py [LOG] [--user NAME] [--in-only] [--out-only] [--skip CLASS,...]

Prints one line per GameCommand: direction (<- from a client, -> to a
client), user, class, versions, the GameCommand base (player, game) and the
rest of the payload as compact ints (strings where ints don't fit).
"""
import argparse
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from lonproto import Reader, class_name  # noqa: E402

IN_RE = re.compile(r"<- (\S+) \((\d+)\), (\d+) bytes, (\S+)")
OUT_RE = re.compile(r"-> (\S+), (\d+) bytes to (\S+)")
HEX_RE = re.compile(r"^(?:\d\d:\d\d:\d\d)?\s+[0-9a-f]{4}  ((?:[0-9a-f]{2} )+)")


def messages(path):
    cur = None
    with open(path, errors="replace") as f:
        for line in f:
            m = HEX_RE.match(line)
            if m and cur is not None:
                cur[3].extend(bytes.fromhex(m.group(1).replace(" ", "")))
                continue
            if cur is not None:
                yield cur
                cur = None
            m = IN_RE.search(line)
            if m:
                cur = ("<-", m.group(4), m.group(1), bytearray(), line[:8])
                continue
            m = OUT_RE.search(line)
            if m:
                cur = ("->", m.group(3), m.group(1), bytearray(), line[:8])
    if cur is not None:
        yield cur


def decode(payload, inbound):
    data = bytes(payload)   # the server logs inbound payloads without the route
    r = Reader(data)
    first, v0 = r.header()
    versions = [v0]
    while r.left():
        pos = r.pos
        try:
            cid, v = r.header()
        except Exception:
            r.pos = pos
            break
        if cid != first:
            r.pos = pos
            break
        versions.append(v)
    out = []
    try:
        player, game = r.int(), r.int()
        if versions and len(versions) >= 3:
            a, b = r.int(), r.int()
            n = r.int()
            mp = {r.int(): r.int() for _ in range(n)}
            base = f"p{player} g{game} [{a} {b}] {mp}"
        else:
            base = f"p{player} g{game}"
    except Exception:
        return first, versions, "?", data.hex()
    while r.left():
        pos = r.pos
        try:
            out.append(str(r.int()))
        except Exception:
            r.pos = pos
            out.append("x" + data[r.pos:].hex())
            break
    return first, versions, base, " ".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("log", nargs="?", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "work/cpp.log"))
    ap.add_argument("--user")
    ap.add_argument("--in-only", action="store_true")
    ap.add_argument("--out-only", action="store_true")
    ap.add_argument("--skip", default="")
    a = ap.parse_args()
    skip = set(filter(None, a.skip.split(",")))
    for d, user, cls, payload, ts in messages(a.log):
        if "GameCommand" not in cls or cls in skip:
            continue
        if a.user and user != a.user:
            continue
        if (a.in_only and d != "<-") or (a.out_only and d != "->"):
            continue
        try:
            cid, vers, base, rest = decode(payload, d == "<-")
        except Exception as e:
            print(f"{ts} {d} {user:10} {cls} decode error {e}")
            continue
        print(f"{ts} {d} {user:10} {cls.replace('GameCommand_', '')}({cid}) v{vers} {base} | {rest}")


if __name__ == "__main__":
    main()
