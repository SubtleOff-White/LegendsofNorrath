# moc.py METAOBJECT_ADDR -> list methods (signals/slots) of a Qt4 QMetaObject in the DLL
import sys,struct,os
DLL=os.path.join(os.path.dirname(os.path.abspath(__file__)),"..","..","LegendsOfNorrath Client","LegendsOfNorrath.dll")
d=open(DLL,'rb').read()
# map VA -> file offset via section table
pe=struct.unpack_from('<I',d,0x3c)[0]; ns=struct.unpack_from('<H',d,pe+6)[0]; oh=struct.unpack_from('<H',d,pe+20)[0]
secs=[]
for i in range(ns):
    o=pe+24+oh+40*i; vs,va,rs,ro=struct.unpack_from('<IIII',d,o+8); secs.append((va,max(vs,rs),ro))
def f(va):
    r=va-0x10000000
    for a,s,ro in secs:
        if a<=r<a+s: return r-a+ro
    raise ValueError(hex(va))
u=lambda va: struct.unpack_from('<I',d,f(va))[0]
def cs(va): o=f(va); return d[o:d.index(b'\0',o)].decode('latin1')
mo=int(sys.argv[1],16)
sup,sd,data=u(mo),u(mo+4),u(mo+8)
D=lambda i: u(data+4*i)
rev,cn,ci,cd,mc,md=[D(i) for i in range(6)]
print('class',cs(sd+cn),'super mo',hex(sup))
for i in range(mc):
    sig,par,typ,tag,flags=[D(md+5*i+k) for k in range(5)]
    kind={0:'method',1:'signal',2:'slot'}.get((flags>>2)&3,'?')
    print(i,kind,cs(sd+sig))
