# Decode the event-code switch in each consumer: prints code -> target address (default omitted)
import os,re,struct,sys
W=os.path.join(os.path.dirname(os.path.abspath(__file__)),"work")
DLL=os.path.join(os.path.dirname(os.path.abspath(__file__)),"..","..","LegendsOfNorrath Client","LegendsOfNorrath.dll")
d=open(DLL,'rb').read(); B=0x10000000
u32=lambda a: struct.unpack_from('<I',d,a-B)[0]
lines=[l for l in open(os.path.join(W,'full.asm')) if len(l)>10 and l[8]==':']
want=set(int(x,16) for x in sys.argv[1:]) if len(sys.argv)>1 else None
res={}
for idx,l in enumerate(lines):
    if 'call   0x100ac800' not in l: continue
    off=0; reg='eax'; n=None; dflt=None; btab=None
    for m in lines[idx+1:idx+40]:
        ins=m.split('\t')[-1].strip()
        mm=re.match(r'mov    (e..),eax$',ins)
        if mm and reg=='eax': reg=mm.group(1); continue
        mm=re.match(r'(sub|add|lea)    (e..),(?:\[e..([+-])(0x[0-9a-f]+)\]|(0x[0-9a-f]+))$',ins)
        if mm and mm.group(1) in('sub','add'):
            k=int(mm.group(5),16); k = k if k<0x80000000 else k-2**32
            off += k if mm.group(1)=='sub' else -k; continue
        mm=re.match(r'lea    (e..),\[(e..)-(0x[0-9a-f]+)\]$',ins)
        if mm: off+=int(mm.group(3),16); reg=mm.group(1); continue
        mm=re.match(r'cmp    (e..),(0x[0-9a-f]+)$',ins)
        if mm: n=int(mm.group(2),16); continue
        mm=re.match(r'ja     0x([0-9a-f]+)',ins)
        if mm: dflt=int(mm.group(1),16); continue
        mm=re.match(r'movzx  (e..),BYTE PTR \[(e..)\+0x([0-9a-f]+)\]',ins)
        if mm: btab=int(mm.group(3),16); continue
        mm=re.match(r'jmp    DWORD PTR \[(e..)\*4\+0x([0-9a-f]+)\]',ins)
        if mm and n is not None:
            t=int(mm.group(2),16)
            for i in range(n+1):
                j=d[btab-B+i] if btab else i
                tgt=u32(t+4*j)
                if tgt!=dflt: res.setdefault(off+i,[]).append((l[:8],hex(tgt)))
            break
        if ins.startswith('call') or ins.startswith('ret'): break
for c in sorted(res):
    if want is None or c in want: print(hex(c), res[c])
