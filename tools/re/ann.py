import os
WORK=os.path.join(os.path.dirname(os.path.abspath(__file__)),"work")
DLL=os.path.join(os.path.dirname(os.path.abspath(__file__)),"..","..","LegendsOfNorrath Client","LegendsOfNorrath.dll")
import sys,re,subprocess
imp={l.split()[0]:l.split()[2] for l in open(os.path.join(WORK,'imports.txt'))}
d=open(DLL,'rb').read()
cache={}
def dm(n):
    if n not in cache: cache[n]=subprocess.run(['c++filt'],input=n,capture_output=True,text=True).stdout.strip()[:90]
    return cache[n]
for l in sys.stdin:
    m=re.search(r'ds:0x([0-9a-f]{8})',l)
    if m and m.group(1) in imp: l=l.rstrip()+'  ; '+dm(imp[m.group(1)])+'\n'
    m=re.search(r'(?:push|mov) +[a-z, ]*0x(10[5-7][0-9a-f]{5})\b',l)
    if m:
        o=int(m.group(1),16)-0x10000000; t=d[o:d.find(b'\0',o)]
        if 2<len(t)<120 and all(32<=c<127 for c in t): l=l.rstrip()+'  ; "'+t.decode()+'"\n'
    sys.stdout.write(l)
