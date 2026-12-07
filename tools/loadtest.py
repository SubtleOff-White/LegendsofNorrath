#!/usr/bin/env python3
"""Game server load test: pairs of protocol bots play games through the
server and its game servers, with no Wine clients.

Each pair logs in (session ID s-NAME, so run the C++ server with
LON_TICKETS=0), creates a practice match, joins, readies; the server puts
the game on a game server.  In the game each bot sends what a real client
would (wire format: NOTES "Load test with card play (session 31)"):

  --mode play (default): a unit deck (run the server with LON_TEST_DECK1/2 =
  testdecks/WolfRush.eqd, see tools/re/loadtest.sh).  On its turn a bot
  raids once from each quest where it has ready units (exerting attackers
  for attack in its priority windows), plays up to --plays unit cards at a
  quest, then DONE and discards down to 7.  On the other player's raids it
  exerts defenders for defense (--defend chance) or passes.  The loser of
  a combat picks who takes the damage (a tie: defender, then attacker);
  nobody tells the client that it must pick (its own engine knows), so the
  bot works it out from the totals and the game server's outcome message.
  Items and abilities (e.g. testdecks/Mixed.eqd, session 33): played with
  no target (they go on the avatar; one item per slot, abilities up to the
  avatar's limit), exerted for defense when the avatar defends (a quest
  with no defending units); attack items are tried and remembered as
  refused if the engine doesn't take them.  Quest Phase at the start of
  the bot's turn (from turn 3, with an ability played on an earlier turn):
  CardSelected its quest, then the ability; SSM 70026 names the next quest.
  Games end when an avatar dies, a player finishes four quests (or the
  active bot concedes at --turns).
  --mode pass: the session-30 bots (never play a card, concede at --turns).

After a game both leave the match and the pair starts the next game
(--games per pair, 0 = until Ctrl-C).  Every --sample seconds it prints
the RSS and CPU of lon_server and of each game server process (Wine,
found by --gameserver in its argv).

  python3 tools/loadtest.py --pairs 4 --think 1.5
"""
import argparse
import asyncio
import os
import random
import re
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lonproto import CLASS_IDS, Reader, Writer, read_frames, write_value_data  # noqa: E402

LOBBY_ROUTE = struct.pack(">III", 1000000000, 0, 0)


def game_route(game):
    return struct.pack(">III", 1000000001, 0, game)


C = CLASS_IDS
SEND_SESSION_ID = C["LoginCommand_SendSessionID"]
LOGIN_RESULTS = C["LoginCommand_Results"]
ADD_GROUPS = C["LobbyCommand_AddGroups"]
JOIN = C["LobbyCommand_Join"]
LEAVE = C["LobbyCommand_Leave"]
SET_READY = C["MatchCommand_SetReady"]
PING = C["NetworkCommand_Ping"]
PROPERTY_SET = C["PropertySet"]
SETUP_GAME = C["EQGameCommand_SetupGame"]
READY_FOR_START = C["GameCommand_ReadyForStartOfGame"]
BUTTON_PRESSED = C["GameCommand_ButtonPressed"]
CARD_SELECTED = C["GameCommand_CardSelected"]
ACTION_PLAYED = C["GameCommand_ActionPlayed"]
SSM = C["GameCommand_StateSpecificMessage"]
SELECT_DECK = C["GameCommand_SelectDeckForPlayer"]
INTRODUCE_CARD = C["GameCommand_IntroduceCard"]
CONCEDE = C["GameCommand_ConcedeGame"]
GSE = C["LobbyCommand_GameServiceError"]
FATAL = C["GameCommand_FatalError"]
MATCH_CLASS, LOBBY_CLASS = 104, 103
SESSION_TAIL = bytes.fromhex(
    "0301216d020004010877696e5669737461000000000a5374616e64616c6f6e650005656e5f555300000000000000")

BUTTON_DONE, BUTTON_KEEP = 1, 2     # PASS in a response window is button 1 too
# third ButtonPressed field = the engine state the button belongs to
STATE_MULLIGAN, STATE_MAIN, STATE_RESPONSE = 70016, 247, 70042
HAND_LIMIT = 7
# action bases (action ID >> 12)
PLAY_UNIT, RAID, EXERT_ATTACK, EXERT_DEFENSE = 10858, 10865, 10859, 10860
PLAY_CARD = 10857                   # items and abilities (no target: they go on the avatar)
EXERT_S_ATTACK, EXERT_S_DEFENSE = 10862, 10863   # the same exerts for items / abilities
# StateSpecificMessage events in the response state
EV_ATTACKER_WINS, EV_DEFENDER_WINS, EV_DAMAGE, EV_PRE_COMBAT = 70387, 70388, 70382, 70361
TYPE_ITEM, TYPE_ABILITY, TYPE_QUEST, TYPE_UNIT, TYPE_TACTIC, TYPE_AVATAR = 70061, 70062, 70063, 70064, 70065, 70066
# the tactics a bot knows how to use (rules text -> what it does):
#   bonus:  "[ATT] You get +2 total attack." / "[DEF] ... defense."  (no target)
#   exert:  "[ATT][DEF] Exert an opposing unit combatant."  (target: a ready opposing unit in the combat)
#   damage: "[ATT] Deal 1 damage to an opposing combatant."  (target: an opposing unit or avatar in it)
TACTIC_RE = re.compile(r"^\[(ATT|DEF)\] You get \+(\d+) total (attack|defense)\.$")
TACTIC_EXERT_RE = re.compile(r"^((?:\[(?:ATT|DEF)\])+) Exert an opposing unit combatant\.$")
TACTIC_DAMAGE_RE = re.compile(r"^((?:\[(?:ATT|DEF)\])+) Deal (\d+) damage to an opposing combatant\.$")
TACTIC = "tactic"                   # pseudo action base for exert_sent / REFUSED
AVATAR_SLOT = 64                    # avatar element = seat * 1000000 + 64
QUEST_SLOT = 60                     # quest i of a deck = seat * 1000000 + 60 + i
STATE_QUEST_DONE = 70026            # SSM after a finished quest: Value1 = {1: next quest element}
ABILITY_LIMIT = 71262               # avatar property: abilities in play at most
# Quest effects the bots can't see on the wire (the engine applies them; only
# the quests of testdecks/Mixed.eqd are known):
QUEST_PLAY_AVATAR_DAMAGE = {100005390: 1}   # North Karana: 1 damage to your avatar when played
QUEST_EXERTS_OPPOSING = {100006820}         # Clearing the Entryway: applying an ability exerts
                                            # all opposing units at the quest

CARDS = None   # carddata.CardData, loaded once for --mode play
REFUSED = set()   # (archetype, action base, quest combat?) item/ability exerts the engine refused


def T():
    return time.strftime("%H:%M:%S")


def skip_headers(r):
    """Skip a command's headers (one per class level, same class ID)."""
    first, _ = r.header()
    while r.left():
        pos = r.pos
        if r.int() != first:
            r.pos = pos
            break
        r.int()
    return first


def game_cmd(cid, version, player, game):
    """3 headers + GameCommand base as the client writes it: int64 0 0 and
    the map {1: 0, 2: 0}."""
    w = Writer().header(cid, version).header(cid, 2).header(cid, 1)
    return w.int(player).int(game).int(0).int(0).int(2).int(1).int(0).int(2).int(0)


class Card:
    """What a bot needs of an archetype (stats with inheritance, action IDs by base)."""
    _cache = {}

    def __init__(self, arch):
        p = CARDS.props(arch) if CARDS and arch in CARDS._own else {}
        self.arch = arch
        self.kind = p.get(28)
        self.cost = p.get(576, 0) or 0
        self.attack = p.get(71165, 0) or 0
        self.defense = p.get(71168, 0) or 0
        self.health = p.get(71167, 1) or 1
        self.level = p.get(71176, 0) or 0
        self.slots = list(p.get(71164) or [])
        self.ability_limit = p.get(ABILITY_LIMIT, 3) or 3
        self.actions = {}
        for aid in list(p.get(566) or []) + list(p.get(567) or []):
            self.actions.setdefault(aid >> 12, aid)
        self.tactic = None          # (sides {"ATT", "DEF"}, effect bonus-attack/bonus-defense/exert/damage, amount)
        if self.kind == TYPE_TACTIC and len(self.actions) == 1:
            text = (p.get(630) or "").strip()
            m = TACTIC_RE.match(text)
            if m:
                self.tactic = ({m.group(1)}, "bonus-" + m.group(3), int(m.group(2)))
            m = TACTIC_EXERT_RE.match(text)
            if m:
                self.tactic = (set(re.findall(r"ATT|DEF", m.group(1))), "exert", 0)
            m = TACTIC_DAMAGE_RE.match(text)
            if m:
                self.tactic = (set(re.findall(r"ATT|DEF", m.group(1))), "damage", int(m.group(2)))

    @classmethod
    def of(cls, arch):
        if arch not in cls._cache:
            cls._cache[arch] = Card(arch)
        return cls._cache[arch]


class Unit:
    def __init__(self, element, arch, owner, quest, turn):
        self.element, self.arch, self.owner, self.quest = element, arch, owner, quest
        self.card = Card.of(arch)
        self.ready, self.damage, self.turn = True, 0, turn
        self.exerted_at = None     # turn of its last exert


class Combat:
    def __init__(self, attacker, quest, attackers, defenders):
        self.attacker, self.quest = attacker, quest
        self.attackers, self.defenders = attackers, defenders   # element lists
        self.attack = self.defense = 0
        self.passes = 0
        self.closed = None        # time the window closed
        self.outcome = None       # SSM event after the close (70387 / 70388)
        self.pickers = None       # seats still to pick damage, in order
        self.picked = False       # our pick sent, waiting for its 70382


class Stats:
    def __init__(self):
        self.games_started = self.games_done = self.stalls = self.errors = 0
        self.turns = self.raids = self.plays = self.exerts = self.picks = self.retries = 0
        self.wins = self.concedes = 0
        self.support_plays = self.support_exerts = self.refused = 0
        self.quest_attempts = self.quests = self.quest_fails = self.quest_wins = 0
        self.quest_combats = self.quest_lost = 0
        self.silent = 0
        self.tactics = 0
        self.no_pick = 0
        self.cheats = 0
        self.game_times = []


class Bot:
    def __init__(self, args, name, stats):
        self.args, self.name, self.stats = args, name, stats
        self.account = None
        self.matches = {}          # title -> groupID
        self.ev = asyncio.Event()  # set on every message (waiters re-check)
        self.reset_game()

    def reset_game(self):
        self.seat = self.game = None
        self.hand = {}             # element -> archetype
        self.drawn = 0             # cards introduced to us so far
        self.opp_buttons = []      # (button, turn) from the other seat
        self.game_error = None
        # board model (--mode play)
        self.turn = 0              # current turn (1 after the mulligan)
        self.quests = {}           # seat -> (element, archetype) of its starting quest
        self.units = {}            # element -> Unit (both seats)
        self.avatars = {}          # seat -> Unit (the avatar, quest None)
        self.combat = None
        self.priority = None       # (state, event) when the game server gave us priority
        self.ssm_damage = []       # seats whose damage pick the game server confirmed
        self.over = None           # seat that lost
        self.how = None            # "avatar" / "quests"
        self.supports = {}         # element -> Unit: items and abilities in play (both seats)
        self.deck_quests = {}      # seat -> [archetype] of its four quests, deck order
        self.quests_done = {1: 0, 2: 0}
        self.attempt = None        # (seat, quest element) of a Quest Phase in progress
        self.ssm_count = 0         # StateSpecificMessages seen (an exert is taken when one follows)
        self.exert_sent = None     # (time, ssm_count, card, base) of our last exert
        self.priority_event = None # event of the window we were last given priority in

    def log(self, msg):
        if self.args.verbose:
            print(f"{T()} [{self.name}] {msg}", flush=True)

    async def connect(self):
        self.r, self.w = await asyncio.open_connection(self.args.host, self.args.port)
        asyncio.get_running_loop().create_task(self.reader())
        w = Writer()
        for _ in range(3):
            w.header(SEND_SESSION_ID, 7)
        w.str(f"s-{self.name}")
        w.buf += SESSION_TAIL
        self.send(w)
        await self.wait(lambda: self.account is not None, 15, "login")

    def send(self, w, route=LOBBY_ROUTE):
        payload = route + bytes(w.buf)
        self.w.write(struct.pack(">I", len(payload)) + payload)

    async def wait(self, pred, timeout, what):
        end = time.time() + timeout
        while not pred():
            left = end - time.time()
            if left <= 0:
                raise TimeoutError(f"{self.name}: timed out waiting for {what}")
            self.ev.clear()
            try:
                await asyncio.wait_for(self.ev.wait(), left)
            except asyncio.TimeoutError:
                pass

    async def pinger(self):
        while True:
            await asyncio.sleep(20)
            self.send(Writer().header(PING, 1).int(0))

    async def reader(self):
        buf = b""
        while True:
            data = await self.r.read(65536)
            if not data:
                print(f"{T()} [{self.name}] connection closed", flush=True)
                self.game_error = "closed"
                self.ev.set()
                return
            payloads, buf = read_frames(buf + data)
            for p in payloads:
                try:
                    self.handle(p)
                except Exception as e:   # keep going on decode trouble
                    self.log(f"decode error: {e!r}")
            self.ev.set()

    # ---- lobby ----------------------------------------------------------
    def create_match(self, title):
        # As the real client's Practice Game PLAY NOW! (Match v3 / Lobby v3):
        # PropertySet, 4 null objects, 5 empty lists, parent, group 0 (the
        # server picks), type 2; Lobby v2 null deck, v3 two ints; Match int.
        w = Writer()
        for _ in range(3):
            w.header(ADD_GROUPS, 1)
        w.int(self.account).int(1)
        w.header(MATCH_CLASS, 3).header(MATCH_CLASS, 3)
        props = {627: 0, 4005: [3], 4006: title, 4007: 1, 4008: 2, 4009: 70004, 4010: 1,
                 4012: True, 4013: "", 4014: False, 4017: False}
        w.int(0).header(PROPERTY_SET, 1).int(len(props))
        for k, v in props.items():
            w.int(k)
            if isinstance(v, bool):
                write_value_data(w, 1, v)
            elif isinstance(v, int):
                write_value_data(w, 2, v)
            elif isinstance(v, list):
                write_value_data(w, 6, v)
            else:
                write_value_data(w, 3, v)
        for _ in range(4):
            w.int(1)
        for _ in range(5):
            w.int(0)
        w.int(2).int(0).int(2)    # parent Casual Games, group 0, type 2
        w.int(1).int(0).int(0).int(0)   # null deck, Lobby v3 ints, Match int
        self.send(w)

    def join(self, group, role):
        w = Writer()
        for _ in range(3):
            w.header(JOIN, 4)
        w.int(self.account).int(group).int(role).str("").int(0).str("")
        w.int(0).header(PROPERTY_SET, 1).int(0).int(0)
        self.send(w)

    def leave(self, group):
        w = Writer()
        for _ in range(3):
            w.header(LEAVE, 3)
        self.send(w.int(self.account).int(group).str("").int(0).int(0))

    def set_ready(self, group):
        w = Writer()
        for _ in range(4):
            w.header(SET_READY, 1)
        self.send(w.int(self.account).int(group).int(1))

    # ---- game: sending ----------------------------------------------------
    def send_game(self, w):
        self.send(w, game_route(self.game))

    def ready_for_start(self):
        self.send_game(game_cmd(READY_FOR_START, 2, self.seat, self.game))

    def button(self, button, turn, state):
        if self.args.verbose > 1:
            self.log(f"send button {button} turn {turn} state {state}")
        self.send_game(game_cmd(BUTTON_PRESSED, 3, self.seat, self.game).int(button).int(turn).int(state))
        if button == BUTTON_DONE:
            self.on_button(self.seat, button, turn, state)

    def select(self, element, arch):
        """CardSelected (60 v3): element, archetype, 0, seat, 0 (discards, damage picks)."""
        self.send_game(game_cmd(CARD_SELECTED, 3, self.seat, self.game).int(element).int(arch).int(0).int(self.seat).int(0))

    def discard(self, element):
        self.select(element, self.hand.pop(element))

    def action(self, element, arch, aid, target=None):
        if self.args.verbose > 1:
            self.log(f"send action {aid >> 12} card {element} target {target}")
        """ActionPlayed (59 v3) as the client sends it: card, archetype, 0,
        then target element/archetype/0 + 1 0 0 0 0 (or nine 0s), the
        action ID, 1 0 with a target (0 0 without)."""
        w = game_cmd(ACTION_PLAYED, 3, self.seat, self.game).int(element).int(arch).int(0)
        if target:
            w.int(target[0]).int(target[1]).int(0).int(1).int(0).int(0).int(0).int(0)
        else:
            for _ in range(8):
                w.int(0)
        w.int(aid).int(1 if target else 0).int(0)
        self.send_game(w)
        self.on_action(self.seat, element, arch, aid, target[0] if target else 0)

    def concede(self):
        self.send_game(game_cmd(CONCEDE, 3, self.seat, self.game).int(0))

    # ---- game: board model -------------------------------------------------
    def on_button(self, seat, button, turn, state):
        if button == BUTTON_DONE and state == STATE_MAIN:
            # end of seat's turn: the other seat's Ready Phase readies its cards
            self.turn = turn + 1
            nxt = 3 - seat
            for u in list(self.units.values()) + list(self.avatars.values()) + list(self.supports.values()):
                if u.owner == nxt:
                    u.ready = True
        elif button == BUTTON_DONE and state == STATE_RESPONSE and self.combat and not self.combat.closed:
            self.combat.passes += 1
            if self.combat.passes >= 2:
                self.combat.closed = time.time()
            if seat == self.seat:
                self.priority = None

    def on_action(self, seat, element, arch, aid, target):
        base = aid >> 12
        card = Card.of(arch)
        if card.kind == TYPE_TACTIC:
            # played from the hand in a combat window, then discarded
            self.hand.pop(element, None)
            t = card.tactic
            if self.combat:
                self.combat.passes = 0
            if t and t[1] == "bonus-attack" and self.combat:
                self.combat.attack += t[2]
            elif t and t[1] == "bonus-defense" and self.combat:
                self.combat.defense += t[2]
            elif t and t[1] == "exert":
                u = self.units.get(target)
                if u:
                    u.ready = False
                    u.exerted_at = self.turn
            elif t and t[1] == "damage":
                for _ in range(t[2]):
                    self.apply_damage(target)
            if seat == self.seat:
                self.priority = None
                self.exert_sent = (time.time(), self.ssm_count, Unit(element, arch, seat, None, self.turn), TACTIC)
            return
        if base == PLAY_UNIT:
            self.units[element] = Unit(element, arch, seat, target, self.turn)
            self.hand.pop(element, None)
        elif base == PLAY_CARD:
            self.supports[element] = Unit(element, arch, seat, None, self.turn)
            self.hand.pop(element, None)
        elif base == RAID:
            u = self.units.get(element)
            q = u.quest if u else None
            att = [x.element for x in self.units.values() if x.owner == seat and x.quest == q and x.ready]
            dfn = [x.element for x in self.units.values() if x.owner != seat and x.quest == q]
            self.combat = Combat(seat, q, att, dfn)
            self.ssm_damage = []
        elif base in (EXERT_ATTACK, EXERT_DEFENSE, EXERT_S_ATTACK, EXERT_S_DEFENSE):
            u = self.find(element)
            if u:
                u.ready = False
                u.exerted_at = self.turn
                if self.combat:
                    if base in (EXERT_ATTACK, EXERT_S_ATTACK):
                        self.combat.attack += u.card.attack
                    else:
                        self.combat.defense += u.card.defense
            if self.combat:
                self.combat.passes = 0
            if seat == self.seat:
                self.priority = None
                self.exert_sent = (time.time(), self.ssm_count, u, base)

    def find(self, element):
        return (self.units.get(element) or self.supports.get(element)
                or next((a for a in self.avatars.values() if a.element == element), None))

    def undo_exert(self):
        """Our exert brought no answer: the engine refused it."""
        _, _, u, base = self.exert_sent
        self.exert_sent = None
        if u and base == TACTIC:
            self.hand[u.element] = u.arch      # still in the hand
            t = u.card.tactic
            if self.combat and t and t[1] == "bonus-attack":
                self.combat.attack -= t[2]
            elif self.combat and t and t[1] == "bonus-defense":
                self.combat.defense -= t[2]
            # (an exert / damage tactic's effect is not undone: none was refused so far)
            REFUSED.add((u.arch, TACTIC, bool(getattr(self.combat, "quest_attempt", False))))
        elif u:
            u.ready = True
            if self.combat:
                if base in (EXERT_ATTACK, EXERT_S_ATTACK):
                    self.combat.attack -= u.card.attack
                else:
                    self.combat.defense -= u.card.defense
            if u.card.kind in (TYPE_ITEM, TYPE_ABILITY):
                REFUSED.add((u.arch, base, bool(getattr(self.combat, "quest_attempt", False))))
        return u

    def quest_combat(self, seat, quest):
        """seat attempts quest: the other seat's units there defend it (a combat
        like a raid: window, outcome, damage picks), then the ability is applied."""
        dfn = [x.element for x in self.units.values() if x.owner != seat and x.quest == quest]
        if not dfn:
            return None
        # the attacker is the questing seat's avatar (it and its items exert, it
        # takes the damage); its units at the quest take no part
        a = self.avatars.get(seat)
        self.combat = Combat(seat, quest, [a.element] if a else [], dfn)
        self.combat.quest_attempt = True
        self.ssm_damage = []
        return self.combat

    def quest_element(self, seat, element):
        return element // 1000000 == seat and 0 <= element % 1000000 - QUEST_SLOT < 4

    def quest_finished(self, new_el):
        """SSM 70026: the quest a seat attempted is done; new_el takes its place
        (units at the old quest are at the new one)."""
        seat = new_el // 1000000
        self.quests_done[seat] = self.quests_done.get(seat, 0) + 1
        old = self.quests.get(seat)
        qs = self.deck_quests.get(seat) or []
        i = new_el % 1000000 - QUEST_SLOT
        self.quests[seat] = (new_el, qs[i] if 0 <= i < len(qs) else 0)
        if old:
            for u in self.units.values():
                if u.quest == old[0]:
                    u.quest = new_el
        self.attempt = None
        n = QUEST_PLAY_AVATAR_DAMAGE.get(self.quests[seat][1], 0)
        a = self.avatars.get(seat)
        if n and a:
            a.damage += n
            if a.damage >= a.card.health:
                self.over, self.how = seat, "avatar"

    def ability_applied(self, seat, element):
        """seat applied an ability at the quest it attempted (it is destroyed);
        the fourth quest wins the game (no SSM for it)."""
        self.supports.pop(element, None)
        q = self.attempt[1] if self.attempt and self.attempt[0] == seat else None
        if q and any(a == q and arch in QUEST_EXERTS_OPPOSING for a, arch in self.quests.values()):
            for u in self.units.values():
                if u.owner != seat and u.quest == q:
                    u.ready = False
                    u.exerted_at = self.turn
        if self.quests_done.get(seat, 0) >= 3:
            self.over, self.how = 3 - seat, "quests"

    def on_damage(self, seat, element):
        """seat picked element to take 1 damage."""
        if self.combat and self.combat.pickers and seat in self.combat.pickers:
            self.combat.pickers.remove(seat)
            if not self.combat.pickers:
                self.combat = None
        self.apply_damage(element)

    def apply_damage(self, element):
        """1 damage to a unit (destroyed at its health) or an avatar (defeat)."""
        u = self.units.get(element)
        if u:
            u.damage += 1
            if u.damage >= u.card.health:
                del self.units[element]
                c = self.combat
                if c and not c.closed and element in c.defenders and not any(e in self.units for e in c.defenders):
                    # "The defender withdrew from combat": the combat ends at once
                    # (no outcome, no damage picks; session 33, a damage tactic)
                    self.log(f"combat at {c.quest}: last defender {element} destroyed, combat over")
                    self.combat = None
                elif c and not c.closed and element in c.attackers and not any(e in self.units for e in c.attackers):
                    # "The attacker withdrew from combat": the same the other way
                    # round (session 40; the bots used to wait for an outcome)
                    self.log(f"combat at {c.quest}: last attacker {element} destroyed, combat over")
                    self.combat = None
            return
        for seat, a in self.avatars.items():
            if a.element == element:
                a.damage += 1
                if a.damage >= a.card.health:
                    self.over, self.how = seat, "avatar"

    def decide_pickers(self):
        """After the window closed: who takes damage (from the game server's
        outcome message if it came, else the totals; nothing = a tie)."""
        c = self.combat
        d = 3 - c.attacker
        if c.outcome == EV_ATTACKER_WINS:
            pickers = [d]
        elif c.outcome == EV_DEFENDER_WINS:
            pickers = [c.attacker]
        else:
            pickers = [d, c.attacker]
        by_totals = [d] if c.attack > c.defense else [c.attacker] if c.defense > c.attack else [d, c.attacker]
        if pickers != by_totals:
            self.log(f"combat outcome {c.outcome} but totals {c.attack}/{c.defense}")
        c.pickers = pickers

    def damage_candidates(self):
        c = self.combat
        if self.seat == c.attacker:
            if getattr(c, "quest_attempt", False):
                a = self.avatars.get(self.seat)
                return [(a.element, a.arch)] if a else []
            els = [e for e in c.attackers if e in self.units]
        else:
            els = [e for e in c.defenders if e in self.units]
        els.sort(key=lambda e: (not self.units[e].ready, e))
        cands = [(e, self.units[e].arch) for e in els]
        if self.seat != c.attacker:
            a = self.avatars.get(self.seat)
            if a:
                cands.append((a.element, a.arch))
        return cands

    # ---- game: receiving ---------------------------------------------------
    def handle(self, p):
        r = Reader(p)
        cid = skip_headers(r)
        if cid == LOGIN_RESULTS:
            ok, _expl, acct = r.int(), r.int(), r.int()
            if ok:
                self.account = acct
        elif cid == ADD_GROUPS:
            r.int()
            if r.int() != 1:
                return
            if skip_headers(r) != MATCH_CLASS:   # Match + Lobby levels (same ID)
                return
            if r.int():          # null PropertySet
                return
            skip_headers(r)
            props = {}
            for _ in range(r.int()):
                k = r.int()
                skip_headers(r)
                vt, _ = r.int(), r.int()
                if vt == 6:
                    props[k] = [r.int() for _ in range(r.int())]
                elif vt in (1, 2, 3):
                    props[k] = r.str() if vt == 3 else r.int()
                else:
                    break
            else:
                for _ in range(4):
                    r.int()
                for _ in range(5):
                    r.int()
                r.int()
                group = r.int()
                if isinstance(props.get(4006), str):
                    self.matches[props[4006]] = group
        elif cid == SETUP_GAME:
            self.seat, self.game = r.int(), r.int()
            self.log(f"SetupGame seat {self.seat} game {self.game}")
            self.ready_for_start()
        elif cid == FATAL and self.game is not None:
            self.game_error = "FatalError from the game server"
        elif cid == GSE:
            self.game_error = "GameServiceError"
            print(f"{T()} [{self.name}] GameServiceError", flush=True)
        elif cid in (INTRODUCE_CARD, BUTTON_PRESSED, CARD_SELECTED, ACTION_PLAYED, SSM, SELECT_DECK):
            player, game = r.int(), r.int()
            if self.game is None or game != self.game:
                return
            r.int(), r.int()
            for _ in range(r.int()):
                r.int(), r.int()
            if cid == INTRODUCE_CARD:
                element, arch = r.int(), r.int()
                if element // 1000000 == self.seat:
                    self.hand[element] = arch
                    self.drawn += 1
            elif cid == BUTTON_PRESSED and player != self.seat:
                b, t, state = r.int(), r.int(), r.int()
                if state in (STATE_MAIN, STATE_MULLIGAN):   # not PASSes (also button 1)
                    self.opp_buttons.append((b, t))
                self.on_button(player, b, t, state)
            elif cid == CARD_SELECTED:
                element, arch = r.int(), r.int()
                if self.turn == 0 and player in (1, 2) and player not in self.quests:
                    self.quests[player] = (element, arch)   # starting quests (first round)
                elif player != self.seat and self.turn > 0 and self.quest_element(player, element):
                    self.attempt = (player, element)        # the other seat's Quest Phase
                    self.quest_combat(player, element)
                elif player != self.seat and self.attempt and self.attempt[0] == player and element in self.supports:
                    self.ability_applied(player, element)
                elif player != self.seat and self.turn > 0 and self.combat and self.combat.closed:
                    if self.combat.pickers is None:
                        self.decide_pickers()
                    self.on_damage(player, element)
                elif player == self.seat:
                    self.hand.pop(element, None)
            elif cid == ACTION_PLAYED and player != self.seat:
                vals = [r.int() for _ in range(14)]
                self.on_action(player, vals[0], vals[1], vals[11], vals[3])
            elif cid == SELECT_DECK and player in (1, 2):
                vals = []
                while r.left():
                    try:
                        vals.append(r.int())
                    except Exception:
                        break
                quests = []
                for v in vals:   # the avatar (first one), then the four quests in deck order
                    if v < 100000000:
                        continue
                    kind = Card.of(v).kind
                    if kind == TYPE_AVATAR and player not in self.avatars:
                        e = player * 1000000 + AVATAR_SLOT
                        self.avatars[player] = Unit(e, v, player, None, 0)
                    elif kind == TYPE_QUEST and player in self.avatars and len(quests) < 4:
                        quests.append(v)
                self.deck_quests[player] = quests
            elif cid == SSM:
                v1 = self.read_vd_int(r)
                v2 = self.read_vd_int(r)
                state, _phase, event = r.int(), r.int(), r.int()
                self.ssm_count += 1
                if self.args.verbose > 1:
                    self.log(f"SSM p{player} v1={v1} state {state} event {event}")
                if state == STATE_QUEST_DONE and isinstance(v1, dict) and 1 in v1:
                    self.quest_finished(v1[1])
                if state != STATE_RESPONSE:
                    return
                if v1 == 1 and player == self.seat:
                    self.priority = (state, event)
                c = self.combat
                if c and not c.closed and event == EV_PRE_COMBAT and v1 == 0:
                    # the engine passed for a player with nothing to do
                    c.passes += 1
                    if c.passes >= 2:
                        c.closed = time.time()
                if c and event in (EV_ATTACKER_WINS, EV_DEFENDER_WINS):
                    c.outcome = event
                    c.closed = c.closed or time.time()
                if event == EV_DAMAGE:
                    self.ssm_damage.append(player)

    @staticmethod
    def read_vd_int(r):
        """A nullable ValueData holding an int (else None; the rest is skipped badly,
        but only response-state messages, which hold ints, are used)."""
        if r.int():
            return None
        r.header()
        vt, _ = r.int(), r.int()
        if vt in (1, 2):
            return r.int()
        if vt == 6:
            for _ in range(r.int()):
                r.int()
        elif vt == 13:
            return dict((r.int(), r.int()) for _ in range(r.int()))
        return None


async def think(args, scale=1.0):
    await asyncio.sleep(args.think * scale * random.uniform(0.7, 1.3))


# ---- --mode play: the bot's side of a game ------------------------------------
async def responder(bot, args, stop):
    """Answers priority windows and damage picks, on either player's turn."""
    while not stop.is_set() and not bot.game_error and bot.over is None:
        c = bot.combat
        x = bot.exert_sent
        if x and bot.ssm_count > x[1]:
            bot.exert_sent = None
        elif x and time.time() - x[0] > args.refuse_wait and c and not c.closed:
            # Nothing followed our exert: we still hold priority.  Either the
            # engine refused it (attack items in a raid: their bearer isn't
            # attacking), or it took it and gave priority straight back (seen
            # after an avatar's exert in a quest combat, the other seat having
            # nothing to do).  Units / avatar: taken, choose again; items /
            # abilities: refused, remembered, and we choose again.
            u = x[2]
            if u and u.card.kind in (TYPE_ITEM, TYPE_ABILITY, TYPE_TACTIC):
                bot.undo_exert()
                bot.stats.refused += 1
                print(f"{T()} [{bot.name}] exert of {u.arch} refused by the engine", flush=True)
            else:
                bot.exert_sent = None
                bot.stats.silent += 1
            bot.priority = (STATE_RESPONSE, EV_PRE_COMBAT)
            continue
        if c and c.closed and c.pickers is None and time.time() - c.closed > 1.5:
            bot.decide_pickers()
        if c and c.pickers and c.pickers[0] == bot.seat and not c.picked:
            c.picked = True
            await think(args, 0.5)
            cands = bot.damage_candidates()
            if not cands:
                # nothing of ours left in the combat (e.g. every attacker destroyed by
                # a damage tactic): assume the engine asks us for nothing
                print(f"{T()} [{bot.name}] no damage candidate left, no pick sent", flush=True)
                bot.stats.no_pick += 1
                c.pickers.remove(bot.seat)
                if not c.pickers:
                    bot.combat = None
                continue
            for i, (el, arch) in enumerate(cands):
                n = len(bot.ssm_damage)
                bot.select(el, arch)
                bot.stats.picks += 1
                try:
                    await bot.wait(lambda: bot.seat in bot.ssm_damage[n:] or bot.game_error, 4, "damage pick")
                    bot.on_damage(bot.seat, el)
                    break
                except TimeoutError:
                    bot.stats.retries += 1
                    bot.log(f"damage pick {el} not taken, {len(cands) - i - 1} left")
            else:
                bot.game_error = "no damage target taken"
            continue
        if bot.priority and c and not c.closed:
            bot.priority_event = bot.priority[1]
            bot.priority = None
            await think(args, 0.5)
            if bot.priority_event == EV_DAMAGE:
                # a damage window (e.g. a damage tactic's 70382): nothing to do here
                bot.button(BUTTON_DONE, bot.turn, STATE_RESPONSE)
                continue
            tac = pick_tactic(bot, args)
            if tac:
                el, arch, target = tac
                card = Card.of(arch)
                bot.action(el, arch, next(iter(card.actions.values())), target)
                bot.stats.tactics += 1
                continue
            pick = pick_exert(bot, args)
            if pick:
                u, base = pick
                bot.action(u.element, u.arch, u.card.actions[base])
                bot.stats.exerts += 1
                if u.card.kind in (TYPE_ITEM, TYPE_ABILITY):
                    bot.stats.support_exerts += 1
            else:
                bot.button(BUTTON_DONE, bot.turn, STATE_RESPONSE)
            continue
        if bot.priority and (not c or c.closed):
            # a window outside a combat's exert window: pass it
            st, _ = bot.priority
            bot.priority = None
            await think(args, 0.5)
            bot.button(BUTTON_DONE, bot.turn, st)
            continue
        bot.ev.clear()
        try:
            await asyncio.wait_for(bot.ev.wait(), 0.5)
        except asyncio.TimeoutError:
            pass


def pick_tactic(bot, args):
    """(element, archetype) of a tactic from the hand for this window: a
    known bonus tactic for our side of the combat (ATT attacking, DEF
    defending), cost 0 (power isn't modelled), with --tactic chance."""
    c = bot.combat
    side = "ATT" if bot.seat == c.attacker else "DEF"
    quest = bool(getattr(c, "quest_attempt", False))
    opposing = c.defenders if bot.seat == c.attacker else c.attackers
    for el, arch in sorted(bot.hand.items()):
        card = Card.of(arch)
        t = card.tactic
        if not t or side not in t[0] or card.cost != 0 or (arch, TACTIC, quest) in REFUSED:
            continue
        target = None
        if t[1] == "exert":
            us = [bot.units[e] for e in opposing if e in bot.units and bot.units[e].ready]
            if not us:
                continue
            target = (us[0].element, us[0].arch)
        elif t[1] == "damage":
            us = [bot.units[e] for e in opposing if e in bot.units]
            if not us:   # the avatar, when it is the one in the combat
                us = [a for a in bot.avatars.values() if a.owner != bot.seat and a.element in opposing]
                if not us and bot.seat == c.attacker and not c.defenders:
                    us = [a for a in bot.avatars.values() if a.owner != bot.seat]   # it defends this raid
            if not us:
                continue
            target = (us[0].element, us[0].arch)
        return (el, arch, target) if random.random() < args.tactic else None
    return None


def pick_exert(bot, args):
    """(card, action base) to exert in our priority window, or None (= PASS).
    Units first; items and abilities count only while their bearer (the
    avatar) fights: it defends a quest with no defending units, and it
    attacks only with a rare keyword, so attack items are tried once and
    remembered in REFUSED when the engine doesn't take them."""
    c = bot.combat
    quest = bool(getattr(c, "quest_attempt", False))
    ok = lambda u, base, stat: (u.ready and stat(u) > 0 and base in u.card.actions  # noqa: E731
                                and (u.arch, base, quest) not in REFUSED)
    mine = [s for s in bot.supports.values() if s.owner == bot.seat]
    if bot.seat == c.attacker:
        if random.random() > args.attack:
            return None
        if quest:   # a quest attempt: the avatar attacks
            us = [(a, EXERT_ATTACK) for a in [bot.avatars.get(bot.seat)] if a]
        else:
            us = [(bot.units[e], EXERT_ATTACK) for e in c.attackers if e in bot.units]
        us = [(u, b) for u, b in us if ok(u, b, lambda x: x.card.attack)]
        if not us and args.support_exerts:
            us = [(s, EXERT_S_ATTACK) for s in mine if s.card.kind == TYPE_ITEM and ok(s, EXERT_S_ATTACK, lambda x: x.card.attack)]
    else:
        if random.random() > args.defend:
            return None
        us = [(bot.units[e], EXERT_DEFENSE) for e in c.defenders if e in bot.units]
        us = [(u, b) for u, b in us if ok(u, b, lambda x: x.card.defense)]
        if not c.defenders:          # the avatar defends, with its items and abilities
            a = bot.avatars.get(bot.seat)
            if a and ok(a, EXERT_DEFENSE, lambda x: x.card.defense):
                us.append((a, EXERT_DEFENSE))
            if args.support_exerts:
                us += [(s, EXERT_S_DEFENSE) for s in mine if ok(s, EXERT_S_DEFENSE, lambda x: x.card.defense)]
    return us[0] if us else None


async def main_phase(bot, args, other_done):
    """Raids, then unit plays (the caller sends DONE)."""
    raided = set()
    for q in [bot.quests.get(bot.seat), bot.quests.get(3 - bot.seat)]:
        if not q or q[0] in raided:
            continue
        ready = [u for u in bot.units.values()
                 if u.owner == bot.seat and u.quest == q[0] and u.ready and u.turn < bot.turn and RAID in u.card.actions]
        if not ready:
            continue
        raided.add(q[0])
        await think(args)
        u = ready[0]
        bot.action(u.element, u.arch, u.card.actions[RAID])
        bot.stats.raids += 1
        await bot.wait(lambda: bot.combat is None or bot.over is not None or bot.game_error or other_done.is_set(),
                       args.stall, f"turn {bot.turn} raid at {q[0]}")
        if bot.over is not None or bot.game_error or other_done.is_set():
            return
    budget = args.plays
    mine = [s for s in bot.supports.values() if s.owner == bot.seat]
    abilities = sum(s.card.kind == TYPE_ABILITY for s in mine)
    used_slots = {sl for s in mine if s.card.kind == TYPE_ITEM for sl in s.card.slots}
    avatar = bot.avatars.get(bot.seat)
    limit = avatar.card.ability_limit if avatar else 3
    # items and abilities first (with --support chance each), then units
    hand = sorted(bot.hand.items(), key=lambda x: (Card.of(x[1]).kind == TYPE_UNIT, x[0]))
    for el, arch in hand:
        card = Card.of(arch)
        if card.cost > budget:
            continue
        if card.kind in (TYPE_ITEM, TYPE_ABILITY):
            if PLAY_CARD not in card.actions or random.random() > args.support:
                continue
            if card.kind == TYPE_ABILITY and abilities >= limit:
                continue
            if card.kind == TYPE_ITEM and used_slots & set(card.slots):
                continue
            await think(args)
            bot.action(el, arch, card.actions[PLAY_CARD])
            bot.stats.support_plays += 1
            if card.kind == TYPE_ABILITY:
                abilities += 1
            used_slots |= set(card.slots)
        elif card.kind == TYPE_UNIT and PLAY_UNIT in card.actions:
            own, opp = bot.quests.get(bot.seat), bot.quests.get(3 - bot.seat)
            q = own if (random.random() < args.home or not opp) else opp
            if not q:
                break
            await think(args)
            bot.action(el, arch, card.actions[PLAY_UNIT], q)
            bot.stats.plays += 1
        else:
            continue
        budget -= card.cost
        await asyncio.sleep(0.3)
        if budget <= 0:
            break


async def quest_phase(bot, args, finished):
    """Start of our turn (after the draw): with an ability in play from an
    earlier turn, attempt our own quest and apply the highest-level ability
    (the engine prompts nobody on the wire: two CardSelected, quest then
    ability).  SSM 70026 confirms a finished quest; the fourth wins."""
    # The turn goes Draw, Quest, Ready, Main: an ability exerted since our last
    # Ready Phase (turn - 2, e.g. for defense on the other's turn) is still
    # exerted, and with no ready ability the engine skips the Quest Phase; a
    # CardSelected then hits the Main Phase ("cardSelected returned false",
    # exception, FatalError).
    abil = [s for s in bot.supports.values()
            if s.owner == bot.seat and s.card.kind == TYPE_ABILITY and s.turn < bot.turn
            and (s.exerted_at is None or s.exerted_at < bot.turn - 2)]
    q = bot.quests.get(bot.seat)
    if not abil or not q or bot.turn < 3:
        return
    ab = max(abil, key=lambda s: (s.card.level, -s.element))
    done = bot.quests_done.get(bot.seat, 0)
    await think(args, 0.5)
    bot.select(q[0], q[1])
    bot.attempt = (bot.seat, q[0])
    c = bot.quest_combat(bot.seat, q[0])
    if c:
        # the other seat's units at our quest defend it: fight first
        bot.stats.quest_combats += 1
        await bot.wait(lambda: bot.combat is not c or finished(), args.stall, f"turn {bot.turn} quest combat")
        if finished():
            return
        if c.outcome == EV_DEFENDER_WINS:
            # lost, but the engine still asks for an ability to apply
            bot.stats.quest_lost += 1
            bot.log(f"turn {bot.turn}: quest combat lost, applying the ability anyway")
    await think(args, 0.5)
    bot.select(ab.element, ab.arch)
    bot.stats.quest_attempts += 1
    bot.ability_applied(bot.seat, ab.element)
    if bot.over is not None:
        bot.stats.quest_wins += 1
        return
    try:
        await bot.wait(lambda: bot.quests_done.get(bot.seat, 0) > done or finished(), args.refuse_wait + 3,
                       f"turn {bot.turn} quest {q[0]}")
        bot.stats.quests += 1
    except TimeoutError:
        bot.stats.quest_fails += 1
        print(f"{T()} [{bot.name}] turn {bot.turn}: quest {q[0]} with ability {ab.arch} (level {ab.card.level}) "
              f"not confirmed", flush=True)


CHEATS = ("select", "foreign", "button", "action", "quest", "garbage", "seat")


def cheat(bot, kind, turn):
    """--cheat: send one move the engine should refuse (a modified or buggy
    client), during our own Main Phase."""
    bot.stats.cheats += 1
    mine = next(iter(bot.hand), bot.seat * 1000000 + 1)   # any element when the hand is empty
    theirs = next((u for u in bot.units.values() if u.owner != bot.seat), None) or bot.avatars.get(3 - bot.seat)
    bot.log(f"turn {turn}: CHEAT {kind}")
    if kind == "select":        # CardSelected for a hand card outside a selection state
        bot.select(mine, bot.hand.get(mine, 0))
    elif kind == "foreign":     # CardSelected naming the other seat's card
        bot.select(theirs.element, theirs.arch)
    elif kind == "button":      # a button for a state we're not in (KEEP in the Main Phase)
        bot.send_game(game_cmd(BUTTON_PRESSED, 3, bot.seat, bot.game).int(BUTTON_KEEP).int(turn).int(STATE_MULLIGAN))
    elif kind == "action":      # ActionPlayed with an unknown card and action
        w = game_cmd(ACTION_PLAYED, 3, bot.seat, bot.game).int(987654).int(123).int(0)
        for _ in range(8):
            w.int(0)
        bot.send_game(w.int(10865 << 12).int(0).int(0))
    elif kind == "quest":       # Quest Phase pick in the Main Phase (session 33's crash)
        bot.select(bot.seat * 1000000 + 61, bot.deck_quests.get(bot.seat, [0, 0])[1])
    elif kind == "garbage":     # a CardSelected cut short
        bot.send_game(game_cmd(CARD_SELECTED, 3, bot.seat, bot.game).int(mine))
    elif kind == "seat":        # a move sent as the other player
        bot.send_game(game_cmd(BUTTON_PRESSED, 3, 3 - bot.seat, bot.game).int(BUTTON_DONE).int(turn).int(STATE_MAIN))


async def play_seat(bot, args, other_done):
    """One bot's side of a game, from SetupGame to its end."""
    await bot.wait(lambda: bot.seat is not None, 120, "SetupGame")
    await bot.wait(lambda: len(bot.hand) >= 6 or bot.game_error, 120, "opening hand")
    if bot.seat == 2:
        await bot.wait(lambda: any(b == BUTTON_KEEP for b, _ in bot.opp_buttons) or bot.game_error, 120, "seat 1 KEEP")
    await think(args)
    bot.button(BUTTON_KEEP, 0, STATE_MULLIGAN)
    bot.turn = 1
    resp = None
    if args.mode == "play":
        resp = asyncio.get_running_loop().create_task(responder(bot, args, other_done))
    turn = 1 if bot.seat == 1 else 2
    mark = bot.drawn
    finished = lambda: other_done.is_set() or bot.game_error or bot.over is not None  # noqa: E731
    try:
        while not finished():
            if turn > 1 or bot.seat == 2:
                # the other seat's DONE for the previous turn starts ours (for seat 1's
                # turn 1: seat 2's KEEP)
                want = (BUTTON_DONE, turn - 1) if turn > 1 else None

                def ready():
                    if finished():
                        return True
                    if want is None:
                        return any(b == BUTTON_KEEP for b, _ in bot.opp_buttons)
                    return want in bot.opp_buttons
                await bot.wait(ready, args.stall, f"turn {turn}")
                # our Draw Phase comes only after the other seat's end of turn
                # (its discards); a DONE before that is refused by the engine
                try:
                    await bot.wait(lambda: bot.drawn > mark or finished(), 15, f"turn {turn} draw")
                except TimeoutError:
                    bot.log(f"turn {turn}: no draw, going on")
            else:
                await bot.wait(lambda: any(b == BUTTON_KEEP for b, _ in bot.opp_buttons) or finished(), args.stall, "seat 2 KEEP")
            if finished():
                break
            if turn > args.turns:
                await think(args)
                bot.log(f"turn {turn}: conceding")
                bot.concede()
                bot.stats.concedes += 1
                other_done.set()
                break
            if args.mode == "play":
                await quest_phase(bot, args, finished)
                if finished():
                    break
                await main_phase(bot, args, other_done)
                if finished():
                    break
            if args.cheat and bot.name in args.cheaters and turn in args.cheat_turns:
                await think(args)
                kind = args.cheat if args.cheat != "all" else CHEATS[args.cheat_turns.index(turn) % len(CHEATS)]
                cheat(bot, kind, turn)
                await asyncio.sleep(2)
                if finished():
                    break
            await think(args)
            bot.button(BUTTON_DONE, turn, STATE_MAIN)
            bot.stats.turns += 1
            await asyncio.sleep(0.3)
            while len(bot.hand) > HAND_LIMIT:
                await asyncio.sleep(0.3)
                bot.discard(min(bot.hand))
            bot.log(f"turn {turn} done, hand {len(bot.hand)}, units {sum(u.owner == bot.seat for u in bot.units.values())}")
            mark = bot.drawn
            turn += 2
        if bot.over is not None and not other_done.is_set():
            other_done.set()
            if bot.how == "avatar":
                bot.stats.wins += 1
            bot.log(f"seat {bot.over} lost ({bot.how})")
    finally:
        if resp:
            resp.cancel()


async def run_pair(i, args, stats):
    a, b = Bot(args, f"{args.prefix}{i}a", stats), Bot(args, f"{args.prefix}{i}b", stats)
    await a.connect()
    await b.connect()
    for bot in (a, b):
        asyncio.get_running_loop().create_task(bot.pinger())
    n = 0
    await asyncio.sleep(i * args.stagger)
    while args.games == 0 or n < args.games:
        n += 1
        title = f"{a.name} load {n}"
        for bot in (a, b):
            bot.reset_game()
        a.create_match(title)
        await b.wait(lambda: title in b.matches, 15, "match " + title)
        group = b.matches[title]
        b.join(group, 2)
        await asyncio.sleep(0.5)
        b.set_ready(group)
        await asyncio.sleep(0.3)
        a.set_ready(group)
        t0 = time.time()
        stats.games_started += 1
        print(f"{T()} pair {i}: game {n} (match {group}) starting", flush=True)
        other_done = asyncio.Event()
        try:
            await asyncio.gather(play_seat(a, args, other_done), play_seat(b, args, other_done))
            err = a.game_error or b.game_error
            if err:
                stats.errors += 1
                print(f"{T()} pair {i}: game {n} error: {err}", flush=True)
            else:
                stats.games_done += 1
                stats.game_times.append(time.time() - t0)
                loser = a if a.over else b if b.over else None
                how = (f"seat {loser.over} lost by {'avatar defeat' if loser.how == 'avatar' else 'four quests'}"
                       if loser else "conceded")
                print(f"{T()} pair {i}: game {n} over after {time.time() - t0:.0f} s, turn {max(a.turn, b.turn)}, {how}",
                      flush=True)
        except TimeoutError as e:
            stats.stalls += 1
            print(f"{T()} pair {i}: game {n} STALLED: {e}", flush=True)
            for bot in (a, b):
                c = bot.combat
                if c:
                    print(f"{T()}   [{bot.name}] seat {bot.seat} turn {bot.turn} combat attacker {c.attacker} "
                          f"quest {c.quest} {c.attack}/{c.defense} passes {c.passes} closed {bool(c.closed)} "
                          f"outcome {c.outcome} pickers {c.pickers} ssm_damage {bot.ssm_damage}", flush=True)
                if bot.game is not None:
                    bot.concede()
        other_done.set()
        await asyncio.sleep(3)
        for bot in (a, b):
            bot.leave(group)
        a.matches.pop(title, None)
        b.matches.pop(title, None)
        if a.game_error == "closed" or b.game_error == "closed":
            return
        await asyncio.sleep(args.pause)


# ---- process sampling ------------------------------------------------------
def find_procs():
    out = {}
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                argv = f.read().split(b"\0")
        except OSError:
            continue
        name = os.path.basename(argv[0]).decode(errors="replace")
        if name == "lon_server":
            out[int(pid)] = "lon_server"
        elif b"--gameserver" in argv and name.lower().endswith("lonhost.exe"):
            user = next((a.decode()[11:] for a in argv if a.startswith(b"--username=")), "?")
            out[int(pid)] = user
    return out


def proc_stat(pid):
    with open(f"/proc/{pid}/stat") as f:
        parts = f.read().rsplit(")", 1)[1].split()
    ticks = int(parts[11]) + int(parts[12])
    rss = int(parts[21]) * os.sysconf("SC_PAGE_SIZE")
    return ticks, rss


async def sampler(args, stats):
    hz = os.sysconf("SC_CLK_TCK")
    last = {}
    t_last = time.time()
    peaks = {}
    while True:
        await asyncio.sleep(args.sample)
        now = time.time()
        parts = []
        for pid, name in sorted(find_procs().items(), key=lambda x: x[1]):
            try:
                ticks, rss = proc_stat(pid)
            except OSError:
                continue
            cpu = (ticks - last[pid]) / hz / (now - t_last) * 100 if pid in last else 0
            last[pid] = ticks
            peaks[name] = max(peaks.get(name, 0), rss)
            parts.append(f"{name} {rss / 2**20:.0f}MB {cpu:.0f}%")
        t_last = now
        print(f"{T()} SAMPLE games {stats.games_started} started / {stats.games_done} done / "
              f"{stats.stalls} stalled / {stats.errors} errors, {stats.turns} turns, {stats.raids} raids, "
              f"{stats.plays} plays | " + ", ".join(parts), flush=True)
        stats.peaks = peaks


async def main_async(args):
    stats = Stats()
    stats.peaks = {}
    asyncio.get_running_loop().create_task(sampler(args, stats))
    pairs = [asyncio.create_task(run_pair(i, args, stats)) for i in range(1, args.pairs + 1)]
    try:
        if args.duration:
            await asyncio.wait(pairs + [asyncio.create_task(asyncio.sleep(args.duration))], timeout=args.duration)
        else:
            await asyncio.gather(*pairs)
    finally:
        t = stats.game_times
        print(f"{T()} SUMMARY games started {stats.games_started}, finished {stats.games_done} "
              f"({stats.wins} avatar defeats, {stats.concedes} concedes), stalled {stats.stalls}, errors {stats.errors}, "
              f"turns {stats.turns}, raids {stats.raids}, plays {stats.plays}, exerts {stats.exerts}, "
              f"damage picks {stats.picks} ({stats.retries} refused, {stats.no_pick} with no candidate), "
              f"tactics {stats.tactics}, items/abilities played {stats.support_plays}, exerted {stats.support_exerts} "
              f"({stats.refused} exerts refused, {stats.silent} silent), quests {stats.quests}/{stats.quest_attempts} attempts "
              f"({stats.quest_fails} unconfirmed, {stats.quest_wins} four-quest wins, "
              f"{stats.quest_combats} quest combats, {stats.quest_lost} lost)"
              + (f", cheats sent {stats.cheats}" if stats.cheats else "")
              + (f", game time avg {sum(t) / len(t):.0f} s" if t else ""), flush=True)
        print(f"{T()} PEAK RSS " + ", ".join(f"{k} {v / 2**20:.0f}MB" for k, v in sorted(stats.peaks.items())), flush=True)


def main():
    global CARDS
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=15783)
    ap.add_argument("--mode", choices=("play", "pass"), default="play")
    ap.add_argument("--pairs", type=int, default=2, help="bot pairs = games at once")
    ap.add_argument("--games", type=int, default=1, help="games per pair (0 = until Ctrl-C / --duration)")
    ap.add_argument("--turns", type=int, default=None,
                    help="the active player concedes after this many turns (default 10 pass / 40 play)")
    ap.add_argument("--plays", type=int, default=3, help="power a bot spends on units per turn (play mode)")
    ap.add_argument("--home", type=float, default=0.85, help="chance a unit goes to its own quest (else the other's)")
    ap.add_argument("--attack", type=float, default=0.9, help="chance to exert an attacker when it has priority")
    ap.add_argument("--defend", type=float, default=0.5, help="chance to exert a defender when it has priority")
    ap.add_argument("--support", type=float, default=0.8,
                    help="chance to play an item / ability from the hand when it fits (play mode)")
    ap.add_argument("--tactic", type=float, default=0.6,
                    help="chance to play a matching bonus tactic in a combat window (play mode)")
    ap.add_argument("--no-support-exerts", dest="support_exerts", action="store_false",
                    help="never exert items / abilities in combat")
    ap.add_argument("--refuse-wait", type=float, default=4,
                    help="seconds without an answer after an exert = refused by the engine")
    ap.add_argument("--think", type=float, default=1.5, help="seconds before each move (±30%%)")
    ap.add_argument("--stall", type=float, default=90, help="seconds without the expected move = stalled game")
    ap.add_argument("--stagger", type=float, default=2, help="seconds between pair starts")
    ap.add_argument("--pause", type=float, default=3, help="seconds between a pair's games")
    ap.add_argument("--sample", type=float, default=10, help="seconds between RSS/CPU samples")
    ap.add_argument("--duration", type=float, default=0, help="stop after this many seconds")
    ap.add_argument("--prefix", default="lt", help="bot names: PREFIX<n>a / PREFIX<n>b")
    ap.add_argument("--cheat", choices=CHEATS + ("all",), default=None,
                    help="one bot sends a move the engine should refuse (robustness test)")
    ap.add_argument("--cheaters", default="lt1a", help="comma list of bot names that cheat")
    ap.add_argument("--cheat-turns", default="3", help="comma list of turns to cheat on")
    ap.add_argument("-v", "--verbose", action="count", default=0, help="-vv: also every StateSpecificMessage")
    args = ap.parse_args()
    args.cheaters = set(args.cheaters.split(","))
    args.cheat_turns = [int(t) for t in args.cheat_turns.split(",")]
    if args.turns is None:
        args.turns = 40 if args.mode == "play" else 10
    if args.mode == "play":
        from carddata import CardData
        CARDS = CardData()
    try:
        asyncio.run(main_async(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
