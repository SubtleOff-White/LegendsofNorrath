#!/bin/bash
# usage: fn.sh ADDR [maxlines] -> annotated disassembly of the function at ADDR (hex, no 0x)
H=$(dirname "$(readlink -f "$0")")
a=${1#0x}; n=${2:-300}
grep -n -m1 "^$a:" $H/work/full.asm | cut -d: -f1 | { read L; tail -n +$L $H/work/full.asm | head -$n | awk '{print} /\tret/ {r=1; next} r && /int3/ {exit} {r=0}'; } | python3 -I $H/ann.py | cut -c1-170
