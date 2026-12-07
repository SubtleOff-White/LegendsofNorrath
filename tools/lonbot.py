#!/usr/bin/env python3
"""Scripted Legends of Norrath client ("bot") for end-to-end tests.

Talks to the main server directly (no gateway), logs in with a session ID
like the real client's --sessionID= path, and then acts out a scenario.

Usage:
  python3 lonbot.py [--host 127.0.0.1] [--port 15783] [--name bot1] [--scenario join-match]

Scenarios:
  idle        log in, sit in the lobby, log what arrives
  join-match  join the first match that appears (or already exists) and
              set ready
"""
import argparse
import socket
import struct
import sys
import threading
import time

from lonproto import (CLASS_IDS, Reader, Writer, class_name, peek_class, read_frames,
                      read_lobby_fields)

ROUTE = struct.pack(">III", 1000000000, 0, 0)   # client->main routing prefix

SEND_SESSION_ID = CLASS_IDS["LoginCommand_SendSessionID"]
LOGIN_RESULTS = CLASS_IDS["LoginCommand_Results"]
ADD_GROUPS = CLASS_IDS["LobbyCommand_AddGroups"]
JOIN = CLASS_IDS["LobbyCommand_Join"]
LEAVE = CLASS_IDS["LobbyCommand_Leave"]
SEND_TEXT = CLASS_IDS["LobbyCommand_SendText"]
SET_READY = CLASS_IDS["MatchCommand_SetReady"]
PING = CLASS_IDS["NetworkCommand_Ping"]
PROPERTY_SET = CLASS_IDS["PropertySet"]
MATCH_CLASS = 104

# Everything in the real client's SendSessionID (v7) after the session string:
# platform, challenge key, is-parent flag, login client "Standalone", locale,
# character name/ID, ticket.  Captured from LoNHost under Wine.
SESSION_TAIL = bytes.fromhex(
    "0301216d020004010877696e5669737461000000000a5374616e64616c6f6e650005656e5f555300000000000000")


class Bot:
    def __init__(self, host, port, name):
        self.name = name
        self.sock = socket.create_connection((host, port))
        self.account = None
        self.matches = {}        # groupID -> properties
        self.members = {}        # groupID -> set(accountID)
        self.events = []         # (class name, details) for scenario checks
        self.cv = threading.Condition()
        threading.Thread(target=self._reader, daemon=True).start()

    # ---- output ---------------------------------------------------------
    def log(self, msg):
        print(f"{time.strftime('%H:%M:%S')} [{self.name}] {msg}", flush=True)

    def send(self, w):
        payload = ROUTE + bytes(w.buf)
        self.sock.sendall(struct.pack(">I", len(payload)) + payload)
        self.log(f"-> {class_name(peek_class(bytes(w.buf)))}")

    def login(self):
        w = Writer()
        for _ in range(3):
            w.header(SEND_SESSION_ID, 7)
        w.str(f"s-{self.name}")
        w.buf += SESSION_TAIL
        self.send(w)

    def join(self, group, role=1):
        # Same as the real client's request: v4, accountID, groupID, role,
        # password, list, name (empty), PropertySet (empty), gender.
        w = Writer()
        for _ in range(3):
            w.header(JOIN, 4)
        w.int(self.account).int(group).int(role).str("").int(0).str("")
        w.int(0).header(PROPERTY_SET, 1).int(0).int(0)
        self.send(w)

    def set_ready(self, group, ready=True):
        w = Writer()
        for _ in range(4):
            w.header(SET_READY, 1)
        w.int(self.account).int(group).int(1 if ready else 0)
        self.send(w)

    def say(self, group, text):
        # LobbyCommand_SendText v4: groupID, target, disposition, text,
        # isQuickChat, chatID, localeID.  Disposition 0 is a private message
        # (SendTextToAccount); any non-zero value is group chat.
        w = Writer()
        for _ in range(3):
            w.header(SEND_TEXT, 4)
        w.int(self.account).int(group).int(0).int(1).str(text).int(0).int(0).int(0)
        self.send(w)

    def ping(self):
        self.send(Writer().header(PING, 1).int(0))

    # ---- input ----------------------------------------------------------
    def _reader(self):
        buf = b""
        while True:
            try:
                data = self.sock.recv(65536)
            except OSError:
                data = b""
            if not data:
                self.log("connection closed")
                with self.cv:
                    self.events.append(("closed", None))
                    self.cv.notify_all()
                return
            payloads, buf = read_frames(buf + data)
            for p in payloads:
                try:
                    detail = self._handle(p)
                except Exception as e:          # keep reading on decode trouble
                    detail = f"(decode error: {e})"
                cname = class_name(peek_class(p))
                if cname != "NetworkCommand_Ping":
                    self.log(f"<- {cname} {detail or ''}")
                with self.cv:
                    self.events.append((cname, detail))
                    self.cv.notify_all()

    def _handle(self, p):
        cid = peek_class(p)
        r = Reader(p)
        if cid == LOGIN_RESULTS:
            for _ in range(3):
                r.header()
            ok, _expl, self.account = r.int(), r.int(), r.int()
            return f"ok={ok} account={self.account}"
        if cid == ADD_GROUPS:
            for _ in range(3):
                r.header()
            _acct, count = r.int(), r.int()
            ocid, _ = r.header()
            if ocid != MATCH_CLASS:
                return f"{count} lobbies"
            r.header()
            m = read_lobby_fields(r, 1)
            props = m["objects"][0] or {}
            self.matches[m["group"]] = props
            return f"match {m['group']} {props.get(4006)!r}"
        if cid in (JOIN, LEAVE):
            for _ in range(3):
                r.header()
            account, group = r.int(), r.int()
            s = self.members.setdefault(group, set())
            (s.add if cid == JOIN else s.discard)(account)
            return f"account={account} group={group}"
        if cid == SET_READY:
            for _ in range(4):
                r.header()
            account, group, ready = r.int(), r.int(), r.int()
            return f"account={account} match={group} ready={ready}"
        return None

    def wait_for(self, pred, timeout=30):
        """Wait until pred() is true (re-checked whenever a message arrives)."""
        end = time.time() + timeout
        with self.cv:
            while not pred():
                left = end - time.time()
                if left <= 0:
                    return False
                self.cv.wait(left)
        return True


def scenario_idle(bot, args):
    while True:
        time.sleep(10)
        bot.ping()


def scenario_join_match(bot, args):
    if not bot.wait_for(lambda: bot.matches, timeout=args.timeout):
        bot.log("no match appeared, giving up")
        return 1
    group = sorted(bot.matches)[0]
    bot.log(f"joining match {group} {bot.matches[group].get(4006)!r}")
    bot.join(group)
    if not bot.wait_for(lambda: bot.account in bot.members.get(group, ()), timeout=10):
        bot.log("server did not confirm the join")
        return 1
    if "chat" in args.steps:
        time.sleep(1)
        bot.say(group, f"hello from {bot.name}")
    if "ready" in args.steps:
        time.sleep(1)
        bot.set_ready(group)
    bot.log("done; idling")
    scenario_idle(bot, args)


SCENARIOS = {"idle": scenario_idle, "join-match": scenario_join_match}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=15783)
    ap.add_argument("--name", default="bot1")
    ap.add_argument("--scenario", default="join-match", choices=SCENARIOS)
    ap.add_argument("--timeout", type=float, default=120)
    ap.add_argument("--steps", default="chat,ready",
                    help="join-match extras after joining: chat, ready (comma list, or 'none')")
    args = ap.parse_args()
    bot = Bot(args.host, args.port, args.name)
    bot.login()
    if not bot.wait_for(lambda: bot.account is not None, timeout=10):
        bot.log("login failed")
        return 1
    return SCENARIOS[args.scenario](bot, args) or 0


if __name__ == "__main__":
    sys.exit(main())
