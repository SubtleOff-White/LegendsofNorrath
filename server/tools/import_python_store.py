#!/usr/bin/env python3
"""Print SQL that copies fake_server.py's stored data into the lon database:
tools/accounts/<user>.props (account properties), tools/decks/<user>/*.eqd
(saved decks), tools/accounts/<user>.rewards.json (added/removed collection
instances, granted scenario rewards).  Re-running replaces those users' rows.

usage: python3 server/tools/import_python_store.py | mariadb -ulon -plon lon
(run lon_server once first, so the tables exist)."""
import glob
import json
import os
import sys
import urllib.parse

TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools")
sys.path.insert(0, TOOLS)
from lonproto import Reader, read_value_data  # noqa: E402


def q(s):
    return "'" + s.replace("\\", "\\\\").replace("'", "''") + "'"


def hx(b):
    return "0x" + b.hex() if b else "''"


def entries(raw):
    r = Reader(raw)
    r.header()
    out = {}
    for _ in range(r.int()):
        k = r.int()
        start = r.pos
        read_value_data(r)
        out[k] = raw[start:r.pos]
    return out


users = set()
acc = os.path.join(TOOLS, "accounts")
for f in os.listdir(acc):
    for ext in (".props", ".rewards.json", ".json"):
        if f.endswith(ext):
            users.add(urllib.parse.unquote(f[:-len(ext)]))
            break
users |= {urllib.parse.unquote(d) for d in os.listdir(os.path.join(TOOLS, "decks"))}

print("START TRANSACTION;")
for user in sorted(users):
    quser = urllib.parse.quote(user, safe="")
    aid = f"(SELECT id FROM accounts WHERE name = {q(user)})"
    print(f"\n-- {user}")
    print(f"INSERT IGNORE INTO accounts (name) VALUES ({q(user)});")
    for t in ("account_properties", "decks", "collection_changes", "rewards_granted"):
        print(f"DELETE FROM {t} WHERE account_id = {aid};")
    p = os.path.join(acc, quser + ".props")
    if os.path.exists(p):
        for k, v in entries(open(p, "rb").read()).items():
            if k == 0xfc5:
                continue   # feature flags: the server adds them
            print(f"INSERT INTO account_properties VALUES ({aid}, {k}, {hx(v)});")
    for f in sorted(glob.glob(os.path.join(TOOLS, "decks", quser, "*.eqd"))):
        deck_id = urllib.parse.unquote(os.path.basename(f)[:-4])
        print(f"INSERT INTO decks (account_id, deck_id, data) VALUES ({aid}, {q(deck_id)}, {hx(open(f, 'rb').read())});")
    r = os.path.join(acc, quser + ".rewards.json")
    if os.path.exists(r):
        store = json.load(open(r))
        for typ, key in ((1, "instances"), (2, "removed")):
            for a, s, n in store.get(key, []):
                print(f"INSERT INTO collection_changes (account_id, change_type, archetype, sub_id, serial, source) "
                      f"VALUES ({aid}, {typ}, {a}, {s}, {n}, 'import');")
        for k, (a, s, n) in store.get("granted", {}).items():
            print(f"INSERT INTO rewards_granted VALUES ({aid}, {q(k)}, {a}, {s}, {n});")
print("COMMIT;")
print(f"-- {len(users)} users: {', '.join(sorted(users))}", file=sys.stderr)
