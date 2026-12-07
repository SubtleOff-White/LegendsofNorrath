# map: event code -> functions that post it (push imm ; ... call 0x100ac810), with class names for command execute fns
import os,re,json,sys
W=os.path.join(os.path.dirname(os.path.abspath(__file__)),"work")
v=json.load(open(os.path.join(W,'vtables.json')))
owner={}
for k,vs in v.items():
    for a,f in vs:
        for i,fn in enumerate(f):
            owner.setdefault(int(fn,16),[]).append(f"{k[4:-2]}[{i}]")
starts=[];last=None;prev=''
res={}
cur=None;pushes=[]
for l in open(os.path.join(W,'full.asm')):
    if len(l)<10 or l[8]!=':': continue
    a=int(l[:8],16)
    if 'int3' in prev and 'int3' not in l: cur=a
    if a in owner and cur!=a: cur=a
    prev=l
    m=re.search(r'push   (0x[0-9a-f]+)$',l.rstrip())
    if m: pushes.append(int(m.group(1),16)); pushes=pushes[-3:]
    if 'call   0x100ac810' in l and pushes:
        res.setdefault(pushes[-1],set()).add(cur)
for code in sorted(res):
    print(hex(code), ' '.join(f"{hex(f)}:{','.join(owner.get(f,['?'])[:2])}" for f in sorted(res[code])))
