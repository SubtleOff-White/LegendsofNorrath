#!/bin/bash
# Regenerate the reverse-engineering work files in tools/re/work/ (~120 MB, takes a minute or two):
#   full.asm      Intel-syntax disassembly of LegendsOfNorrath.dll's .text
#   pe.txt        objdump -p (headers, imports, exports)
#   imports.txt   IAT address -> DLL + mangled name (used by ann.py to label calls)
#   vtables.json  RTTI class name -> vtable address + function list (rtti.py)
set -e
HERE=$(dirname "$(readlink -f "$0")")
DLL="$HERE/../../LegendsOfNorrath Client/LegendsOfNorrath.dll"
W="$HERE/work"
mkdir -p "$W"
echo "disassembling..."
objdump -d -M intel --section=.text "$DLL" > "$W/full.asm"
objdump -p "$DLL" > "$W/pe.txt"
awk '/DLL Name:/{d=$3} /^\t[0-9a-f]{8}  /{printf "%x %s %s\n", strtonum("0x"$1)+0x10000000, d, $4}' "$W/pe.txt" > "$W/imports.txt"
echo "building RTTI vtable map..."
python3 -I "$HERE/rtti.py"
echo "done: $(ls "$W")"
