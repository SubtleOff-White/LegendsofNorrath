import os
WORK=os.path.join(os.path.dirname(os.path.abspath(__file__)),"work")
DLL=os.path.join(os.path.dirname(os.path.abspath(__file__)),"..","..","LegendsOfNorrath Client","LegendsOfNorrath.dll")
# usage: fields.py ClassName  -> prints read-order of fields (stream calls in slot 9) and dump format strings (slot 19)
import json,sys,re,subprocess
v=json.load(open(os.path.join(WORK,'vtables.json')))
d=open(DLL,'rb').read()
lines=open(os.path.join(WORK,'full.asm')).read().split('\n')
addr={l[:8]:i for i,l in enumerate(lines) if len(l)>9 and l[8]==':'}
def func(a):
    i=addr[a]; out=[]
    while True:
        l=lines[i]; out.append(l); i+=1
        if '\tret' in l and 'ret    0x' in l or l.endswith('\tret'): 
            # stop at ret followed by int3/padding
            if i<len(lines) and ('int3' in lines[i] or lines[i].strip()==''): break
        if len(out)>400: break
    return out
def s(a):
    o=a-0x10000000
    if not (0x5ef000<=o<0x77a000): return None
    t=d[o:d.find(b'\0',o)]
    return t.decode('latin1') if t and all(32<=c<127 or c in (10,) for c in t) else None
PRIM={'10097620':'int','100976e0':'int(raw?)','10097a00':'str','10097a90':'byte','10097ac0':'u16','10097af0':'u32','10097960':'int64'}
name=sys.argv[1]
key=name if name.startswith('.?') else ('.?AV%s@@'%name.split('@')[0])+('@'+name.split('@')[1] if '@' in name else '')
fns=v[key][0][1]
print(name,'id-fn',fns[6])
print('-- read (slot9):')
for l in func(fns[9][2:]):
    m=re.search(r'call   0x([0-9a-f]{8})',l)
    if m:
        t=m.group(1); print('   ', PRIM.get(t,'call '+t), '   ', l.split('\t')[0])
    m=re.search(r'lea    e.x,\[e.i\+(0x[0-9a-f]+)\]',l)
    if m: print('      field', m.group(1))
print('-- dump strings (slot19):')
for l in func(fns[19][2:]):
    m=re.search(r'push   0x(10[5-7][0-9a-f]{5})',l)
    if m:
        t=s(int(m.group(1),16))
        if t: print('   ', repr(t))
