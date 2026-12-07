#!/bin/bash
# usage: fstart.sh ADDR...  -> start address of the function containing ADDR, and its direct callers
H=$(dirname "$(readlink -f "$0")")
for a in "$@"; do a=${a#0x}
  L=$(grep -n -m1 "^$a:" $H/work/full.asm | cut -d: -f1)
  s=$(head -n $L $H/work/full.asm | tac | awk '/int3|\tret/{exit} {x=$1} END{print x}' | tr -d :)
  echo "$a in fn $s; callers:"; grep "call   0x$s$" $H/work/full.asm | cut -d: -f1 | head -${N:-8} | tr '\n' ' '; echo
done
