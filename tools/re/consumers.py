# For each call to 0x100ac800 (event->type()), decode the following compare chain into handled event codes.
import os,re,json,struct
W=os.path.join(os.path.dirname(os.path.abspath(__file__)),"work")
DLL=os.path.join(os.path.dirname(os.path.abspath(__file__)),"..","..","LegendsOfNorrath Client","LegendsOfNorrath.dll")
d=open(DLL,'rb').read()
v=json.load(open(os.path.join(W,'vtables.json')))
owner={}
for k,vs in v.items():
    for a,f in vs:
        for i,fn in enumerate(f): owner.setdefault(int(fn,16),[]).append(f"{k[4:-2]}[{i}]")
lines=[l for l in open(os.path.join(W,'full.asm')) if len(l)>10 and l[8]==':']
cur=None;prev=''
out={}
for idx,l in enumerate(lines):
    a=int(l[:8],16)
    if ('int3' in prev or '\tret' in prev) and 'int3' not in l and a in owner: cur=a
    elif 'int3' in prev and 'int3' not in l: cur=a
    prev=l
    if 'call   0x100ac800' not in l: continue
    off=0; codes=set(); reg='eax'
    for m in lines[idx+1:idx+60]:
        ins=m.split('\t')[-1].strip()
        mm=re.match(r'mov    (e..),eax$',ins)
        if mm and reg=='eax': reg=mm.group(1); continue
        mm=re.match(r'(sub|add|cmp)    (e..),(0x[0-9a-f]+)$',ins)
        if mm and mm.group(2)==reg:
            n=int(mm.group(3),16)
            if mm.group(1)=='sub': off+=n; codes.add(off)
            elif mm.group(1)=='add': off-= (n if n<0x80000000 else n-2**32); codes.add(off)
            else: codes.add(off+n); cmpv=off+n
            continue
        mm=re.match(r'jmp    DWORD PTR \[(e..)\*4\+0x([0-9a-f]+)\]',ins)
        if mm: codes.add(('table',off)); break
        if ins.startswith('call') or ins.startswith('ret'): break
    out.setdefault(cur,[]).append((a,codes))
for f,calls in sorted(out.items()):
    allc=set()
    for a,c in calls: allc|=c
    nums=sorted(x for x in allc if isinstance(x,int))
    tb=[x for x in allc if not isinstance(x,int)]
    print(hex(f), ','.join(owner.get(f,['?'])[:2]), ' '.join(hex(x) for x in nums), tb)
