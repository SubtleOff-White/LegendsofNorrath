#!/usr/bin/env python3
"""Deck save/delete round trip against a running server: log in as USER,
save the deck file DECK (an .eqd = serialized EQDeck) with AddOnlineDeck, log
in again and check PopulateOnlineDeckData lists it, delete it, check again.
usage: deck_probe.py USER DECK.eqd"""
import os
import socket
import struct
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools"))
from lonproto import CLASS_IDS, Reader, Writer, peek_class, read_frames  # noqa: E402

user, deck = sys.argv[1], open(sys.argv[2], "rb").read()
r = Reader(deck); r.header(); r.header(); deck_id = r.str()


def cmd(name, version=1):
    w = Writer()
    for _ in range(3):
        w.header(CLASS_IDS[name], version)
    return w


def send(s, w):
    s.sendall(struct.pack(">I", len(w.buf) + 12) + struct.pack(">III", 1000000000, 0, 0) + bytes(w.buf))


def login():
    s = socket.create_connection(("127.0.0.1", 15783))
    send(s, cmd("LoginCommand_SendSessionID").str("s-" + user))
    s.settimeout(1.5)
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
    return s, frames


def deck_ids(frames):
    """The PopulateOnlineDeckData message (searched for the DeckID's bytes)."""
    for f in frames:
        if peek_class(f) == CLASS_IDS["DeckCommand_PopulateOnlineDeckData"]:
            return f
    return b""


s, frames = login()
before = deck_ids(frames)
w = cmd("DeckCommand_AddOnlineDeck")
blob = Writer().int(0).buf + deck
w.int(len(blob)); w.buf += blob; w.int(70001)
send(s, w)
time.sleep(0.5)
s.close()
time.sleep(0.5)
s, frames = login()
after_save = deck_ids(frames)
send(s, cmd("DeckCommand_DeleteOnlineDeck").str(deck_id))
time.sleep(0.5)
s.close()
time.sleep(0.5)
s, frames = login()
after_delete = deck_ids(frames)
s.close()
needle = deck_id.encode("latin-1")
print(f"deck {deck_id!r}: before {needle in before}, after save {needle in after_save}, "
      f"after delete {needle in after_delete}")
ok = needle not in before and needle in after_save and needle not in after_delete and after_delete == before
print("OK" if ok else "FAIL")
sys.exit(0 if ok else 1)
