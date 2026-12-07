#!/usr/bin/env python3
"""Compare the C++ wire format (wire_test) with tools/lonproto.py byte for byte.
usage: wire_check.py path/to/wire_test"""
import glob
import os
import subprocess
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))
from lonproto import Reader, Writer, read_value_data, write_value_data  # noqa: E402


def property_entries(raw):   # as in fake_server.py
    r = Reader(raw)
    r.header()
    out = {}
    for _ in range(r.int()):
        k = r.int()
        start = r.pos
        read_value_data(r)
        out[k] = raw[start:r.pos]
    return out


def build_property_set(entries):
    w = Writer().header(23, 1).int(len(entries))
    for k, v in entries.items():
        w.int(k)
        w.buf += v
    return bytes(w.buf)

ints = [0, 1, 15, 16, 255, 256, 4095, 4096, 65535, 70001, 0xfc5, 100322276, 2**31 - 1,
        -1, -2, -16, -17, -70001, -(2**31), 1000000000, 0x4C4F4E]
strs = ["", "a", "testuser", "Casual Games", "x" * 300, "caf\xe9"]
lists = [["RegisteredUser"], ["ShowHoliday", "ShowBrains", ""]]
props = sorted(glob.glob(os.path.join(ROOT, "tools", "accounts", "*.props")))

cmds, want = [], []
for v in ints:
    cmds.append(f"enc_int {v}"); want.append(Writer().int(v).buf.hex())
    enc = Writer().int(v).buf.hex()
    cmds.append(f"dec_int {enc}"); want.append(str(v if v < 2**31 else v - 2**32))
for s in strs:
    cmds.append(f"enc_str {s}"); want.append(Writer().str(s).buf.hex())
for l in lists:
    cmds.append("enc_strs " + ",".join(l)); want.append(write_value_data(Writer(), 7, l).buf.hex())
for p in props:
    # C++ keeps entries in a std::map (sorted keys, as the DB returns them)
    e = sorted(property_entries(open(p, "rb").read()).items())
    cmds.append(f"props {p}"); want.append(build_property_set(dict(e)).hex())

inp = "\n".join(cmds) + "\n"
out = subprocess.run([sys.argv[1]], input=inp.encode("latin-1"), capture_output=True, check=True).stdout
got = out.decode().splitlines()
bad = [(c, w, g) for c, w, g in zip(cmds, want, got) if w != g]
if len(got) != len(want):
    bad.append(("line count", len(want), len(got)))
for c, w, g in bad:
    print(f"MISMATCH {c[:60]}\n  python {str(w)[:120]}\n  c++    {str(g)[:120]}")
print(f"{len(cmds) - len(bad)}/{len(cmds)} match" + (f" ({len(props)} .props files)" if props else ""))
sys.exit(1 if bad else 0)
