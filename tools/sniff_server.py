#!/usr/bin/env python3
"""Passive stand-in for the LoN servers: accept connections on the client's
ports, hex-dump whatever it sends, and never reply.

Usage: python3 sniff_server.py [logfile]
Then run the client with --server=127.0.0.1
"""
import socket
import sys
import threading
import time

PORTS = [15782, 15783]
LOG = open(sys.argv[1] if len(sys.argv) > 1 else "sniff.log", "a", buffering=1)


def log(msg):
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)
    LOG.write(line + "\n")


def hexdump(data):
    out = []
    for i in range(0, len(data), 16):
        chunk = data[i:i + 16]
        hx = " ".join(f"{b:02x}" for b in chunk)
        asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        out.append(f"    {i:04x}  {hx:<48}  {asc}")
    return "\n".join(out)


def handle(conn, addr, port):
    log(f"[{port}] connection from {addr}")
    conn.settimeout(60)
    try:
        while True:
            data = conn.recv(65536)
            if not data:
                log(f"[{port}] closed by client")
                break
            log(f"[{port}] recv {len(data)} bytes\n{hexdump(data)}")
    except socket.timeout:
        log(f"[{port}] idle 60s, closing")
    except OSError as e:
        log(f"[{port}] error {e}")
    finally:
        conn.close()


def serve(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", port))
    s.listen()
    log(f"listening on {port}")
    while True:
        conn, addr = s.accept()
        threading.Thread(target=handle, args=(conn, addr, port), daemon=True).start()


for p in PORTS:
    threading.Thread(target=serve, args=(p,), daemon=True).start()
while True:
    time.sleep(3600)
