#!/usr/bin/env python3
"""Minimal stand-in for the Legends of Norrath servers.

REFERENCE ONLY (since 2026-12-01): the C++ server in server/ replaces this
and is what the test scripts start. Kept as a readable record of the
protocol and for the LON_TOURNEY_TEST / LON_TOURNEY_TYPES probes; not
maintained (known bug: empty Casual lobby after visiting another screen).
Run it anyway with LON_SERVER=fake tools/re/logintest.sh.

Port 15782 (gateway): answers GatewayCommand_GetConnectionServer by pointing
the client at our own main server.
Port 15783 (main):    logs every command the client sends, decoded by class
name, and answers the ones we know how to handle.

Run:  python3 fake_server.py [logfile]
then: wine LoNHost.exe --server=127.0.0.1
"""
import json
import os
import re
import random
import socket
import struct
import sys
import threading
import time
import urllib.parse

from lonproto import (CLASS_IDS, Reader, Writer, class_name, peek_class, read_frames,
                      read_lobby_fields, read_property_set, read_value_data,
                      write_value_data)

GATEWAY_PORT, MAIN_PORT = 15782, 15783
PUBLIC_HOST = "127.0.0.1"
LOG = open(sys.argv[1] if len(sys.argv) > 1 else "fake_server.log", "a", buffering=1)


def log(msg):
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)
    LOG.write(line + "\n")


def hexdump(data, limit=1024):
    rows = []
    for i in range(0, min(len(data), limit), 16):
        c = data[i:i + 16]
        rows.append(f"      {i:04x}  {' '.join(f'{b:02x}' for b in c):<48}  "
                    + "".join(chr(b) if 32 <= b < 127 else "." for b in c))
    if len(data) > limit:
        rows.append(f"      ... ({len(data) - limit} more bytes)")
    return "\n".join(rows)


# --------------------------------------------------------------------------
# Gateway
# --------------------------------------------------------------------------
GCS = CLASS_IDS["GatewayCommand_GetConnectionServer"]
_session_users = {}   # sessionID -> username seen at the gateway (SendSessionID has no username)


def gateway_get_connection_server(req):
    r = Reader(req)
    for _ in range(3):           # GetConnectionServer, GatewayCommand, Command
        r.header()
    session, user, host = r.str(), r.str(), r.str()
    port, success, error = r.int(), r.int(), r.int()
    log(f"  GetConnectionServer session={session!r} user={user!r} host={host!r} "
        f"port={port} success={success} error={error}")
    if session and user:
        _session_users[session] = user

    w = Writer()
    for _ in range(3):
        w.header(GCS)
    w.str(session).str(user).str(PUBLIC_HOST)
    w.int(MAIN_PORT).bool(True).int(0)
    return w.frame()


# --------------------------------------------------------------------------
# Login (main server)
# --------------------------------------------------------------------------
SEND_PASSWORD = CLASS_IDS["LoginCommand_SendPassword"]
LOGIN_RESULTS = CLASS_IDS["LoginCommand_Results"]
_next_account = [1000]


SEND_SESSION_ID = CLASS_IDS["LoginCommand_SendSessionID"]


def login_send_password(req):
    r = Reader(req)
    for _ in range(3):           # SendPassword, LoginCommand, Command
        _, version = r.header()
    user, password = r.str(), r.str()
    log(f"  SendPassword v{version} user={user!r} password={'*' * len(password)}")
    return login_ok(user)


def login_send_session_id(req):
    r = Reader(req)
    for _ in range(3):           # SendSessionID, LoginCommand, Command
        _, version = r.header()
    session = r.str()
    user = _session_users.get(session) or (session[2:] if session.startswith("s-") else session)
    log(f"  SendSessionID v{version} session={session!r} -> user={user!r}")
    return login_ok(user)


def login_ok(user):
    _next_account[0] += 1
    _ctx.account = _next_account[0]
    _account_conns[_ctx.account] = current_conn()
    # LoginCommand_Results, sent as version 5: succeeded, explanation (int),
    # accountID, flag, serverID, sessionID.  (v6+ adds a zlib-compressed
    # account-restrictions blob, which we skip.)
    w = Writer()
    for _ in range(3):
        w.header(LOGIN_RESULTS, 5)
    w.bool(True).int(0).int(_next_account[0]).int(0).int(1).str(f"fake-session-{_next_account[0]}")
    return [w.frame(), online_decks(user), sync_start(_next_account[0], user)] + enter_lobby(_next_account[0], user)


# --------------------------------------------------------------------------
# DeckCommand_PopulateOnlineDeckData (363, v1, 3 headers, no base fields):
# count, then count x nullable deck object (int 0 + serialized EQDeck).
# Client-side it clears the deck manager (0x100a8f50), adds each deck and
# posts UI event 0xc2: the "Online Decks" list (Skirmish, deck selection).
# DeckCommand_AddOnlineDeck (361, v1) is client->server (Deck Builder "Save
# Deck"; exec is a no-op): int byte count, then that many bytes = a nullable
# deck (int 0 + serialized EQDeck v10, DeckID = Name = the name typed in),
# then an int (70001 for a "Standard" deck: probably the format).
# DeckCommand_DeleteOnlineDeck (362, v1): DeckID string.
# The client updates its own deck list for both without waiting for a reply;
# we store each user's decks in DECK_STORE/<user>/ and send them (after the
# starters; a saved deck with a starter's DeckID replaces it) at login.
# --------------------------------------------------------------------------
POPULATE_DECKS = CLASS_IDS["DeckCommand_PopulateOnlineDeckData"]
ADD_ONLINE_DECK = CLASS_IDS["DeckCommand_AddOnlineDeck"]
DELETE_ONLINE_DECK = CLASS_IDS["DeckCommand_DeleteOnlineDeck"]
ONLINE_DECKS = ["FighterStarter", "MageStarter", "PriestStarter", "ScoutStarter"]
DECK_STORE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "decks")


def user_deck_dir(user):
    return os.path.join(DECK_STORE, urllib.parse.quote(user, safe=""))


def user_deck_path(user, deck_id):
    return os.path.join(user_deck_dir(user), urllib.parse.quote(deck_id, safe="") + ".eqd")


def user_decks(user):
    """{DeckID: serialized EQDeck} of a user's saved decks."""
    out = {}
    d = user_deck_dir(user)
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if f.endswith(".eqd"):
            with open(os.path.join(d, f), "rb") as fh:
                out[urllib.parse.unquote(f[:-4])] = fh.read()
    return out


def online_decks(user=None, names=ONLINE_DECKS):
    decks = {n: deck_with_id(n) for n in names}
    if user:
        decks.update(user_decks(user))
    w = Writer()
    for _ in range(3):
        w.header(POPULATE_DECKS, 1)
    w.int(len(decks))
    for data in decks.values():
        w.int(0)
        w.buf += data
    log(f"  online decks for {user}: {', '.join(decks)}")
    return w.frame()


def current_user():
    return _account_names.get(getattr(_ctx, "account", None))


def deck_add_online(req):
    r = Reader(req)
    for _ in range(3):
        r.header()
    n = r.int()
    blob = req[r.pos:r.pos + n]
    r.pos += n
    fmt = r.int() if r.left() else None
    d = Reader(blob)
    if d.int() != 0:
        log("  AddOnlineDeck: null deck, ignored")
        return None
    deck = blob[d.pos:]
    d.header(); d.header()
    deck_id = d.str()
    user = current_user()
    if not user or not deck_id:
        log(f"  AddOnlineDeck: no user ({user}) or empty DeckID, ignored")
        return None
    os.makedirs(user_deck_dir(user), exist_ok=True)
    with open(user_deck_path(user, deck_id), "wb") as f:
        f.write(deck)
    log(f"  saved deck {deck_id!r} for {user} ({len(deck)} bytes, format {fmt})")
    return None


def deck_delete_online(req):
    r = Reader(req)
    for _ in range(3):
        r.header()
    deck_id = r.str()
    user = current_user()
    path = user_deck_path(user, deck_id) if user else None
    if path and os.path.exists(path):
        os.remove(path)
        log(f"  deleted deck {deck_id!r} for {user}")
    else:
        log(f"  DeleteOnlineDeck {deck_id!r}: not a saved deck of {user}")
    return None


def deck_with_id(name):
    """The .eqd bytes, with DeckID/Name filled in when empty (the starter
    files leave all four Deck strings empty; DeckDB asserts on an empty ID
    (DeckDB.cpp:194) and drops the deck)."""
    with open(f"{DECK_DIR}/{name}.eqd", "rb") as f:
        data = f.read()
    r = Reader(data)
    r.header(); r.header()               # EQDeck, Deck
    start = r.pos
    strs = [r.str() for _ in range(4)]
    if strs[0]:
        return data
    title = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)   # FighterStarter -> Fighter Starter
    w = Writer()
    w.str(name).str("").str(title).str("")
    return data[:start] + bytes(w.buf) + data[r.pos:]


# --------------------------------------------------------------------------
# Collection sync.  SynchronizationCommand_* all have 3 headers (X,
# SynchronizationCommand, Command) and no base fields.  The client pulls:
#   S->C Start (83, v3): instance count, modID, accountID, int (unused).
#        Client compares count/modID with its cached collection: equal ->
#        it answers Complete, else Update.
#   C->S Update (87): no fields.  "Send the next part."
#   S->C StartInstances (84, v2): accountID, collection type (1 online,
#        2 offline, 3 trade), count (progress total), modID.  Client creates
#        "<name>'s Online Collection" (mCollection), posts UI event 0x1b,
#        answers Update.
#   S->C SendInstances (85, v2): base archetype (unused), count (progress),
#        list of InstanceID, list of non-tradable InstanceID, deliveryID.
#        Lists are count + InstanceID objects (350, v1: archetype, sub ID,
#        serial).  Client adds them (UI event 0x1c), answers Update.
#   S->C Complete (86, v2): deliveryID.  Client saves the collection, posts
#        UI event 0x1d.
# data/collections/default.cln is a serialized CollectionData (51, v3):
# 3 strings ("default"), map count, then (key, CollectionItem (52, v7):
# archetype, int, int, InstanceID list, InstanceID list); trailer int, str,
# int, int.  It holds every card x16 (900001 x100).  We give every account
# that collection, capped at COLLECTION_COPIES per card.
# --------------------------------------------------------------------------
SYNC_START = CLASS_IDS["SynchronizationCommand_Start"]
SYNC_UPDATE = CLASS_IDS["SynchronizationCommand_Update"]
SYNC_START_INSTANCES = CLASS_IDS["SynchronizationCommand_StartInstances"]
SYNC_SEND_INSTANCES = CLASS_IDS["SynchronizationCommand_SendInstances"]
SYNC_COMPLETE = CLASS_IDS["SynchronizationCommand_Complete"]
INSTANCE_ID = CLASS_IDS["InstanceID"]
COLLECTION_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "LegendsOfNorrath Client",
                               "data", "collections", "default.cln")
COLLECTION_COPIES = int(os.environ.get("LON_COPIES", "4"))
COLLECTION_MOD_ID = 1
SYNC_CHUNK = 2000
_collection = []      # [(archetype, sub, serial)], loaded on first use


def load_collection():
    if _collection:
        return _collection
    with open(COLLECTION_FILE, "rb") as f:
        r = Reader(f.read())
    r.header()
    for _ in range(3):
        r.str()
    for _ in range(r.int()):
        r.int()                                  # map key (= archetype)
        r.header()                               # CollectionItem v7
        r.int(); r.int(); r.int()
        for lst in range(2):
            ids = []
            for _ in range(r.int()):
                r.header()
                ids.append((r.int(), r.int(), r.int()))
            if lst == 0:
                _collection.extend(ids if len(ids) > 16 else ids[:COLLECTION_COPIES])
    log(f"collection: {len(_collection)} instances")
    return _collection


def sync_frame(cid, version, *ints):
    w = Writer()
    for _ in range(3):
        w.header(cid, version)
    for v in ints:
        w.int(v)
    return w


def user_collection(user):
    """The shared base collection plus the user's added instances (rewards,
    opened products), minus the ones they used up (opened products)."""
    store = load_rewards(user)
    removed = {tuple(i) for i in store.get("removed", [])}
    coll = load_collection() + [tuple(i) for i in store["instances"]]
    return [i for i in coll if i not in removed] if removed else coll


def collection_mod_id(user):
    """The collection's modification ID: the client keeps the last one it saw
    (from StartInstances or a StartDelivery) and resyncs when Start differs.
    Bumped by every added or removed instance."""
    store = load_rewards(user)
    return COLLECTION_MOD_ID + len(store["instances"]) + len(store.get("removed", []))


def sync_start(account, user):
    _ctx.sync = None
    return sync_frame(SYNC_START, 3, len(user_collection(user)), collection_mod_id(user), account, 0).frame()


def sync_update(req):
    coll = user_collection(current_user())
    account = getattr(_ctx, "account", 0)
    pos = getattr(_ctx, "sync", None)
    if pos == "done":
        return None
    if pos is None:
        _ctx.sync = 0
        log(f"  sync: StartInstances, {len(coll)} instances")
        return sync_frame(SYNC_START_INSTANCES, 2, account, 1, len(coll), collection_mod_id(current_user())).frame()
    if pos < len(coll):
        chunk = coll[pos:pos + SYNC_CHUNK]
        _ctx.sync = pos + len(chunk)
        w = sync_frame(SYNC_SEND_INSTANCES, 2, 0, len(chunk), len(chunk))
        for a, b, c in chunk:
            w.header(INSTANCE_ID, 1).int(a).int(b).int(c)
        w.int(0).int(1)                          # no non-tradables, deliveryID 1
        return w.frame()
    log("  sync: Complete")
    _ctx.sync = "done"
    return sync_frame(SYNC_COMPLETE, 2, 1).frame()


# --------------------------------------------------------------------------
# Lobby entry (pushed right after a successful login)
#
# Header nesting differs by family:
#   LobbyCommand_X:   H(X) H(X) H(X)  accountID  <X fields>   (X, LobbyCommand, Command)
#   AccountCommand_X: H(X) H(X)       accountID  <X fields>   (X, AccountCommand)
# --------------------------------------------------------------------------
INTRODUCE_ACCOUNT = CLASS_IDS["AccountCommand_IntroduceAccount"]
ADD_GROUPS = CLASS_IDS["LobbyCommand_AddGroups"]
JOIN = CLASS_IDS["LobbyCommand_Join"]
CHANGE_LOBBY_DISPLAY = CLASS_IDS["LobbyCommand_ChangeLobbyDisplay"]
LOBBY_CLASS = 103          # "Lobby" (serializable base at +8 of the QObject), current version 3

# Lobby names come from EQLobbyTranslator (always installed), keyed by lobby ID:
#   2 Casual Games, 3 Trade, 5 Tournaments, 9 Tunare, 10 Karana, 11 Rallos Zek,
#   12 Druzzil Ro, 13 The Seventh Hammer, 14 The Tribunal, 15 Luclin,
#   16 Everfrost, 17 Nagafen, 18 Blackburrow, 19 Crushbone; anything else shows
#   its number.  5 and 8 are special (8 opens the events screen).
MAIN_LOBBY_ID = 2
EXTRA_LOBBY_IDS = [3, 5, 9, 10]   # 3 Trade, 5 Tournaments
MAIN_LOBBY_TYPE = 1        # lobby type; 4, 6, 7, 8, 9 get special handling


def lobby_object(group_id, parent_id=0, lobby_type=MAIN_LOBBY_TYPE):
    """A Lobby object as sent inside AddGroups, written as version 1
    (v2 adds a blob at +0x54, v3 two more ints)."""
    w = Writer().header(LOBBY_CLASS, 1)
    for _ in range(5):
        w.int(1)               # five nullable object pointers: 1 = null
    for _ in range(5):
        w.int(0)               # five lists (keys 1..5): empty
    w.int(parent_id).int(group_id).int(lobby_type)   # +0x14 parent, +0x18 group (registry key), +0x1c type
    return w.buf


PROPERTY_SET = CLASS_IDS["PropertySet"]
TOURNAMENT_LOBBY_ID = 5


def lobby_object_with_props(group_id, parent_id, lobby_type, props):
    """A Lobby (v1) whose first nullable object is a PropertySet."""
    w = Writer().header(LOBBY_CLASS, 1)
    property_set(w, props)
    for _ in range(4):
        w.int(1)
    for _ in range(5):
        w.int(0)
    w.int(parent_id).int(group_id).int(lobby_type)
    return w.buf


def tournament_test_groups():
    """LON_TOURNEY_TEST=1: one group per special lobby type under the
    Tournaments lobby; title 'type N', every other key 0xfa7..0xfd3 = itself."""
    if os.environ.get("LON_TOURNEY_TEST") != "1":
        return []
    out = []
    for i, t in enumerate([int(x) for x in os.environ.get("LON_TOURNEY_TYPES", "4,6,7,8,9").split(",")]):
        props = {k: k for k in range(0xfa7, 0xfd4)}
        props[4006] = f"type {t}"
        out.append(lobby_object_with_props(201 + i, TOURNAMENT_LOBBY_ID, t, props))
    fmts = os.environ.get("LON_TOURNEY_FORMATS")
    for i, fmt in enumerate(int(x) for x in fmts.split(",")) if fmts else []:
        props = {k: k for k in range(0xfa7, 0xfd4)}
        props[4006] = f"format {fmt}"
        props[4009] = fmt
        # LON_TOURNEY_FEE: entry choices separated by ",", each archetype*count
        # (e.g. "900001*1,1900001*2").  4055/4056 = archetypes/counts of the
        # current fee (the Entry Fee table); 4057 = the Entry Choices dropdown,
        # ValueData type 8 holding two int lists [archetypes], [counts].
        fee = os.environ.get("LON_TOURNEY_FEE")
        if fee:
            choices = [tuple(int(x) for x in (c.split("*") + ["1"])[:2]) for c in fee.split(",")]
            props[4055] = [choices[0][0]]
            props[4056] = [choices[0][1]]
            props[4057] = [(6, [a for a, _ in choices]), (6, [n for _, n in choices])]
        out.append(lobby_object_with_props(301 + i, TOURNAMENT_LOBBY_ID, 5, props))
    return out


# --------------------------------------------------------------------------
# Tournaments (session 13).  Queues are Lobby groups of type 5 under lobby 5.
# Joining one (Join Tournament dialog) sends LobbyCommand_Join (role 2, list
# field = the chosen entry fee's archetypes) + MatchCommand_SelectDeck.  When
# the server echoes the Join of the local player into a type-5 group,
# WALobbyManager (0x1045351a) opens the tournament waiting room
# (WATournamentDialog, "tournamentDialog").
# LON_TOURNEYS: queues, ";"-separated, each
# "title|format|players|rounds|fee|prize|runner-up prize|guaranteed", each of
# the last four = "archetype*count,..." (default: one Open queue for 2
# players, 1 round, 1 Event Pass; winner 3 Oathbound boosters, runner-up 1,
# nothing guaranteed).  The guaranteed prize goes to everyone who paid the
# entry fee, including players who drop (they get it when they drop).
# LON_TOURNEYS=0: none.
# Format IDs: 70019 Open (from the Create Match dialog), others see NOTES.md.
# --------------------------------------------------------------------------
TOURNEY_GROUP_BASE = 301
_tourney_queues = {}   # groupID -> dict(title, format, players, rounds, fee=[(arch, n)])


def load_tourney_queues():
    spec = os.environ.get("LON_TOURNEYS", "Constructed|70019|2|1|900001*1|1900001*3|1900001*1")
    if spec == "0":
        return

    def items(txt):
        return [tuple(int(x) for x in (c.split("*") + ["1"])[:2]) for c in txt.split(",") if c]
    for i, q in enumerate(spec.split(";")):
        title, fmt, players, rounds, fee, prize, second, sure = (q.split("|") + [""] * 8)[:8]
        _tourney_queues[TOURNEY_GROUP_BASE + i] = dict(
            title=title, format=int(fmt), players=int(players or 2), rounds=int(rounds or 1),
            fee=items(fee), prizes=[items(prize), items(second)], guaranteed=items(sure))


def tourney_queue_group(gid):
    q = _tourney_queues[gid]
    # 4053: the number the Tournament Queue window ("#%1", "queue %1") and the
    # info dialog ("Tournament Queue ID") show
    props = {4006: q["title"], 4009: q["format"], 4008: q["players"], 4050: q["rounds"],
             4053: gid}
    if q["fee"]:
        props[4055] = [q["fee"][0][0]]
        props[4056] = [q["fee"][0][1]]
        props[4057] = [(6, [a for a, _ in q["fee"]]), (6, [n for _, n in q["fee"]])]
    return lobby_object_with_props(gid, TOURNAMENT_LOBBY_ID, 5, props)


load_tourney_queues()


def property_set(w, props=None):
    """Write a non-null PropertySet pointer: int 0 (not null), then the object
    (23, v1): count, then (int key, ValueData) entries.  Values: bool, int, str."""
    props = props or {}
    w.int(0).header(PROPERTY_SET, 1).int(len(props))
    for k, v in props.items():
        w.int(int(k))
        if isinstance(v, bool):
            write_value_data(w, 1, v)
        elif isinstance(v, int):
            write_value_data(w, 2, v)
        elif isinstance(v, list) and all(isinstance(x, tuple) for x in v):
            write_value_data(w, 8, v)                # list of (vtype, value)
        elif isinstance(v, list) and all(isinstance(x, int) for x in v):
            write_value_data(w, 6, v)
        elif isinstance(v, list):
            write_value_data(w, 7, [str(x) for x in v])
        else:
            write_value_data(w, 3, str(v))
    return w


# Account property 0xfc5 (ValueData type 7, list of strings) holds feature
# flags.  EQScenarioDialog (0x102f9c90) only lists the one-off event
# scenarios (holidays, Fan Faire, monthly scenarios...) whose "Show..." flag
# is in it (check: 0x10006100).  The main campaigns need no flag.  We turn
# all of them on unless LON_EVENTS=0.
FEATURE_FLAGS_KEY = 0xfc5
SCENARIO_FLAGS = [
    "ShowHoliday", "ShowLivingLegacy", "ShowHalloween", "ShowFrostfell", "ShowShadowOdyssey",
    "ShowRingOfScale", "ShowMasterBrewer", "ShowMasterOfMischief", "ShowBewareOfOgres",
    "ShowHeartsAFlutter", "ShowMechamaticGuardian", "ShowFanFaire2009", "ShowBigGameHunting",
    "ShowSpiderQueen", "ShowSporaliMindMeld", "ShowBrains", "ShowKaggyKrup", "ShowTimeToSleigh",
    "ShowGiantProblems", "ShowUnderfoot", "ShowSpreadTheWord", "ShowEverlastingBrew",
    "ShowBristlebanesDay", "ShowTheNightShift", "ShowFallOfErudin", "ShowOwlbearNuisance",
    "ShowGrowzzatQueen", "ShowBootsOfZorash", "ShowTrollTroubles", "ShowHauntedMansion",
    "ShowFippysRevenge", "ShowTheGiftgiversDilemma", "ShowAnarchsRisen",
    "ShowANecklaceForErollisi", "ShowBoneMarrowBrew", "ShowSleightOfHand", "ShowVenomLord",
]
# "RegisteredUser": a paying account (bought a pack or deck); without it
# joining a tournament queue shows "Unable to Enter Tournament" (check in
# 0x10132290, Lobby.cpp, for lobby type 5).
ACCOUNT_FLAGS = ["RegisteredUser"]
FEATURE_FLAGS = ACCOUNT_FLAGS + (SCENARIO_FLAGS if os.environ.get("LON_EVENTS", "1") != "0" else [])


def property_entries(raw):
    """{key: raw ValueData bytes} of a serialized PropertySet (23), in order."""
    r = Reader(raw)
    r.header()
    out = {}
    for _ in range(r.int()):
        k = r.int()
        start = r.pos
        read_value_data(r)
        out[k] = raw[start:r.pos]
    return out


def build_property_set(entries):
    w = Writer().header(PROPERTY_SET, 1).int(len(entries))
    for k, v in entries.items():
        w.int(k)
        w.buf += v
    return bytes(w.buf)


def with_property(raw, key, vtype, value):
    """A serialized PropertySet with `key` set to a new ValueData, keeping
    every other entry's bytes as they are."""
    entries = property_entries(raw)
    entries[key] = bytes(write_value_data(Writer(), vtype, value).buf)
    return build_property_set(entries)


def introduce_account(account_id, name, gender=0):
    w = Writer()
    for _ in range(2):
        w.header(INTRODUCE_ACCOUNT, 1)
    w.int(account_id).str(name)
    raw = stored_property_set(name)
    if not raw:
        raw = bytes(property_set(Writer(), account_props(name)).buf[1:])   # drop the "not null" int
    if FEATURE_FLAGS:
        raw = with_property(raw, FEATURE_FLAGS_KEY, 7, FEATURE_FLAGS)
    w.int(0)
    w.buf += raw
    w.int(gender)
    return w.frame()


# --------------------------------------------------------------------------
# Account properties (the IntroduceAccount PropertySet).  The client keeps
# its own copy and uploads the properties that changed with AccountCommand_SetPreferences
# (118, 2 headers: accountID, nullable PropertySet) whenever it changes
# (e.g. after a scenario win: only the changed keys, not the whole set).  We
# merge them into ACCOUNT_STORE/<user>.props (raw ValueData bytes per key) and
# send that back in IntroduceAccount.  Without
# a .props file, ACCOUNT_STORE/<user>.json ({"key": int/bool/str}) is used
# (handy for hand-made test states).
# Known keys: a campaign chapter's progress key (last int of its Campaign
# record in campaign.dat, e.g. 78107 = Legacies Chapter 1) -> int, the
# number of scenarios won; 0x1054 -> int->value map (type 14) of per-
# archetype scenario wins (the archetype badges in the Scenarios dialog).
# --------------------------------------------------------------------------
ACCOUNT_STORE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "accounts")


def account_props_path(user):
    return os.path.join(ACCOUNT_STORE, urllib.parse.quote(user, safe="") + ".json")


def account_props(user):
    try:
        with open(account_props_path(user)) as f:
            return {int(k): v for k, v in json.load(f).items()}
    except (OSError, ValueError):
        return {}


def stored_property_set(user):
    try:
        with open(os.path.join(ACCOUNT_STORE, urllib.parse.quote(user, safe="") + ".props"), "rb") as f:
            return f.read()
    except OSError:
        return None


SET_PREFERENCES = CLASS_IDS["AccountCommand_SetPreferences"]


def account_set_preferences(req):
    r = Reader(req)
    r.header(); r.header()
    r.int()                      # accountID
    user = current_user()
    if r.int() != 0 or not user:
        log(f"  SetPreferences: null PropertySet or no user ({user}), ignored")
        return None
    # The client sends only the properties that changed: merge them into the
    # stored set (raw ValueData bytes, so unknown value types survive).
    try:
        update = property_entries(req[r.pos:])
        old = stored_property_set(user)
        entries = property_entries(old) if old else {}
    except (ValueError, IndexError) as e:
        log(f"  SetPreferences: can't decode ({e}), ignored")
        return None
    entries.update(update)
    entries.pop(FEATURE_FLAGS_KEY, None)          # the server adds these at login
    raw = build_property_set(entries)
    os.makedirs(ACCOUNT_STORE, exist_ok=True)
    with open(os.path.join(ACCOUNT_STORE, urllib.parse.quote(user, safe="") + ".props"), "wb") as f:
        f.write(raw)
    log(f"  SetPreferences: {user} changed {list(update)}, stored keys {list(entries)}")
    return None


# AccountCommand_RecordSinglePlayerGame (487, 2 headers): accountID,
# activity (1 begin, 2 end), game type (1 tutorial, 2 scenario, 3 skirmish),
# result (0 at begin, 1 win, 2 loss), turns, unique game id, script name.
RECORD_SP_GAME = CLASS_IDS["AccountCommand_RecordSinglePlayerGame"]


def account_record_sp_game(req):
    r = Reader(req)
    r.header(); r.header()
    _, activity, gtype, result, turns, uid = (r.int() for _ in range(6))
    script = r.str()
    log(f"  single-player game {uid}: {current_user()} "
        f"{({1: 'begin', 2: 'end'}).get(activity, activity)} "
        f"{({1: 'tutorial', 2: 'scenario', 3: 'skirmish'}).get(gtype, gtype)} {script!r} "
        f"result {({0: '-', 1: 'win', 2: 'loss'}).get(result, result)} turns {turns}")
    # A scenario win is followed by SetCampaignStatus, which grants the reward.
    _ctx.won_scenario = script.split("-")[0] if (activity, gtype, result) == (2, 2, 1) else None
    return None


# AccountCommand_SetCampaignStatus (2 headers, client->server, exec is a
# no-op): accountID, campaign progress key (e.g. 78107), status (scenarios
# won), difficulty, CustomInt (70001 seen; from the game's "archetype"
# property), string ("open"/"standard").  Sent by EQMainController's
# game-end code (0x102c486c) after a scenario win, followed by
# SetPreferences with the client's updated PropertySet, which is what we
# store; this one is only logged.
SET_CAMPAIGN_STATUS = CLASS_IDS["AccountCommand_SetCampaignStatus"]


def account_set_campaign_status(req):
    r = Reader(req)
    r.header(); r.header()
    account, campaign, status, difficulty, custom = (r.int() for _ in range(5))
    fmt = r.str()
    log(f"  campaign status: {current_user()} campaign {campaign} status {status} "
        f"difficulty {difficulty} custom {custom} {fmt!r}")
    script = getattr(_ctx, "won_scenario", None)    # kept for the lower-difficulty repeats
    if not script or not current_user():
        return None
    new = grant_scenario_rewards(current_user(), script, difficulty, custom)
    return deliver(new) if new else None


# --------------------------------------------------------------------------
# Scenario reward cards (session 11)
# The client asks for nothing: on a scenario win it sends RecordSinglePlayerGame
# (end, type 2, result 1, script name) and then SetCampaignStatus (difficulty,
# avatar archetype), and the server delivers the reward with
#   S->C SynchronizationCommand_StartDelivery (141, v6, 3 headers):
#        archetype count, new collection mod ID (the client stores it at
#        Complete; must match the next login's Start), bool, deliveryID, transactionID, string
#        transaction source, sourceID, sourceID2, InstanceID list,
#        non-tradable InstanceID list.  Needs the collection synced (sync
#        state 3); adds the instances, shows "Please wait while your product
#        is delivered." (UI event 0x1e).
#   S->C SynchronizationCommand_Complete (deliveryID): saves the collection,
#        closes the dialog (0x1d).
# Which card: tools/re/campaigns.py reads it from the scenario description in
# campaign.dat (some pick by avatar class).  One reward per (scenario, avatar
# archetype, difficulty); Hard (3) gives the foil printing (ID + 300000).
# Difficulty 1 Easy, 2 Medium, 3 Hard.  The client does the "a Medium/Hard win
# also earns the lower difficulties" rule itself: after a Hard win it sends
# SetCampaignStatus for difficulty 3, then 2, then 1, each granted here.
# The client shows a "Delivery" dialog listing each transaction's cards.
# Granted rewards and their instances: ACCOUNT_STORE/<user>.rewards.json;
# the instances are added to the user's collection at login.
# --------------------------------------------------------------------------
SYNC_START_DELIVERY = CLASS_IDS["SynchronizationCommand_StartDelivery"]
REWARD_SERIAL_BASE = 1000          # base collection uses serials 1..16
_reward_table = None


def reward_table():
    global _reward_table
    if _reward_table is None:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "re"))
        from campaigns import scenario_rewards
        _reward_table = scenario_rewards()
        log(f"rewards: {sum(1 for v in _reward_table.values() if v['cards'])} scenarios with reward cards")
    return _reward_table


def rewards_path(user):
    return os.path.join(ACCOUNT_STORE, urllib.parse.quote(user or "", safe="") + ".rewards.json")


def load_rewards(user):
    try:
        with open(rewards_path(user)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"granted": {}, "instances": []}


def grant_scenario_rewards(user, script, difficulty, archetype):
    """Record the rewards for a win; returns the new InstanceIDs."""
    info = reward_table().get(script)
    if not info or not info["cards"]:
        log(f"  rewards: none for scenario {script!r}")
        return []
    card = next((a for a, archs in info["cards"] if archetype in archs), info["cards"][0][0])
    store = load_rewards(user)
    new = []
    for d in [difficulty]:
        key = f"{script}/{archetype}/{d}"
        if key in store["granted"]:
            continue
        aid = card + 300000 if d >= 3 else card
        serial = REWARD_SERIAL_BASE + sum(1 for i in store["instances"] if i[0] == aid) + 1
        inst = [aid, 0, serial]
        store["granted"][key] = inst
        store["instances"].append(inst)
        new.append(tuple(inst))
    if new:
        os.makedirs(ACCOUNT_STORE, exist_ok=True)
        with open(rewards_path(user), "w") as f:
            json.dump(store, f, indent=1)
    log(f"  rewards: {user} won {script!r} ({info['title']}) difficulty {difficulty} "
        f"archetype {archetype}: new {new or 'nothing (already granted)'}")
    return new


def start_delivery(instances, delivery_id, mod_id, source="Scenario Reward"):
    w = sync_frame(SYNC_START_DELIVERY, 6, len(instances), mod_id, 0,
                   delivery_id, delivery_id)
    w.str(source).int(0).int(0)
    w.int(len(instances))
    for a, b, c in instances:
        w.header(INSTANCE_ID, 1).int(a).int(b).int(c)
    w.int(0)                                     # no non-tradables
    return w.frame()


_next_delivery = [100]


def deliver(instances):
    _next_delivery[0] += 1
    d = _next_delivery[0]
    mod = collection_mod_id(current_user())
    return [start_delivery(instances, d, mod), sync_frame(SYNC_COMPLETE, 2, d).frame()]


# --------------------------------------------------------------------------
# Opening products (Collection → Packs → right-click → "Open a deck").
# C→S SynchronizationCommand_ProcessBulkFulfillment (313, v1, 3 headers):
# list of InstanceID (the products to open).  Its execute is a no-op.
# We answer per product: S→C RemoveInstances (143, v1, 3 headers: list of
# InstanceID; execute = SynchronizationService::removeInstances) for the
# product, then StartDelivery + Complete with its contents.  A starter deck's
# contents are data/decks/<product archetype>.eqd.  The removed product and
# the new cards are stored in ACCOUNT_STORE/<user>.rewards.json
# ("removed" / "instances").
# --------------------------------------------------------------------------
SYNC_REMOVE_INSTANCES = CLASS_IDS["SynchronizationCommand_RemoveInstances"]
_card_names = None


def card_name(aid):
    global _card_names
    if _card_names is None:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "re"))
        from cards import card_props
        _card_names = card_props()
    p = _card_names.get(aid)
    return p[1] if p and 1 in p else str(aid)


# Booster packs ("<Set> Booster Pack", archetype S900001 for set S) have no
# contents file: we roll them.  Card property 73 = set, 76 = rarity:
# 70035 Common, 70036 Uncommon, 70037 Rare (others: 70039 fixed/starter?,
# 70046 ?, 70047 tournament packs); loot cards 70042 (EQ) / 70043 (EQII),
# rarer ones 70044 (EQ) / 70045 (EQII); their property 1220 matches the
# account's loot preference (account property 1220: 3 EQ, 2 EQII).
# The real pack layout is unknown; this one is a guess (LON_PACK=C,U,R).
PACK_LAYOUT = [int(x) for x in os.environ.get("LON_PACK", "11,3,1").split(",")]
LOOT_CHANCE = float(os.environ.get("LON_LOOT_CHANCE", "0.2"))   # per pack, replaces a common
FOIL_CHANCE = float(os.environ.get("LON_FOIL_CHANCE", "0.2"))   # per pack, one card made foil
RARITY_COMMON, RARITY_UNCOMMON, RARITY_RARE = 70035, 70036, 70037
LOOT_RARITIES = {2: (70043, 70045), 3: (70042, 70044)}           # by loot preference
LOOT_PREF_KEY = 1220
_set_pools = {}


def set_pool(set_no, rarity):
    """Base printings (no foils, no variants) of a set with a rarity."""
    key = (set_no, rarity)
    if key not in _set_pools:
        card_name(0)                                  # loads _card_names
        _set_pools[key] = sorted(
            a for a, p in _card_names.items()
            if a >= 100000000 and (a % 1000000) // 100000 not in (3, 4) and 300 not in p
            and p.get(73) == set_no and p.get(76) == rarity)
    return _set_pools[key]


def loot_preference(user):
    raw = stored_property_set(user)
    if raw:
        v = property_entries(raw).get(LOOT_PREF_KEY)
        if v:
            pref = read_value_data(Reader(v))
            if pref in LOOT_RARITIES:
                return pref
    return 2                                          # the client's default: EQII


def roll_booster(set_no, user):
    picks = []
    for rarity, n in zip((RARITY_COMMON, RARITY_UNCOMMON, RARITY_RARE), PACK_LAYOUT):
        pool = set_pool(set_no, rarity)
        if pool:
            picks += [random.choice(pool) for _ in range(n)]
    if not picks:
        return None
    if random.random() < LOOT_CHANCE:
        common, rare = LOOT_RARITIES[loot_preference(user)]
        pool = set_pool(set_no, rare) if random.random() < 0.2 else []
        pool = pool or set_pool(set_no, common)
        if pool:
            picks[0] = random.choice(pool)
    if random.random() < FOIL_CHANCE:
        i = random.randrange(len(picks))
        if _card_names[picks[i]].get(76) in (RARITY_COMMON, RARITY_UNCOMMON, RARITY_RARE):
            picks[i] += 300000                        # foils have no record of their own
    return picks


def product_contents(aid, user=None):
    """Archetype IDs a product opens into, or None if unknown."""
    path = f"{DECK_DIR}/{aid}.eqd"
    if os.path.exists(path):
        return deck_archetypes(str(aid))
    if aid % 1000000 == 900001 and aid >= 1000000:
        return roll_booster(aid // 1000000, user)
    return None


def next_serial(store, aid):
    return REWARD_SERIAL_BASE + sum(1 for i in store["instances"] if i[0] == aid) + 1


def sync_process_bulk_fulfillment(req):
    r = Reader(req)
    for _ in range(3):
        r.header()
    products = []
    for _ in range(r.int()):
        r.header()
        products.append((r.int(), r.int(), r.int()))
    user = current_user()
    store = load_rewards(user)
    store.setdefault("removed", [])
    owned = set(user_collection(user))
    frames = []
    for p in products:
        contents = product_contents(p[0], user)
        if p not in owned or contents is None:
            log(f"  open: {p} {card_name(p[0])!r}: {'not owned' if p not in owned else 'contents unknown'}, ignored")
            continue
        new = []
        for aid in contents:
            inst = [aid, 0, next_serial(store, aid)]
            store["instances"].append(inst)
            new.append(tuple(inst))
        store["removed"].append(list(p))
        owned.discard(p)
        os.makedirs(ACCOUNT_STORE, exist_ok=True)
        with open(rewards_path(user), "w") as f:
            json.dump(store, f, indent=1)
        log(f"  open: {user} opened {p} {card_name(p[0])!r}: {len(new)} cards")
        w = sync_frame(SYNC_REMOVE_INSTANCES, 1, 1)
        w.header(INSTANCE_ID, 1).int(p[0]).int(p[1]).int(p[2])
        frames.append(w.frame())
        _next_delivery[0] += 1
        d = _next_delivery[0]
        frames.append(start_delivery(new, d, collection_mod_id(user), source=card_name(p[0])))
        frames.append(sync_frame(SYNC_COMPLETE, 2, d).frame())
    return frames or None


def add_groups(account_id, lobbies):
    w = Writer()
    for _ in range(3):
        w.header(ADD_GROUPS, 1)
    w.int(account_id).int(len(lobbies))
    for obj in lobbies:
        w.buf += obj
    return w.frame()


def join_lobby(account_id, group_id, role=0, name="", gender=0):
    # v4: groupID, roleType, password, (v3) list, (v4) accountName, properties, gender
    w = Writer()
    for _ in range(3):
        w.header(JOIN, 4)
    w.int(account_id).int(group_id).int(role).str("").int(0).str(name)
    property_set(w).int(gender)
    return w.frame()


def change_lobby_display(account_id, group_id):
    w = Writer()
    for _ in range(3):
        w.header(CHANGE_LOBBY_DISPLAY, 1)
    w.int(account_id).int(group_id)
    return w.frame()


# --------------------------------------------------------------------------
# Shared lobby state.  Every Join/Leave is broadcast so all clients see each
# other; a client that logs in first gets the current matches and members.
# --------------------------------------------------------------------------
_account_names = {}   # accountID -> name (logged-in accounts only)
_seen_names = {}      # accountID -> name, kept after logout (logs)
_account_conns = {}   # accountID -> socket
_members = {}         # groupID -> {accountID: role}
_match_frames = {}    # groupID -> AddGroups frame announcing that match
_match_props = {}    # groupID -> match PropertySet (dict)
_ready = {}           # groupID -> {accountID: ready}


def add_member(group, account, role):
    _members.setdefault(group, {})[account] = role


def remove_member(group, account):
    _members.get(group, {}).pop(account, None)
    _ready.get(group, {}).pop(account, None)
    if group in _match_frames and not _members.get(group):
        log(f"  match {group} is empty, removed")
        # TODO: tell clients the match is gone (LobbyCommand_RemoveGroups?)


def enter_lobby(account_id, user):
    _account_names[account_id] = user
    _seen_names[account_id] = user
    if user.startswith(GAMESERVER_USER):
        gameserver_logged_in(account_id, user)
    # What the others see: this account appears and joins the main lobby.
    broadcast([introduce_account(account_id, user),
               join_lobby(account_id, MAIN_LOBBY_ID, name=user)], exclude=current_conn())
    # What the new client gets: itself, the lobbies, existing matches and
    # members, then its own join + the lobby screen.
    out = [introduce_account(account_id, user),
           add_groups(account_id, [lobby_object(g) for g in [MAIN_LOBBY_ID] + EXTRA_LOBBY_IDS]
                      + [tourney_queue_group(g) for g in _tourney_queues]
                      + tournament_test_groups())]
    out += list(_match_frames.values())
    for other, name in _account_names.items():
        if other != account_id:
            out.append(introduce_account(other, name))
    for group, members in _members.items():
        for other, role in members.items():
            out.append(join_lobby(other, group, role=role, name=_account_names.get(other, "")))
    add_member(MAIN_LOBBY_ID, account_id, 0)
    out += [join_lobby(account_id, MAIN_LOBBY_ID, name=user),
            change_lobby_display(account_id, MAIN_LOBBY_ID)]
    return out


# --------------------------------------------------------------------------
# Keepalive.  NetworkCommand_Ping is one header + a "spoof" int.  Receiving
# one resets the client's no-traffic counter (ClientApplication +0x5c), which
# otherwise fires a timeout at 60, so we just echo it.
# --------------------------------------------------------------------------
PING = CLASS_IDS["NetworkCommand_Ping"]


def network_ping(req):
    r = Reader(req)
    r.header()
    spoof = r.int()
    return Writer().header(PING, 1).int(spoof).frame()


# --------------------------------------------------------------------------
# Lobby chat.  LobbyCommand_SendText (v4): H H H, accountID, groupID,
# targetUserID, disposition, text, isQuickChat, chatID, localeID.  The client
# only shows a line once the server sends it back, so relay it unchanged to
# every connected client.
# --------------------------------------------------------------------------
SEND_TEXT = CLASS_IDS["LobbyCommand_SendText"]
_main_conns = set()
_main_lock = threading.Lock()


def lobby_send_text(req):
    r = Reader(req)
    for _ in range(3):
        r.header()
    account, group, target, disposition, text = r.int(), r.int(), r.int(), r.int(), r.str()
    log(f"  SendText account={account} group={group} target={target} "
        f"disposition={disposition} text={text!r}")
    if DEBUG_CHAT and text.startswith("!gse "):
        # debug: "!gse TYPE [explanation]" -> GameServiceError to the sender
        typ, _, why = text[5:].partition(" ")
        log(f"  debug: GameServiceError type {typ} {why!r} to {account}")
        return game_service_error(account, group, int(typ), why)
    if disposition == 0:
        # Private message (SendTextToAccount).  Only the target may get it:
        # the match dialog qFatal()s on one ("Got a SendTextToAccount display
        # action! Why?"), killing the client.
        conn = _account_conns.get(target)
        if conn is None:
            log("  private message to unknown account, dropped")
            return None
        conn.sendall(struct.pack(">I", len(req)) + bytes(req))
        log(f"  delivered privately to {target}")
        return None
    return relay(req)


def relay(req):
    """Send a client's command payload unchanged to every connected client."""
    broadcast([struct.pack(">I", len(req)) + bytes(req)])
    return None


def relay_game(req, game_id):
    """Forward an in-game command unchanged to the game's other players.
    The rules engine runs in every client, so most game commands are moves the
    server only passes on.  game_id comes from the route prefix (third value);
    if that is 0, use the match the sender is in."""
    sender = getattr(_ctx, "account", None)
    if sender in _gameservers:
        # a game server runs several games: each command names its own
        game_id = cmd_game_id(req) or game_id
    elif sender in _active_game:
        # tournament games are launched on the tournament group, so the
        # route's ID isn't the game's: use the game the sender is playing
        game_id = _active_game[sender]
    elif game_id not in _game_players and game_id not in _members:
        game_id = next((g for g, m in _game_players.items() if sender in m), None)
    members = game_players(game_id)
    if peek_class(req) == END_GAME:
        # the authority's game-over report (host, see authority_game_lost):
        # playerID = the losing player.  Executing it would end a client's
        # game, so it is never relayed.
        r = Reader(req)
        for _ in range(3):
            r.header()
        loser = r.int()
        log(f"  EndGame from {sender} (game {game_id}): player {loser} lost")
        _games_over.add(game_id)
        if game_id in _gs_game.get(sender, ()):
            _gs_game[sender].discard(game_id)
            log(f"  game server {sender} done with game {game_id} "
                f"({len(_gs_game[sender])} still running)")
            gs_queue_run()
        tourney_result(game_id, loser, "game over")
        return
    target = authority_target(req)
    gs = gameserver_for(game_id)
    if gs is not None and sender == gs:
        acc = members[target - 1] if target and 0 < target <= len(members) else None
        targets = [acc] if acc is not None else []
        log(f"  game server -> player {target}: {class_name(peek_class(req))} to {targets}")
    elif gs is not None and target is None:
        targets = [gs] + ([a for a in members if a != sender] if GS_RELAY else [])
    elif target is not None:
        # Sent by the authority client (host --authority) on behalf of the
        # server: deliver to that player only; copies for the authority
        # itself are dropped (its engine already did the work).
        acc = members[target - 1] if 0 < target <= len(members) else None
        targets = [acc] if acc is not None and acc != sender else []
        log(f"  authority -> player {target}: {class_name(peek_class(req))} to {targets}")
    else:
        targets = [a for a in members if a != sender]
    frame = struct.pack(">I", len(req)) + bytes(req)
    for a in targets:
        c = _account_conns.get(a)
        if c:
            try:
                c.sendall(frame)
            except OSError:
                pass
    log(f"  relayed {class_name(peek_class(req))} from {sender} to {targets} (game {game_id})")
    game_end_check(req, game_id, sender)


# GameCommand_ConcedeGame (160, 3 headers): GameCommand base (playerID = the
# player who concedes), int (seen 0).  Sent by "Concede Game" / "Concede All
# Games in this Match" (game menu, after a Yes); relayed, the others get the
# Victory screen.  A normal game end (avatar defeated, four quests) sends
# nothing: every client's engine decides it locally.  The authority host
# reports it with a GameCommand_EndGame (471: GameCommand base with playerID
# = the loser, v3 bool) that relay_game consumes.  The client never sends
# EndGame or GameOverReached (383) by itself (only factory-built on receipt).
CONCEDE_GAME = CLASS_IDS["GameCommand_ConcedeGame"]
# With a game server: also pass each player's move straight on to the other
# players (off by default: the server's engine relays them itself if it does).
GS_RELAY = bool(os.environ.get("LON_GS_RELAY"))
END_GAME = CLASS_IDS["GameCommand_EndGame"]
GAME_END_CLASSES = {CLASS_IDS["GameCommand_EndGame"], CLASS_IDS["GameCommand_GameOverReached"]}


def game_end_check(req, game_id, sender):
    cid = peek_class(req)
    if cid != CONCEDE_GAME and cid not in GAME_END_CLASSES:
        return
    r = Reader(req)
    for _ in range(3):
        r.header()
    player, game = r.int(), r.int()
    rest = req[r.pos:]
    log(f"  game end? {class_name(cid)} player={player} game={game} rest={bytes(rest).hex()}")
    if cid == CONCEDE_GAME:
        players = game_players(game_id)
        seat = players.index(sender) + 1 if sender in players else player
        _games_over.add(game_id)
        tourney_result(game_id, seat, "concede")


# --------------------------------------------------------------------------
# Disconnects in a running game.
# * A player's connection drops: the server concedes for them.  A forged
#   GameCommand_ConcedeGame (own level v3: + int, 0 = this game; execute
#   calls Game slot 113 with the playerID, slot 114 if the int is nonzero)
#   goes where that player's moves would have gone: to the game's game
#   server, whose engine ends the game, passes the concede on (Victory for
#   the others) and reports EndGame, which frees it; without a game server,
#   to the other players (the authority's engine ends it and reports).
# * A game server's connection drops: nobody can decide the game.  The
#   players get a GameCommand_EndGame (own level v3: + int "bool", 0): on a
#   client its execute calls Game slot 3 = EQGame::forceEndGame (0x10261220),
#   "The administrator has ended this game!" with an OK button (skipped on a
#   server or when the game is already over).  A tournament game is voided:
#   no win or loss for either player.
# --------------------------------------------------------------------------
_games_over = set()   # gameIDs that ended (EndGame, concede, forfeit, abort)


def concede_frame(player, game, all_games=0):
    w = Writer()
    w.header(CONCEDE_GAME, 3).header(CONCEDE_GAME, 2).header(CONCEDE_GAME, 1)
    w.int(player).int(game).int(0).int(0).int(0)   # GameCommand v2: int64 0, empty map
    w.int(all_games)
    return w.frame()


def end_game_frame(game, player=0):
    w = Writer()
    w.header(END_GAME, 3).header(END_GAME, 2).header(END_GAME, 1)
    w.int(player).int(game).int(0).int(0).int(0)
    w.int(0)
    return w.frame()


def live_game_of(account):
    """The game `account` is playing right now (seat in it), or None."""
    game = _active_game.get(account)
    if game is not None and game not in _games_over:
        return game
    for g, players in _game_players.items():
        if account in players and g not in _games_over:
            return g
    return None


def send_to(accounts, frame):
    for a in accounts:
        c = _account_conns.get(a)
        if c:
            try:
                c.sendall(frame)
            except OSError:
                pass


def forfeit_game(account, how="disconnect"):
    """`account` left a running game: concede it for them."""
    game = live_game_of(account)
    if game is None:
        return
    players = game_players(game)
    seat = players.index(account) + 1
    gs = gameserver_for(game)
    others = [a for a in players if a != account]
    targets = [gs] if gs is not None else others
    _games_over.add(game)
    if gs_queue_drop(game):
        log(f"  *** game {game}: {_account_names.get(account, account)} left while it waited for a game server")
    elif game not in _decks_sent:
        # the game never started (no decks yet): nothing to concede in the
        # engines; abort it for the others, free its game server
        log(f"  *** game {game}: {_account_names.get(account, account)} left before the start; aborted")
        send_to(others, end_game_frame(game))
        if gs is not None:
            gameserver_reset(gs, game)
    else:
        log(f"  *** game {game}: {_account_names.get(account, account)} (seat {seat}) {how}; "
            f"conceding for them -> {targets}")
        send_to(targets, concede_frame(seat, game))
        if gs is not None:
            _gs_watch(gs, game)
    tourney_result(game, seat, how)


GS_FREE_WAIT = float(os.environ.get("LON_GS_FREE_WAIT", "30"))


def _gs_watch(gs, game):
    """After a forfeit the game server's EndGame should free it soon; if it
    doesn't, give up on it (see gameserver_reset)."""
    def check():
        with _state_lock:
            if game in _gs_game.get(gs, ()):
                log(f"  *** game server {gs} sent no EndGame for game {game} "
                    f"within {GS_FREE_WAIT:.0f} s")
                gameserver_reset(gs, game)
    threading.Timer(GS_FREE_WAIT, check).start()


def gameserver_reset(gs, game):
    """A game server stuck in a game nobody plays any more.  Its engine can't
    be told to drop the game, so it leaves the pool and its launcher (if
    one runs it) restarts it; otherwise it is disconnected."""
    _gs_game.get(gs, set()).discard(game)
    if _gs_game.get(gs):
        # it runs other games: let them finish, just forget this one (its
        # EQGame stays in the game server until that process restarts)
        log(f"  *** game server {gs}: game {game} written off; {len(_gs_game[gs])} other(s) still running")
        return
    _gameservers.discard(gs)
    log(f"  *** game server {gs} taken out of the pool (stuck in game {game})")
    if launcher_restart(_seen_names.get(gs)):
        return
    c = _account_conns.get(gs)
    if c:
        try:
            c.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def gameserver_gone(gs):
    """A game server disconnected: abort its game for the players."""
    _gameservers.discard(gs)
    games = _gs_game.pop(gs, set())
    log(f"  game server {gs} left the pool ({len(_gameservers)} left)")
    for game in sorted(games):
        if game in _games_over:
            continue
        _games_over.add(game)
        players = game_players(game)
        log(f"  *** game {game}: its game server {gs} is gone; aborting it for {players}")
        send_to(players, end_game_frame(game))
        # the group must exist on the client (assert in its execute otherwise)
        send_to(players, game_service_error(players[0], _game_group.get(game, game), GSE_GS_CRASHED))
        tourney_void(game, "game server lost")
    gs_queue_run()


# The authority client (LoNHost --authority) tags the commands its server
# half sends: GameCommand int64 (right after playerID, gameID) = target
# player ID + AUTHORITY_MARK.
AUTHORITY_MARK = 0x4C4F4E


def cmd_game_id(req):
    """gameID of a GameCommand (after the headers and playerID), or None."""
    try:
        r = Reader(req)
        first = r.int()
        r.int()
        while True:
            pos = r.pos
            if r.int() != first:
                r.pos = pos
                break
            r.int()
        r.int()
        return r.int()
    except IndexError:
        return None


def authority_target(req):
    """Target player ID of a tagged GameCommand, or None."""
    try:
        r = Reader(req)
        first = r.int()
        r.int()
        while True:                       # one header per class level
            pos = r.pos
            if r.int() != first:
                r.pos = pos
                break
            r.int()
        r.int(), r.int()                  # playerID, gameID
        lo, hi = r.int(), r.int()
    except IndexError:
        return None
    if hi == AUTHORITY_MARK:
        return lo
    if lo == AUTHORITY_MARK:
        return hi
    return None


_ctx = threading.local()
_state_lock = threading.RLock()   # handlers share lobby state; run them one at a time


def current_conn():
    return getattr(_ctx, "conn", None)


def broadcast(frames, exclude=None):
    """Send framed messages to every main-server client (except `exclude`)."""
    with _main_lock:
        conns = [c for c in _main_conns if c is not exclude]
    for c in conns:
        for f in frames:
            try:
                c.sendall(f)
            except OSError:
                break
    log(f"  sent {', '.join(class_name(peek_class(f[4:])) for f in frames)} "
        f"to {len(conns)} client(s)")


# --------------------------------------------------------------------------
# LobbyCommand_ChangeStatus (137): H H H, accountID, status.  Sent with
# status 2 once the lobby screen is up.  On receipt the client posts UI event
# 0x19 (accountID, status) to update the user list, so broadcast it.
# --------------------------------------------------------------------------
CHANGE_STATUS = CLASS_IDS["LobbyCommand_ChangeStatus"]


def lobby_change_status(req):
    r = Reader(req)
    for _ in range(3):
        r.header()
    account, status = r.int(), r.int()
    log(f"  ChangeStatus account={account} status={status}")
    return relay(req)


# --------------------------------------------------------------------------
# LobbyCommand_Join from the client (e.g. clicking Casual Games on the home
# screen): v4, accountID, groupID, roleType (1), password, list, name (empty),
# PropertySet, gender.  Answer with the server's Join (name filled in) and
# ChangeLobbyDisplay, which opens the lobby screen.
# --------------------------------------------------------------------------
_lobby_ids = {MAIN_LOBBY_ID, *EXTRA_LOBBY_IDS, *_tourney_queues}


def lobby_join(req):
    r = Reader(req)
    for _ in range(3):
        _, version = r.header()
    account, group, role, password = r.int(), r.int(), r.int(), r.str()
    choice = [r.int() for _ in range(r.int())] if version >= 3 else []
    log(f"  Join v{version} account={account} group={group} role={role} password={password!r}"
        + (f" list={choice}" if choice else ""))
    if group in _tourney_queues:
        return tourney_join(account, group, role, choice)
    if group == TOURNAMENT_LOBBY_ID:
        tourney_back_in_lobby(account)
    if group not in _lobby_ids:
        log("  unknown group, ignored")
        return None
    name = _account_names.get(account, f"user{account}")
    add_member(group, account, role)
    broadcast([join_lobby(account, group, role=role, name=name)])
    if group in _match_frames:
        return None          # the Join itself opens the match dialog
    return [change_lobby_display(account, group)]


def tourney_join(account, group, role, fee_choice):
    """A player joins a tournament queue.  Without the entry fee the Join is
    refused (SystemMessage); otherwise echo it (opens the Tournament Queue
    window) and start the tournament once the queue is full."""
    q = _tourney_queues[group]
    name = _account_names.get(account, f"user{account}")
    # Join's list = the archetypes of the Entry Choices pick (the dropdown's
    # item data is the archetype; default: the first choice)
    fee = next(([f] for f in q["fee"] if f[0] in fee_choice), q["fee"][:1])
    if q["fee"] and not owns_fee(name, fee):
        log(f"  tournament queue {group}: {name} lacks the entry fee {fee}, refused")
        conn = _account_conns.get(account)
        if conn:
            conn.sendall(system_message(
                f"You need {fee_text(fee)} to enter the {q['title']} tournament."))
        _match_decks.get(group, {}).pop(account, None)
        return None
    if any(account in t["players"] and not t["done"] for t in _tourneys.values()):
        log(f"  tournament queue {group}: {name} is already playing a tournament, refused")
        return None
    add_member(group, account, role)
    q.setdefault("chosen_fee", {})[account] = fee
    log(f"  tournament queue {group} {q['title']!r}: {name} joined with fee {fee_choice} -> {fee}, "
        f"{len(_members[group])}/{q['players']}")
    broadcast([join_lobby(account, group, role=role, name=name)])
    if len(_members[group]) >= q["players"]:
        threading.Timer(3.0, tourney_start_locked, args=(group,)).start()
    return None


# Notices to one player go out as a chat line in the Tournaments lobby
# (LobbyCommand_SendText v4, disposition 1 = group chat; sender account 0).
# Don't use NetworkCommand_SystemMessage (136): the client answers it with a
# modal "System Message" box saying "60 seconds have elapsed without a
# response from the server..." (not our text), which also blocks the next
# game launch.
def system_message(text, group=TOURNAMENT_LOBBY_ID):
    w = Writer()
    for _ in range(3):
        w.header(SEND_TEXT, 4)
    # accountID, groupID, targetUserID, disposition, text, isQuickChat, chatID, localeID
    return w.int(0).int(group).int(0).int(1).str(text).int(0).int(0).int(0).frame()


def fee_text(fee):
    return " and ".join(f"{n} {card_name(a)}" for a, n in fee)


def owns_fee(user, fee):
    owned = user_collection(user)
    return all(sum(1 for i in owned if i[0] == a) >= n for a, n in fee)


# --------------------------------------------------------------------------
# Tournament play (session 14).  When a queue fills, a tournament starts:
#   * a tournament group (LON_TOURNEY_GROUP_TYPE, default 8; type 7 = draft/
#     sealed with deck building) is added under lobby 5 and the players are
#     joined to it; it shows under "Started Tournaments" with the status the
#     client derives from UpdateTournament's round and sub-state;
#   * each round, players are paired by points (Swiss, no rematches where
#     possible; an odd player out gets a bye = a win).  Each pairing plays a
#     game with its own game ID, launched on the tournament group;
#   * a game ends by GameCommand_ConcedeGame (or the authority's end-of-game
#     command, see game_end_check); once every game of the round is done and
#     the players are back on the Tournaments screen, DisplayStats shows the
#     standings and the next round starts;
#   * after the last round: final standings, prizes (LON_TOURNEYS prize per
#     place), UpdateTournament round -1 ("Finished").
#
# LobbyCommand_UpdateTournament (293, 3 headers): accountID, groupID,
#   tournamentID, list of (int, int, int) (standings: account, opponent, points),
#   round (Lobby+0x70; -1 = "Finished"), sub-state (Lobby+0x74).  Event 0x48.
# LobbyCommand_SetTournament (299): accountID, tournamentID, round,
#   duration (s; > 0 starts the round timer), groupID -> LobbyManager
#   0x1006b560 -> event 0x4c -> WATournamentManager updateTournamentTimer.
# LobbyCommand_DisplayStats (292): accountID, groupID, tournamentID, round,
#   list of (int, int, int), message, duration, string, map<int, string>
#   -> event 0x47 -> WATournamentResultsDialog (tournamentresults.ui); also
#   sets the timer like SetTournament.
# LobbyCommand_StartTournamentMsg (460): accountID, int, int -> event 0xb3
#   -> WAMainWindow "StartTournamentMessage" box titled "Tournament".
# --------------------------------------------------------------------------
UPDATE_TOURNAMENT = CLASS_IDS["LobbyCommand_UpdateTournament"]
SET_TOURNAMENT = CLASS_IDS["LobbyCommand_SetTournament"]
DISPLAY_STATS = CLASS_IDS["LobbyCommand_DisplayStats"]
START_TOURNAMENT_MSG = CLASS_IDS["LobbyCommand_StartTournamentMsg"]
TOURNEY_GROUP_TYPE = int(os.environ.get("LON_TOURNEY_GROUP_TYPE", "8"))
TOURNEY_ROUND_SECONDS = int(os.environ.get("LON_TOURNEY_ROUND_SECONDS", "3000"))
TOURNEY_SUBSTATE = int(os.environ.get("LON_TOURNEY_SUBSTATE", "5"))
TOURNEY_WIN_POINTS = int(os.environ.get("LON_TOURNEY_WIN_POINTS", "1"))
TOURNEY_MEMBER_ROLE = int(os.environ.get("LON_TOURNEY_ROLE", "3"))
_tourneys = {}        # tournament group ID -> state (see tourney_start)
_tourney_games = {}   # gameID -> dict(t=tournament group, players [a, b], done)
_active_game = {}     # accountID -> gameID being played
_next_tourney = [400]
_next_game = [1000]


# LobbyCommand_GameServiceError (138, 3 headers): accountID, groupID (must be a
# group the client knows: its execute asserts otherwise), type,
# explanation (string, not shown).  Execute posts UI event 0x1a, which shows
# a modal "Error" box with the text of message code type - 1 from the
# client's message factory (0x1046c955, switch over codes 0-0x97; tried live):
# type 1 "Authentication Failure...", 2 "Connection Failure... temporarily
# unreachable", 3 "Connection to game service failed...", 4 "Lost connection
# to game service.", 26 "The game server has crashed.", 27 "The game server
# has been stopped.", 28 "Sorry, all game servers are currently down.",
# 29 "The lobby server has crashed.".  Its dump only names 2/3/4
# (Connection / Game Service Login / Game Lost Service).
GAME_SERVICE_ERROR = CLASS_IDS["LobbyCommand_GameServiceError"]
GSE_CONNECTION, GSE_LOGIN, GSE_LOST_SERVICE = 2, 3, 4
GSE_GS_CRASHED, GSE_GS_STOPPED, GSE_ALL_DOWN = 26, 27, 28
DEBUG_CHAT = bool(os.environ.get("LON_DEBUG_CHAT"))


def game_service_error(account, group, typ, why=""):
    w = lobby_cmd(GAME_SERVICE_ERROR, account)
    w.int(group).int(typ).str(why)
    return w.frame()


def lobby_cmd(cid, account, version=1):
    w = Writer()
    for _ in range(3):
        w.header(cid, version)
    return w.int(account)


def standings_list(w, t):
    """The (int, int, int) list of UpdateTournament / DisplayStats: player,
    this round's opponent (0 = none/bye), points.  The results dialog shows
    the columns Pts, Player, Opponent and "Your Score" from it."""
    standings = tourney_standings(t)
    w.int(len(standings))
    for a, wins, _ in standings:
        opp = t["opponents"][a][-1] if t["opponents"][a] else None
        w.int(a).int(opp or 0).int(wins * TOURNEY_WIN_POINTS)
    return standings


def update_tournament(t, account=0):
    w = lobby_cmd(UPDATE_TOURNAMENT, account)
    w.int(t["group"]).int(t["group"])
    standings_list(w, t)
    w.int(t["round"] if not t["done"] else -1).int(t["substate"])
    return w.frame()


def set_tournament(t, duration, account=0):
    w = lobby_cmd(SET_TOURNAMENT, account, 2)   # groupID is read from v2 on
    return w.int(t["group"]).int(t["round"]).int(duration).int(t["group"]).frame()


def display_stats(t, message=0, duration=0, account=0):
    w = lobby_cmd(DISPLAY_STATS, account, 2)   # the name map is read from v2 on
    w.int(t["group"]).int(t["group"]).int(t["round"])
    standings = standings_list(w, t)
    w.int(message).int(duration).str(t["title"])
    w.int(len(standings))
    for a, _, _ in standings:
        w.int(a).str(_account_names.get(a, f"user{a}"))
    return w.frame()


def start_tournament_msg(t, account=0):
    return lobby_cmd(START_TOURNAMENT_MSG, account).int(t["group"]).int(t["round"]).frame()


# LobbyCommand_InfoEnumMessage (296, 3 headers): accountID, message enum,
# Arg1, Arg2 (nullable ValueData: int 0 + object, or int 1 = null).  The
# client turns the enum into text (WAMessageFactory 0x1046c340) and shows it
# in the lobby chat.  Tournament ones: 15 "%1 has dropped from tournament:
# %2", 16 "You have dropped from tournament: %1", 17 "Tournament begins
# now.", 18 "Next round starts in 2 minutes.", 19 "Matchups for round: %1",
# 20 "Final Standings.", 23 "%1 has conceded the match.", 30 "Tournament %1
# has begun. Please wait while the tournament matches play".
INFO_ENUM = CLASS_IDS["LobbyCommand_InfoEnumMessage"]
INFO_DROPPED_OTHER, INFO_DROPPED_YOU, INFO_TOURNEY_BEGINS, INFO_MATCHUPS, INFO_FINAL = 15, 16, 17, 19, 20


def info_enum(msg, *args, account=0):
    w = lobby_cmd(INFO_ENUM, account).int(msg)
    for i in range(2):
        if i < len(args) and args[i] is not None:
            w.int(0)
            write_value_data(w, 2 if isinstance(args[i], int) else 3, args[i])
        else:
            w.int(1)
    return w.frame()


def tourney_standings(t):
    """[(account, wins, losses)], best first (wins, then fewer losses, then
    opponents' wins)."""
    def opp_wins(a):
        return sum(t["wins"][o] for o in t["opponents"][a] if o is not None)
    order = sorted(t["players"], key=lambda a: (-t["wins"][a], t["losses"][a], -opp_wins(a)))
    return [(a, t["wins"][a], t["losses"][a]) for a in order]


def tourney_send(t, frames):
    for a in t["players"]:
        if a in t["dropped"]:
            continue
        conn = _account_conns.get(a)
        if conn:
            for f in frames:
                try:
                    conn.sendall(f)
                except OSError:
                    break


def take_fee(account, fee):
    """Remove the entry fee (archetype, count) from a player's collection:
    RemoveInstances to the client, stored in <user>.rewards.json "removed"."""
    user = _account_names.get(account)
    store = load_rewards(user)
    store.setdefault("removed", [])
    owned = user_collection(user)
    taken = []
    for arch, n in fee:
        have = [i for i in owned if i[0] == arch and i not in taken]
        if len(have) < n:
            log(f"  fee: {user} owns {len(have)} of {arch}, needs {n}")
            return None
        taken += have[:n]
    store["removed"] += [list(i) for i in taken]
    with open(rewards_path(user), "w") as f:
        json.dump(store, f, indent=1)
    w = sync_frame(SYNC_REMOVE_INSTANCES, 1, len(taken))
    for a, b, c in taken:
        w.header(INSTANCE_ID, 1).int(a).int(b).int(c)
    log(f"  fee: took {taken} from {user}")
    return w.frame()


def tourney_start_locked(group):
    with _state_lock:
        tourney_start(group)


def tourney_start(queue):
    """The queue is full: take the fees, open the tournament group, start
    round 1."""
    q = _tourney_queues[queue]
    players = list(_members.get(queue, {}))[:q["players"]]
    if len(players) < q["players"]:
        return
    log(f"  *** tournament queue {queue} full: {players}, starting")
    paid = []
    for a in players:
        frame = take_fee(a, q.get("chosen_fee", {}).get(a, q["fee"][:1])) if q["fee"] else b""
        conn = _account_conns.get(a)
        if frame is None:
            if conn:
                conn.sendall(system_message("You no longer have the entry fee; left the queue."))
            continue
        if frame and conn:
            conn.sendall(frame)
        paid.append(a)
    for a in players:
        remove_member(queue, a)
    broadcast([leave_frame(a, queue) for a in players])
    if len(paid) < 2:
        log(f"  tournament queue {queue}: only {len(paid)} paid, not started")
        return
    _next_tourney[0] += 1
    gid = _next_tourney[0]
    decks = {a: _match_decks.get(queue, {}).get(a) for a in paid}
    _match_decks.pop(queue, None)
    t = _tourneys[gid] = dict(
        group=gid, queue=queue, title=q["title"], format=q["format"], rounds=q["rounds"],
        prizes=q["prizes"], guaranteed=q["guaranteed"], players=paid, decks=decks, round=0, substate=TOURNEY_SUBSTATE,
        wins={a: 0 for a in paid}, losses={a: 0 for a in paid},
        opponents={a: [] for a in paid}, games=[], waiting=set(), done=False,
        dropped=set())
    props = {4006: q["title"], 4009: q["format"], 4008: len(paid), 4050: q["rounds"],
             4053: gid}
    _lobby_ids.add(gid)
    _match_frames[gid] = add_groups(0, [lobby_object_with_props(gid, TOURNAMENT_LOBBY_ID,
                                                                TOURNEY_GROUP_TYPE, props)])
    broadcast([_match_frames[gid]])
    # Joining a tournament group switches the client's screen by group type
    # and draft state (Lobby+0x48, only set by LobbyCommand_SetDraft): type 8
    # with state <= 4 -> screen 9 (Deck Builder: sealed deck building), type 7
    # -> screen 8 (state < 5) or 9 (state 5).  Members with role 3 are skipped
    # (WALobbyManager 0x10453622), which is what a constructed event wants.
    role = TOURNEY_MEMBER_ROLE
    for a in paid:
        add_member(gid, a, role)
    broadcast([join_lobby(a, gid, role=role, name=_account_names.get(a, "")) for a in paid])
    # The client makes a group it joins its "current lobby" (LobbyManager
    # +0xac), and InfoEnumMessage text only reaches the chat whose group is
    # the current lobby, so point it back at the Tournaments lobby.
    for a in paid if os.environ.get("LON_TOURNEY_CLD", "1") == "1" else []:
        conn = _account_conns.get(a)
        if conn:
            conn.sendall(change_lobby_display(a, TOURNAMENT_LOBBY_ID))
    log(f"  *** tournament {gid} {q['title']!r}: {[_account_names.get(a) for a in paid]}, "
        f"{q['rounds']} round(s)")
    tourney_next_round(t)


def swiss_pairs(t):
    """Pair by standing; avoid rematches when possible; the lowest player
    without a bye yet gets the bye when the count is odd."""
    order = [a for a, _, _ in tourney_standings(t) if a not in t["dropped"]]
    bye = None
    if len(order) % 2:
        had = {a for a in order if None in t["opponents"][a]}
        bye = next((a for a in reversed(order) if a not in had), order[-1])
        order.remove(bye)

    def pair(rest):
        if not rest:
            return []
        a = rest[0]
        for b in rest[1:]:
            if b not in t["opponents"][a]:
                sub = pair([x for x in rest[1:] if x != b])
                if sub is not None:
                    return [(a, b)] + sub
        return None
    pairs = pair(order) or [(order[i], order[i + 1]) for i in range(0, len(order), 2)]
    return pairs, bye


def tourney_next_round(t):
    t["round"] += 1
    pairs, bye = swiss_pairs(t)
    log(f"  *** tournament {t['group']} round {t['round']}/{t['rounds']}: "
        f"{[(_account_names.get(a), _account_names.get(b)) for a, b in pairs]}"
        + (f", bye {_account_names.get(bye)}" if bye else ""))
    if bye is not None:
        t["wins"][bye] += 1
        t["opponents"][bye].append(None)
        if os.environ.get("LON_TOURNEY_BYE_MSG", "1") == "1":
            conn = _account_conns.get(bye)
            if conn:
                # no InfoEnum has free text (every template is fixed), so this
                # stays a chat line; sender 0 shows as "[*speaker*]"
                conn.sendall(system_message(f"Round {t['round']}: you have a bye (counts as a win)."))
    notices = [info_enum(INFO_TOURNEY_BEGINS)] if t["round"] == 1 else []
    notices.append(info_enum(INFO_MATCHUPS, str(t["round"])))
    tourney_send(t, notices + [update_tournament(t), set_tournament(t, TOURNEY_ROUND_SECONDS)])
    # StartTournamentMsg opens a box that waits for the game to launch; a
    # player who gets no game (bye) sees "60 seconds have elapsed without a
    # response from the server" and the box then blocks the next launch.
    # So only players with a game get it.
    for a, b in pairs:
        for p in (a, b):
            conn = _account_conns.get(p)
            if conn:
                conn.sendall(start_tournament_msg(t))
    t["games"] = []
    t["waiting"] = set()
    for a, b in pairs:
        _next_game[0] += 1
        game = _next_game[0]
        t["games"].append(game)
        _tourney_games[game] = dict(t=t["group"], players=[a, b], done=False)
        tourney_launch(t, game, [a, b])
    if not pairs:
        tourney_round_over(t)


def tourney_launch(t, game, players):
    """Start one tournament game: its own game ID, launched on the
    tournament group, each player with the deck they joined with."""
    _game_players[game] = players
    _match_props[game] = {4007: 1, 4008: 2, 4009: t["format"], 4010: 1}
    _match_decks[game] = {a: t["decks"][a] for a in players if t["decks"].get(a)}
    for a in players:
        _active_game[a] = game
        t["opponents"][a].append(next(b for b in players if b != a))

    def launch_players():
        for i, a in enumerate(players):
            conn = _account_conns.get(a)
            if conn:
                conn.sendall(launch_game(a, t["group"]))
                conn.sendall(setup_game(i + 1, game, players, _match_props[game]))

    # a tournament game waits for a game server as long as it takes
    launch_with_gameserver(game, t["group"], players, _match_props[game], launch_players, None)
    log(f"  tournament {t['group']}: game {game} launched: "
        + " ".join(_account_names.get(a, str(a)) for a in players))


def tourney_result(game, loser_seat, how):
    """A tournament game ended: the other player wins."""
    g = _tourney_games.get(game)
    if not g or g["done"]:
        return
    players = g["players"]
    if not 0 < loser_seat <= len(players):
        log(f"  tournament game {game}: {how} by unknown seat {loser_seat}")
        return
    g["done"] = True
    t = _tourneys[g["t"]]
    loser = players[loser_seat - 1]
    winner = next(a for a in players if a != loser)
    t["wins"][winner] += 1
    t["losses"][loser] += 1
    for a in players:
        if _active_game.get(a) == game:
            _active_game.pop(a)
        t["waiting"].add(a)
    log(f"  *** tournament {t['group']} round {t['round']}, game {game}: "
        f"{_account_names.get(winner)} beats {_account_names.get(loser)} ({how})")
    tourney_send(t, [update_tournament(t)])
    tourney_check_round(t)


def tourney_void(game, how):
    """A tournament game ended without a result (no win or loss for anyone)."""
    g = _tourney_games.get(game)
    if not g or g["done"]:
        return
    g["done"] = True
    t = _tourneys[g["t"]]
    for a in g["players"]:
        if _active_game.get(a) == game:
            _active_game.pop(a)
        t["waiting"].add(a)
    log(f"  *** tournament {t['group']} round {t['round']}, game {game}: no result ({how})")
    tourney_send(t, [update_tournament(t)])
    tourney_check_round(t)


def tourney_back_in_lobby(account):
    """A player came back to the Tournaments screen (Join lobby 5 after the
    game's Exit): the next round can start once everyone is back."""
    for t in _tourneys.values():
        if account in t["waiting"]:
            t["waiting"].discard(account)
            log(f"  tournament {t['group']}: {_account_names.get(account)} is back "
                f"({len(t['waiting'])} still in a game screen)")
            tourney_check_round(t)


def tourney_check_round(t):
    if t["done"] or not all(_tourney_games[g]["done"] for g in t["games"]):
        return
    if t["waiting"]:
        # wait for the players to leave the end-of-game screen, but not forever
        if not t.get("timer"):
            t["timer"] = threading.Timer(float(os.environ.get("LON_TOURNEY_WAIT", "60")),
                                         tourney_timeout, args=(t["group"],))
            t["timer"].start()
        return
    tourney_round_over(t)


def tourney_timeout(gid):
    with _state_lock:
        t = _tourneys[gid]
        t["timer"] = None
        if t["waiting"]:
            log(f"  tournament {gid}: gave up waiting for {t['waiting']}")
            t["waiting"] = set()
            tourney_check_round(t)


def tourney_round_over(t):
    if t.get("timer"):
        t["timer"].cancel()
        t["timer"] = None
    standings = tourney_standings(t)
    log(f"  *** tournament {t['group']} after round {t['round']}: "
        f"{[(_seen_names.get(a, a), w, l) for a, w, l in standings]}")
    active = [a for a in t["players"] if a not in t["dropped"]]
    if t["round"] < t["rounds"] and len(active) >= 2:
        tourney_send(t, [display_stats(t, duration=10)])
        threading.Timer(float(os.environ.get("LON_TOURNEY_BREAK", "10")),
                        tourney_next_round_locked, args=(t["group"],)).start()
        return
    t["done"] = True
    tourney_send(t, [info_enum(INFO_FINAL), display_stats(t), update_tournament(t),
                     set_tournament(t, 0)])
    # placement prizes among the players who didn't drop; the guaranteed
    # prize to everyone still in (dropped players got it when they dropped)
    for (a, _, _), prize in zip([x for x in standings if x[0] not in t["dropped"]], t["prizes"]):
        if prize:
            give_prize(a, prize, f"{t['title']} tournament prize")
    for a in t["players"]:
        if t["guaranteed"] and a not in t["dropped"]:
            give_prize(a, t["guaranteed"], f"{t['title']} tournament entry prize")
    log(f"  *** tournament {t['group']} finished, winner {_account_names.get(standings[0][0])}")


def tourney_next_round_locked(gid):
    with _state_lock:
        tourney_next_round(_tourneys[gid])


def give_prize(account, prize, source):
    user = _account_names.get(account)
    if not user:
        return
    store = load_rewards(user)
    new = []
    for arch, n in prize:
        for _ in range(n):
            inst = [arch, 0, next_serial(store, arch)]
            store["instances"].append(inst)
            new.append(tuple(inst))
    os.makedirs(ACCOUNT_STORE, exist_ok=True)
    with open(rewards_path(user), "w") as f:
        json.dump(store, f, indent=1)
    log(f"  prize for {user}: {[(a, card_name(a)) for a, _ in prize]} x{[n for _, n in prize]}")
    _next_delivery[0] += 1
    d = _next_delivery[0]
    conn = _account_conns.get(account)
    if conn:
        conn.sendall(start_delivery(new, d, collection_mod_id(user), source=source))
        conn.sendall(sync_frame(SYNC_COMPLETE, 2, d).frame())


# --------------------------------------------------------------------------
# Dropping from a tournament (session 15).  The Tournaments screen's "Drop
# from Tournament" button (WATournamentScreen::on_dropButton_clicked, prompt
# "You are about to drop from the %1 tournament (event number %2)", event
# number = SetTournament's tournament ID) sends, on "Drop":
#   C->S LobbyCommand_Concede (298, 3 headers): accountID (sent as 0), int (+8, 0)
# and clears its own round timer (LobbyManager 0x1006b560(0, 0, -1, 0)).
# In a game the client says "Please use the drop button from within the
# tournament lobby", so it normally comes between games.  The player is out
# of later pairings and keeps its standing; a game in progress is lost.
# --------------------------------------------------------------------------
LOBBY_CONCEDE = CLASS_IDS["LobbyCommand_Concede"]


def lobby_concede(req):
    r = Reader(req)
    for _ in range(3):
        r.header()
    account, extra = r.int(), (r.int() if r.left() else None)
    if not account:   # the client leaves the accountID 0: use the connection's
        account = getattr(_ctx, "account", 0)
    name = _account_names.get(account, str(account))
    t = next((t for t in _tourneys.values() if not t["done"] and account in t["players"]
              and account not in t["dropped"]), None)
    log(f"  Concede (drop) account={account} ({name}) int={extra} -> "
        f"{'tournament ' + str(t['group']) if t else 'no running tournament'}")
    if not t:
        return None
    forfeit_game(account, "dropped")
    tourney_drop(t, account, name)
    return None


def tourney_drop(t, account, name):
    """Take `account` out of tournament t (Drop button or disconnect)."""
    t["dropped"].add(account)
    t["waiting"].discard(account)
    if t["guaranteed"]:   # paid the entry fee: the guaranteed prize is theirs anyway
        give_prize(account, t["guaranteed"], f"{t['title']} tournament entry prize")
    conn = _account_conns.get(account)
    if conn:
        conn.sendall(info_enum(INFO_DROPPED_YOU, t["title"]))
        conn.sendall(set_tournament(t, 0))
    tourney_send(t, [info_enum(INFO_DROPPED_OTHER, name, t["title"])])
    remove_member(t["group"], account)
    broadcast([leave_frame(account, t["group"])])
    tourney_check_round(t)


# --------------------------------------------------------------------------
# LobbyCommand_Leave (93, v3): H H H, accountID, groupID, string, int, list.
# Sent e.g. when closing the match dialog.  Broadcast it.
# --------------------------------------------------------------------------
LEAVE = CLASS_IDS["LobbyCommand_Leave"]


def leave_frame(account, group):
    w = Writer()
    for _ in range(3):
        w.header(LEAVE, 3)
    w.int(account).int(group).str("").int(0).int(0)
    return w.frame()


def drop_account(account, conn=None):
    """A client disconnected: take it out of every group and tell the others.
    A game in progress is lost (conceded for them), a running tournament
    dropped; a game server's game is aborted."""
    if conn is not None and _account_conns.get(account) not in (None, conn):
        log(f"  account {account} already logged in again: nothing to drop")
        return
    _account_conns.pop(account, None)     # nothing more goes to the dead socket
    if account in _gameservers:
        gameserver_gone(account)
    else:
        forfeit_game(account)
    for t in list(_tourneys.values()):
        if not t["done"] and account in t["players"] and account not in t["dropped"]:
            log(f"  tournament {t['group']}: {_account_names.get(account, account)} disconnected: dropped")
            tourney_drop(t, account, _account_names.get(account, str(account)))
        t["waiting"].discard(account)
    frames = []
    for group in list(_members):
        if account in _members[group]:
            remove_member(group, account)
            frames.append(leave_frame(account, group))
    _account_names.pop(account, None)
    if frames:
        broadcast(frames)


def lobby_leave(req):
    r = Reader(req)
    for _ in range(3):
        r.header()
    account, group = r.int(), r.int()
    log(f"  Leave account={account} group={group}")
    t = _tourneys.get(group)
    if t and not t["done"] and account in t["players"]:
        # the client leaves the group its game was launched on when the game
        # ends; it stays in the tournament
        log(f"  (tournament {group} still running: kept as a member)")
        return None
    remove_member(group, account)
    return relay(req)


# --------------------------------------------------------------------------
# MatchCommand_* have 4 headers (X, MatchCommand, LobbyCommand, Command),
# then accountID, groupID (the match).
# MatchCommand_SetReady (99): + ready (int).  The client sends ready=0 as
# the match dialog opens.  Client-side it posts UI event 0x7b.
# --------------------------------------------------------------------------
SET_READY = CLASS_IDS["MatchCommand_SetReady"]


def match_set_ready(req):
    r = Reader(req)
    for _ in range(4):
        r.header()
    account, group, ready = r.int(), r.int(), r.int()
    log(f"  SetReady account={account} match={group} ready={ready}")
    _ready.setdefault(group, {})[account] = bool(ready)
    relay(req)
    members = _members.get(group, {})
    if len(members) >= 2 and all(_ready[group].get(a) for a in members):
        log(f"  *** match {group}: all {len(members)} players ready, launching")
        start_game(group)
    return None


# MatchCommand_LaunchGame (116): 4 headers, accountID, groupID; no fields of
# its own.  Client-side it posts UI event 0x11 and creates the client-side
# Game.  The plain class builds a base CTP::Game; EQMatchCommand_LaunchGame
# (70008, 5 headers, v1) builds an EQGame instead, which is what the EQ-ruled
# client (practice format 70004) expects, so we send the EQ one.
LAUNCH_GAME = CLASS_IDS["MatchCommand_LaunchGame"]
EQ_LAUNCH_GAME = CLASS_IDS["EQMatchCommand_LaunchGame"]


def launch_game(account, group):
    w = Writer()
    for _ in range(5):
        w.header(EQ_LAUNCH_GAME, 1)
    w.int(account).int(group)
    return w.frame()


# EQGameCommand_SetupGame (70007, v12).  4 headers: EQSetupGame, SetupGame,
# GameCommand, Command.  Each level checks only the class ID, so each header
# carries the version that level should be read at.
#   GameCommand (v1; v2 adds an int64 and an int->int map): playerID, gameID
#     (gameID is looked up; unknown IDs fall back to the client-side Game).
#   SetupGame (v10): gameID, GameServerID, (v9) ServerID, PlayerCount,
#     list<int> PlayerOrderData (player IDs), list<int> OrderedAccountIDs, GameVersion (must be
#     the client's 1745 = 0x6d1), MatchID, (v3) Duration, (v4) GameType,
#     (v5) PlayType, (v6) ExtraFormatFlag, (v7) GameNum,
#     (v8) map<int, list<int>> + MatchStructure, (v10) int.
#   EQSetupGame (v12): (v12) int (-> EQGame+0x404) comes FIRST, then
#     (v11) two int->int maps keyed by player ID: the first
#     sets EQPlayer mPosition (+0x54, 1-based seat; unset = -100 asserts), the
#     second the team (EQPlayer+0x64; same team = allies, unset = 0 for
#     everyone).  Names from EQGame slot 136 (test-setup commands "position",
#     "team").
# EQGame setup (EQGame slot 9) creates PlayerCount EQPlayers; addPlayer gives
# them IDs 1..n in order and each gets OrderedAccountIDs[i].  PlayerOrderData
# is looked up by player ID (an unknown ID crashes: null player).  The
# GameCommand playerID becomes the client's local player (setLocalPlayer).
EQ_SETUP_GAME = CLASS_IDS["EQGameCommand_SetupGame"]
SETUP_GAME = CLASS_IDS["GameCommand_SetupGame"]
GAME_COMMAND = CLASS_IDS["GameCommand"]
GAME_VERSION = 0x6D1


def setup_game(player_id, game_id, players, props):
    w = Writer()
    w.header(EQ_SETUP_GAME, 12).header(EQ_SETUP_GAME, 10)
    w.header(EQ_SETUP_GAME, 1).header(EQ_SETUP_GAME, 1)
    w.int(player_id).int(game_id)                     # GameCommand: local player

    w.int(game_id).int(1).int(1).int(len(players))    # gameID, GameServerID, ServerID, count
    w.int(len(players))
    for i in range(len(players)):
        w.int(i + 1)                                  # PlayerOrderData (player IDs)
    w.int(len(players))
    for a in players:
        w.int(a)                                      # OrderedAccountIDs
    w.int(GAME_VERSION).int(game_id).int(0)           # version, MatchID, Duration
    w.int(props.get(4007, 1)).int(props.get(4009, 0)).int(0).int(1)  # GameType, PlayType, Extra, GameNum
    w.int(0).int(props.get(4010, 1))                  # map (empty), MatchStructure
    w.int(0)                                          # v10 int
    w.int(0)                                          # EQ (v12) int -> EQGame+0x404 (read first)
    w.int(len(players))                               # EQ map 1: playerID -> mPosition (1-based seat)
    for i in range(len(players)):
        # position = seat within the player's team (1v1: everyone is 1)
        w.int(i + 1).int(1)
    w.int(len(players))                               # EQ map 2: playerID -> team (EQPlayer+0x64)
    for i in range(len(players)):
        w.int(i + 1).int(i + 1)
    return w.frame()


_game_players = {}    # gameID -> [accountID] in seat order (lobby membership can change)

# The game server (step 2 of the server plan): a LoNHost started with
# --gameserver and logged in as GAMESERVER_USER.  It gets every game's
# LaunchGame + SetupGame with local player GAMESERVER_PLAYER (no seat); its host
# makes it the server right after its own ReadyForStartOfGame.  Players'
# clients then stay plain clients (no --authority): their moves go to the
# game server only, and what its engine sends (tagged with the target, as
# from an authority client) goes to that player.  One game per game
# server: every user whose name starts with GAMESERVER_USER (gameserver,
# gameserver2, ...) joins the pool; a game takes a free one and gives it back
# when the game server reports the game's end (EndGame).
GAMESERVER_USER = os.environ.get("LON_GAMESERVER_USER", "gameserver")
_gameservers = set()  # their account IDs
_game_group = {}      # gameID -> the lobby group it was launched on
_gs_queue = []        # games waiting for a free game server (launch_with_gameserver)
_launchers = {}       # control connection -> set of game server names it runs
GS_REQUIRED = bool(os.environ.get("LON_GS_REQUIRED"))
GS_QUEUE_WAIT = float(os.environ.get("LON_GS_QUEUE_WAIT", "90"))
_gs_game = {}         # game server account -> set of the games it runs
# Games per game server process (session 18): the host creates one EQGame per
# game (see host hook_getgame); 1 = one at a time as before.
GS_GAMES = int(os.environ.get("LON_GS_GAMES", "4"))
# Its local player ID: no seat (players are 1..n), and not 0, which means
# "every player" to Game::sendTo (a local player 0 re-broadcast each of its
# commands forever).  The local-player getter/setter assert it's nonzero.
GAMESERVER_PLAYER = 99


def gameserver_for(game):
    """The game server running `game`, or None."""
    return next((gs for gs, games in _gs_game.items() if game in games), None)


def free_gameservers():
    """Game servers with room for another game, least busy first."""
    return sorted((gs for gs in _gameservers
                   if gs in _account_conns and len(_gs_game.get(gs, ())) < GS_GAMES),
                  key=lambda gs: (len(_gs_game.get(gs, ())), gs))


def gameservers_required():
    """Games go to game servers when any are around (logged in, or a launcher
    keeps some running) or LON_GS_REQUIRED is set; otherwise (development)
    seat 1's client is the authority."""
    return bool(_gameservers or _launchers or GS_REQUIRED)


def launch_with_gameserver(game, group, players, props, launch_players, give_up):
    """Launch a game on a free game server, or queue it until one is free.
    give_up: called (and the players told) when a queued game is dropped
    after GS_QUEUE_WAIT; None = wait forever (tournament games)."""
    _game_group[game] = group
    if not gameservers_required():
        launch_players()
        return
    free = free_gameservers()
    if free:
        launch_players()
        gameserver_launch(free[0], game, group, players, props)
        return
    if give_up and not _gameservers and not _launchers:
        log(f"  *** game {game}: no game servers at all")
        send_to(players, game_service_error_all_down(players, group))
        give_up()
        return
    log(f"  *** game {game}: no free game server (busy: {_gs_game}); queued")
    entry = dict(game=game, group=group, players=players, props=props,
                 launch_players=launch_players, give_up=give_up, since=time.time())
    _gs_queue.append(entry)
    if give_up:
        threading.Timer(GS_QUEUE_WAIT, _gs_queue_timeout, args=(entry,)).start()
    elif not _gameservers and not _launchers:
        send_to(players, game_service_error_all_down(players, group))


def _gs_queue_timeout(entry):
    with _state_lock:
        if entry not in _gs_queue:
            return
        _gs_queue.remove(entry)
        log(f"  *** game {entry['game']}: no game server within {GS_QUEUE_WAIT:.0f} s; dropped")
        send_to(entry["players"], game_service_error_all_down(entry["players"], entry["group"]))
        entry["give_up"]()


def game_service_error_all_down(players, group):
    # one frame per account would be exact; the client doesn't check the
    # accountID (the box shows for any), so one frame for all is fine
    return game_service_error(players[0] if players else 0, group, GSE_ALL_DOWN)


def gs_queue_run():
    """A game server became free: start the oldest queued game."""
    while _gs_queue:
        free = free_gameservers()
        if not free:
            return
        e = _gs_queue.pop(0)
        if e["game"] in _games_over:
            continue
        log(f"  game {e['game']} leaves the queue after {time.time() - e['since']:.0f} s")
        e["launch_players"]()
        gameserver_launch(free[0], e["game"], e["group"], e["players"], e["props"])


def gs_queue_drop(game):
    """Take a queued game out of the queue; True if it was queued."""
    for e in list(_gs_queue):
        if e["game"] == game:
            _gs_queue.remove(e)
            return True
    return False


GS_READY_DELAY = float(os.environ.get("LON_GS_READY_DELAY", "18"))


def gameserver_logged_in(account, user):
    """A game server logged in.  It joins the pool once its host has closed
    the Player Tips box (--clicks, 16 s after its window appears), so a
    queued game doesn't reach it mid-login."""
    log(f"  {user} ({account}) is a game server; in the pool in {GS_READY_DELAY:.0f} s")

    def ready():
        with _state_lock:
            if _account_conns.get(account) is None:
                return
            _gameservers.add(account)
            log(f"  {user} ({account}) is a game server ({len(_gameservers)} in the pool)")
            gs_queue_run()
    threading.Timer(GS_READY_DELAY, ready).start()


def gameserver_launch(gs, game, group, players, props):
    # no LaunchGame: that would make it the client-side game with a game
    # screen; its host creates an EQGame for the new game ID instead
    conn = _account_conns[gs]
    _gs_game.setdefault(gs, set()).add(game)
    conn.sendall(setup_game(GAMESERVER_PLAYER, game, players, props))
    log(f"  -> SetupGame (local player {GAMESERVER_PLAYER}) to the game server {gs}, game {game} "
        f"({len(_gs_game[gs])} on it)")


def game_players(game):
    return _game_players.get(game) or list(_members.get(game, {}))


def start_game(group):
    members = list(_members.get(group, {}))
    _game_players[group] = members
    _games_over.discard(group)        # a match group can launch another game
    _decks_sent.discard(group)
    _ready_players.pop(group, None)
    props = _match_props.get(group, {})

    def launch_players():
        broadcast([launch_game(members[0], group)])
        for i, a in enumerate(members):
            conn = _account_conns.get(a)
            if conn:
                frame = setup_game(i + 1, group, members, props)
                log(f"  -> EQGameCommand_SetupGame to {a} (player {i + 1}), game {group}, players {members}")
                log(hexdump(frame[4:]))
                conn.sendall(frame)

    def give_up():   # no game server came: the match can be readied again
        _games_over.add(group)
        _ready.pop(group, None)

    launch_with_gameserver(group, group, members, props, launch_players, give_up)


# GameCommand_ReadyForStartOfGame (117, v2): client sends it after SetupGame
# (route prefix becomes 1000000001, 0, gameID).  Base fields only.
# Server answer: deal decks.  Deck selection is server-side (Game slot 13,
# only sends when Game+0x139 "server" is set): GameCommand_SelectDeckForPlayer
# (58, v2, 3 headers): playerID (whose deck), gameID, DeckID string, nullable
# deck object.  The client ships serialized EQDecks (70002) in data/decks/*.eqd
# so we embed one as-is.
READY_FOR_START = CLASS_IDS["GameCommand_ReadyForStartOfGame"]
SELECT_DECK = CLASS_IDS["GameCommand_SelectDeckForPlayer"]
DECK_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "LegendsOfNorrath Client", "data", "decks")
SEAT_DECKS = ["FighterStarter", "MageStarter"]
AUTHORITY_SEAT = int(os.environ.get("LON_AUTHORITY_SEAT", "1"))  # 0 = no authority client
_decks_sent = set()   # gameIDs
_ready_players = {}   # gameID -> player IDs that sent ReadyForStartOfGame


def select_deck(player_id, game_id, deck_name, deck):
    w = Writer()
    for _ in range(3):
        w.header(SELECT_DECK, 2)
    w.int(player_id).int(game_id).int(0).int(0).int(0)  # GameCommand v2: int64 0, empty map
    w.str(deck_name).int(0)
    w.buf += deck
    return w.frame()


def game_ready_for_start(req):
    r = Reader(req)
    for _ in range(3):
        r.header()
    player, game = r.int(), r.int()
    log(f"  ReadyForStartOfGame player={player} game={game}")
    if game in _decks_sent:
        return None
    sender = getattr(_ctx, "account", None)
    gs = gameserver_for(game)
    members = game_players(game)
    if gs is not None or (_gameservers and sender not in _gameservers):
        # with game servers, wait for the game's own (it may still be busy)
        ready = _ready_players.setdefault(game, set())
        ready.add(0 if sender == gs else player)
        if len(ready) < len(members) + 1:
            log(f"  waiting for {len(members) + 1 - len(ready)} more (players + game server)")
            return None
        if gs is None:
            log(f"  game {game} has no game server yet")
            return None
        _decks_sent.add(game)
        conn = _account_conns.get(gs)
        for i, a in enumerate(members):
            deck_id, deck = seat_deck(game, i + 1, a)
            log(f"  player {i + 1} ({_account_names.get(a, a)}) plays {deck_id!r}")
            conn.sendall(select_deck(i + 1, game, deck_id, deck))
        log(f"  sent {len(members)} decks to game server {gs}; it runs game {game}")
        return None
    if AUTHORITY_SEAT:
        # The authority client became the server right after sending its own
        # ReadyForStartOfGame (host hook_sendto).  Once every player's
        # client is set up, hand it the decks; its engine passes them on
        # (SelectDeckForPlayer to each player) and runs the start of the
        # game itself: starting quests, shuffle, opening hands, mulligan.
        ready = _ready_players.setdefault(game, set())
        ready.add(player)
        if len(ready) < len(members):
            log(f"  waiting for {len(members) - len(ready)} more player(s)")
            return None
        _decks_sent.add(game)
        decks = [seat_deck(game, i + 1, a) for i, a in enumerate(members)]
        conn = _account_conns.get(members[AUTHORITY_SEAT - 1])
        for i, (deck_id, deck) in enumerate(decks):
            log(f"  player {i + 1} ({_account_names.get(members[i], members[i])}) plays {deck_id!r}")
            if conn:
                conn.sendall(select_deck(i + 1, game, deck_id, deck))
        log(f"  sent {len(decks)} decks to the authority (seat {AUTHORITY_SEAT}); it runs the start of the game")
        return None
    log("  no authority client (LON_AUTHORITY_SEAT=0): nobody runs the start of the game")
    return None


def deck_archetypes(deck_name):
    """Archetype IDs of an .eqd deck's cards in the order the client creates
    their elements.  EQDeck (70002, 2 headers): 4 strings, an int, then the
    cards as (archetype, instance) pairs; the client keeps them in a sorted
    multimap, so elements follow ascending archetype ID."""
    with open(f"{DECK_DIR}/{deck_name}.eqd", "rb") as f:
        return deck_archetypes_of(f.read())


def deck_archetypes_of(deck):
    """deck_archetypes() of serialized EQDeck bytes."""
    r = Reader(deck)
    r.header(), r.header()
    for _ in range(4):
        r.str()
    r.int()
    cards = [(r.int(), r.int()) for _ in range(r.int())]
    return sorted(a for a, _ in cards)


# --------------------------------------------------------------------------
# LobbyCommand_AddGroups from the client = "create a match" (e.g. Practice
# Game PLAY NOW!).  It carries one Match (104, v3: Lobby fields + an int) with
# group 0; the server assigns the ID and broadcasts AddGroups to everyone.
# Match properties (first nullable object, a PropertySet):
#   4006 title, 4007 GameType, 4008 NumberPlayers, 4009 PlayFormat,
#   4010 MatchStructure, 4012 Observers, 4013 password, 4014 BuddiesOnly,
#   4016 deck selection, 4017 guild; 627 and 4005 unknown.
# Match fields: parent (lobby it lives in), group, type 2.
# --------------------------------------------------------------------------
_next_match = [100]


def lobby_add_groups(req):
    r = Reader(req)
    for _ in range(3):
        r.header()
    account, count = r.int(), r.int()
    if count != 1:
        log(f"  AddGroups with {count} groups, not handled")
        return None
    start = r.pos
    cid, version = r.header()
    r.header()
    match = read_lobby_fields(r, 1)       # stop before the v2 blob
    group_end = r.pos - len(Writer().int(match["type"]).buf)
    group_start = group_end - len(Writer().int(match["group"]).buf)
    _next_match[0] += 1
    gid = _next_match[0]
    props = match["objects"][0] or {}
    log(f"  AddGroups (create) account={account} class={cid} v{version} parent={match['parent']} "
        f"type={match['type']} title={props.get(4006)!r} -> group {gid}")
    log(f"    properties {props}")
    _lobby_ids.add(gid)
    _match_props[gid] = props
    # After the Lobby fields comes a nullable EQDeck: the creator's deck
    # (the one named in 4016), then 3 ints (Lobby v3: 2, Match v3: 1).
    if version >= 2 and r.left() and r.int() == 0:
        deck, tail = req[r.pos:len(req) - 3], req[len(req) - 3:]
        if tail != b"\0\0\0":
            log(f"  creator deck: unexpected trailer {tail.hex()}, kept anyway")
        set_match_deck(gid, account, props.get(4016) or "", bytes(deck))
    out = bytes(req[:group_start]) + Writer().int(gid).buf + bytes(req[group_end:])
    _match_frames[gid] = struct.pack(">I", len(out)) + out
    broadcast([_match_frames[gid]])
    # Put the creator in the match.  A Join of the local player into a match
    # group makes WALobbyManager open the match dialog (pre-game room).
    name = _account_names.get(account, f"user{account}")
    add_member(gid, account, MATCH_CREATOR_ROLE)
    broadcast([join_lobby(account, gid, role=MATCH_CREATOR_ROLE, name=name)])
    return None


MATCH_CREATOR_ROLE = 1


# --------------------------------------------------------------------------
# Deck choice for multiplayer matches (session 13).
# The creator's deck rides in its AddGroups (see above; DeckID also in match
# property 4016).  A joiner picks one in the Join Match dialog
# (WAJoinMatchDialog) and sends, right after its Join (role 2):
#   C->S MatchCommand_SelectDeck (101, v2, 4 headers): accountID, groupID,
#        DeckID string, bool (+0x28, 0 seen), nullable EQDeck.  Execute is a
#        no-op (client->server only).  Tournament joins send it too.
# The Practice format (70004) never sends a deck: its description says "a
# randomly chosen Fighter or Mage starter deck", so seats without a chosen
# deck get SEAT_DECKS.  MatchCommand_SetDeckArchetype (470: one int) has no
# senders in the client.
# --------------------------------------------------------------------------
_match_decks = {}     # groupID -> {accountID: (DeckID, serialized EQDeck)}


def set_match_deck(group, account, deck_id, deck):
    _match_decks.setdefault(group, {})[account] = (deck_id, deck)
    try:
        n = len(deck_archetypes_of(deck))
    except (IndexError, ValueError) as e:
        n = f"? ({e})"
    log(f"  deck for {_account_names.get(account, account)} in match {group}: "
        f"{deck_id!r}, {len(deck)} bytes, {n} cards")


def match_select_deck(req):
    r = Reader(req)
    for _ in range(4):
        _, version = r.header()
    account, group, deck_id = r.int(), r.int(), r.str()
    flag = r.int() if version >= 2 else 0
    if r.int() != 0:
        log(f"  SelectDeck {account} match {group} {deck_id!r} flag {flag}: null deck")
        return None
    log(f"  SelectDeck account={account} match={group} deck={deck_id!r} flag={flag}")
    set_match_deck(group, account, deck_id, bytes(req[r.pos:]))
    return None


def seat_deck(game, seat, account):
    """(DeckID, serialized EQDeck) a seat plays: the player's chosen deck,
    or the practice starter for that seat."""
    test = os.environ.get(f"LON_TEST_DECK{seat}")   # testing: force a deck file for a seat
    if test:
        with open(test, "rb") as f:
            return os.path.splitext(os.path.basename(test))[0], f.read()
    chosen = _match_decks.get(game, {}).get(account)
    if chosen:
        return chosen
    name = SEAT_DECKS[(seat - 1) % len(SEAT_DECKS)]
    with open(f"{DECK_DIR}/{name}.eqd", "rb") as f:
        return name, f.read()


HANDLERS = {
    GCS: gateway_get_connection_server,
    SEND_PASSWORD: login_send_password,
    SEND_SESSION_ID: login_send_session_id,
    PING: network_ping,
    SEND_TEXT: lobby_send_text,
    CHANGE_STATUS: lobby_change_status,
    JOIN: lobby_join,
    ADD_GROUPS: lobby_add_groups,
    LEAVE: lobby_leave,
    SET_READY: match_set_ready,
    LOBBY_CONCEDE: lobby_concede,
    CLASS_IDS["MatchCommand_SelectDeck"]: match_select_deck,
    READY_FOR_START: game_ready_for_start,
    SYNC_UPDATE: sync_update,
    CLASS_IDS["SynchronizationCommand_ProcessBulkFulfillment"]: sync_process_bulk_fulfillment,
    ADD_ONLINE_DECK: deck_add_online,
    DELETE_ONLINE_DECK: deck_delete_online,
    SET_CAMPAIGN_STATUS: account_set_campaign_status,
    SET_PREFERENCES: account_set_preferences,
    RECORD_SP_GAME: account_record_sp_game,
}


# --------------------------------------------------------------------------
# Connection plumbing
# --------------------------------------------------------------------------
def handle(conn, addr, port):
    tag = "gateway" if port == GATEWAY_PORT else "main"
    log(f"[{tag}] connection from {addr}")
    _ctx.conn = conn
    if port == MAIN_PORT:
        with _main_lock:
            _main_conns.add(conn)
    buf = b""
    try:
        while True:
            data = conn.recv(65536)
            if not data:
                log(f"[{tag}] closed by client")
                return
            payloads, buf = read_frames(buf + data)
            for p in payloads:
                if port == MAIN_PORT:
                    # Client->main messages carry a 12-byte routing prefix
                    # (three big-endian u32s, from Command vtable slot 21).
                    route, p = struct.unpack(">III", p[:12]), p[12:]
                    log(f"[{tag}]    route {route}")
                cid = peek_class(p)
                log(f"[{tag}] <- {class_name(cid)} ({cid}), {len(p)} bytes\n{hexdump(p)}")
                h = HANDLERS.get(cid)
                if not h and port == MAIN_PORT and "GameCommand" in class_name(cid):
                    with _state_lock:
                        relay_game(p, route[2])
                    continue
                if h:
                    with _state_lock:
                        replies = h(p) or []
                    if isinstance(replies, bytes):
                        replies = [replies]
                    for reply in replies:
                        conn.sendall(reply)
                        log(f"[{tag}] -> {class_name(peek_class(reply[4:]))}, "
                            f"{len(reply) - 4} bytes\n{hexdump(reply[4:])}")
                else:
                    log(f"[{tag}]    (no handler)")
    except OSError as e:
        log(f"[{tag}] error {e}")
    finally:
        with _main_lock:
            _main_conns.discard(conn)
        conn.close()
        account = getattr(_ctx, "account", None)
        if port == MAIN_PORT and account is not None:
            log(f"[{tag}] account {account} gone")
            with _state_lock:
                drop_account(account, conn)


# --------------------------------------------------------------------------
# Game server launchers (tools/gs_launcher.py), like EQEmu's eqlaunch: a
# launcher keeps a set of headless game servers running and restarts any that
# exit.  It connects to CONTROL_PORT (localhost) and speaks JSON lines:
#   launcher -> server: {"hello": NAME, "servers": [user, ...]}
#                       {"started": user, "pid": n} / {"exited": user, "code": n}
#   server -> launcher: {"restart": user}   (stuck game server: kill + start)
# While a launcher is connected, games always go to game servers (queued if
# none is free).
# --------------------------------------------------------------------------
CONTROL_PORT = int(os.environ.get("LON_CONTROL_PORT", "15784"))


def launcher_restart(user):
    """Ask the launcher that runs `user` to restart it; False if none does."""
    for c, names in _launchers.items():
        if user in names:
            try:
                c.sendall((json.dumps({"restart": user}) + "\n").encode())
                log(f"  launcher: restart {user}")
                return True
            except OSError:
                pass
    return False


def handle_control(conn, addr):
    log(f"[control] launcher connection from {addr}")
    buf = b""
    try:
        while True:
            data = conn.recv(4096)
            if not data:
                return
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    msg = json.loads(line)
                except ValueError:
                    log(f"[control] bad line {line[:80]!r}")
                    continue
                with _state_lock:
                    if "hello" in msg:
                        _launchers[conn] = set(msg.get("servers", []))
                        log(f"[control] launcher {msg['hello']!r} runs {sorted(_launchers[conn])}")
                    elif "started" in msg:
                        log(f"[control] {msg['started']} started (pid {msg.get('pid')})")
                    elif "exited" in msg:
                        log(f"[control] {msg['exited']} exited (code {msg.get('code')})")
    except OSError as e:
        log(f"[control] error {e}")
    finally:
        with _state_lock:
            _launchers.pop(conn, None)
        conn.close()
        log("[control] launcher gone")


def serve_control():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", CONTROL_PORT))
    s.listen()
    log(f"listening on {CONTROL_PORT} (launchers)")
    while True:
        c, a = s.accept()
        threading.Thread(target=handle_control, args=(c, a), daemon=True).start()


def serve(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", port))
    s.listen()
    log(f"listening on {port}")
    while True:
        c, a = s.accept()
        threading.Thread(target=handle, args=(c, a, port), daemon=True).start()


if __name__ == "__main__":
    threading.Thread(target=reward_table, daemon=True).start()   # ~3 s to read the card data
    for p in (GATEWAY_PORT, MAIN_PORT):
        threading.Thread(target=serve, args=(p,), daemon=True).start()
    threading.Thread(target=serve_control, daemon=True).start()
    while True:
        time.sleep(3600)
