#!/usr/bin/env python3
"""Scripted login against a running server (fake_server.py or lon_server):
gateway -> SendSessionID -> pull the collection sync -> print every message
received as 'class bytes sha1'.  Diff the output of the two servers.
usage: login_probe.py USER [gateway_port]
LON_TICKET=... sends that session ID (a login ticket) instead of s-USER.
LON_TLS=1 talks TLS (certificate not checked; LON_TLS_PIN=sha256 checks it)."""
import hashlib
import os
import socket
import ssl
import struct
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools"))
from lonproto import CLASS_IDS, Reader, Writer, class_name, peek_class, read_frames  # noqa: E402

user = sys.argv[1]
session = os.environ.get("LON_TICKET") or "s-" + user
gport = int(sys.argv[2]) if len(sys.argv) > 2 else 15782


def recv_all(s, wait=1.0):
    s.settimeout(wait)
    buf = b""
    try:
        while True:
            d = s.recv(1 << 20)
            if not d:
                break
            buf += d
    except socket.timeout:
        pass
    frames, _ = read_frames(buf)
    return frames


def main_frame(w):
    return struct.pack(">I", len(w.buf) + 12) + struct.pack(">III", 1000000000, 0, 0) + bytes(w.buf)


def connect(addr):
    s = socket.create_connection(addr)
    if not os.environ.get("LON_TLS"):
        return s
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    s = ctx.wrap_socket(s)
    fp = hashlib.sha256(s.getpeercert(binary_form=True)).hexdigest()
    pin = os.environ.get("LON_TLS_PIN")
    if pin and pin != fp:
        sys.exit(f"certificate {fp} does not match the pin")
    print(f"tls {s.version()} {s.cipher()[0]} cert {fp[:16]}...")
    return s


g = connect(("127.0.0.1", gport))
w = Writer()
for _ in range(3):
    w.header(CLASS_IDS["GatewayCommand_GetConnectionServer"])
w.str(session).str(user).str("").int(0).int(0).int(0)
g.sendall(w.frame())
(rep,) = recv_all(g)
r = Reader(rep)
for _ in range(3):
    r.header()
r.str(); r.str()
host, port = r.str(), r.int()
print(f"gateway -> {host}:{port}")

m = connect((host, port))
w = Writer()
for _ in range(3):
    w.header(CLASS_IDS["LoginCommand_SendSessionID"], 1)
w.str(session)
m.sendall(main_frame(w))
got = recv_all(m)
update = Writer()
for _ in range(3):
    update.header(CLASS_IDS["SynchronizationCommand_Update"], 1)
for _ in range(100):
    if any(peek_class(f) == CLASS_IDS["SynchronizationCommand_Complete"] for f in got):
        break
    if any(peek_class(f) == CLASS_IDS["SynchronizationCommand_Start"] for f in got) or got:
        m.sendall(main_frame(update))
    more = recv_all(m, 0.5)
    if not more:
        break
    got += more
for f in got:
    print(f"{class_name(peek_class(f)):45s} {len(f):7d} {hashlib.sha1(f).hexdigest()[:10]}")
