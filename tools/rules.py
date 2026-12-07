#!/usr/bin/env python3
"""Legends of Norrath rules: RuleSetData records (data/archetypes/
ruleStorage.dat) decoded into expression trees, plus a readable rendering.

A card's actions (actionStorage.dat, see carddata.py) point at rules:
action property 12 = the effect, 20 = the requirement ("can this be used
now?").  Rules and actions share one ID space (base * 4096 + variant), and an
action's own rules sit right after its ID.  Rules also point at other rules
(query filter keys 671/675 hold rule IDs; macro rules are reusable target
selectors).

RuleSetData (5, v2): rule ID, then one nullable root node.  Every node is a
serialized object (lonproto format: one header per class level, all carrying
the most derived class ID; the base classes' levels are read inside the
derived reader, so the header order is derived-first here).  Node classes and
their fields, from each class's read (vtable slot 9) and write (slot 10, which
labels the fields) in LegendsOfNorrath.dll:

  ExpressionTreeNode (39)   props: map key -> ValueData (the node's operands)
  QueryNode (41)            ExpressionTreeNode + filter: a second map
  Expression (25)           QueryNode + left, right (nullable nodes); the
                            And/Or/</>/==/!=/+/-/*/Min/Max/Negate/IsBorneBy
                            subclasses add nothing
  IfThenExpression (28)     Expression (left = condition, right = then) + else
  EachExpression (35)       CardListTarget, PlayArea, then Expression
  HasPropertyExpression(433) Expression + 2 ints; Sum (70035) the same
  DivideRoundExpression(349) Expression + 1 int
  ActionNode (44)           ExpressionTreeNode + NodeTarget (what it acts on,
                            or a command: 10 = sequence of props[28], ...),
                            Install Action Event, Install Action Phase,
                            object, PreventBy_Text, Force, PropertyKey
  ValueNode (40)            ExpressionTreeNode + Property, NodeProperty,
                            PlayArea, a ValueData constant, 2 ints (the last
                            = which target's Property is read)
  SetEnvironmentNode (74)   ExpressionTreeNode + Target Playarea, string,
                            v2+ int, v3+ int
  TargetQueryNode (75)      QueryNode + Pile, Not, Target1_Text, Target2_Text
                            (MessageText), ModifierKey, AltPlayArea
  PileQueryNode (76)        QueryNode + Pile, Comparison, one inline object
  LastActionQueryNode (47)  QueryNode + EventID, EventCausedBy
  MacroNode                 ExpressionTreeNode + Macro (1 This, 2 Bearer,
                            3 UnFriendly, 4 Enemy Of, 5 LastEventCard; EQ
                            adds 70001-70004); props[47] = a target code
  MoveActionNode (115)      ExpressionTreeNode + MoveTo, MoveFrom,
                            MovePosition, NodeProperty, EmitEvent
  EmitTextMessageNode (48)  ExpressionTreeNode + Message (MessageText),
                            target class
  ActionPlayNode (49)       ExpressionTreeNode + PlayArea ID, Play_Text,
                            v3+ Playdefault, v4+ Playnoeffect
  MessageText (337, v2)     a message ID (msgStorageen.dat)
The EQ* classes (EQActionNode 70025, EQValueNode 70049, EQTargetQueryNode
70038, EQPileQueryNode 70033, EQMacroNode 70023, EQEachExpression 70034,
EQLastActionQueryNode 70036, EQActionPlayNode 70039, EQSumExpression 70035)
only add a header level.

usage:
  rules.py RULEID...             one rule as a tree
  rules.py action ACTIONID...    an action with its rules (and the rules
                                 those point at)
  rules.py card NAME|ID          every action of a card with its rules
  rules.py stats                 node classes / targets / keys over all rules
  rules.py raw RULEID            the parsed tree as JSON
"""
import collections, json, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lonproto import Reader, class_name

# ---- names ---------------------------------------------------------------
# ActionNode NodeTarget (field 0x10): ActionNode::evaluate (0x10023f70)
# switches on it and calls one vtable slot per value; the slot functions'
# log strings name them (tools/re/actiontypes.py).  Upper case = a command
# rather than a target.  Unlisted 21-94 = "default target" (EQ resolves them
# with EQGame::getNodeTarget, codes from 70074 up).
NODE_TARGETS = {
    1: "this", 2: "target1", 3: "target2", 4: "last played card", 5: "owner",
    6: "COMMAND OBJECT", 7: "draw deck", 8: "turn properties", 9: "REVEAL",
    10: "SEQUENCE", 11: "DISCARD PILE", 12: "hand", 13: "CUSTOM DIALOG",
    14: "VALID TARGETS", 15: "last owner", 16: "opponent's draw deck",
    17: "target's owner", 18: "COMMAND OBJECT 2", 19: "PICK LIST",
    20: "dynamic card", 22: "PUSH PHASE", 27: "EVENT", 55: "origin",
    58: "target3", 59: "target4", 60: "query item", 62: "active player",
    65: "WHILE", 95: "REMOVE INSTALLED ACTION",
    # 999 / 1000: ActionNode::evaluate calls vtable slots 52 / 53, whose
    # asserts say "target == MappedAttributeMod" / "target == create"
    # (session 22; CreateObject's map: 0 where, 1 archetype filter, 2 owner).
    999: "ATTRIBUTE MOD", 1000: "CREATE OBJECT",
    # EQ codes (EQGame::getNodeTarget 0x102622ed); 70074/70075 named from
    # how cards use them ("heal damage on your avatar", "gain power").
    70074: "your avatar", 70075: "you", 70077: "controlling player",
}
# Play-area codes (Game::getPlayArea 0x100d0280; EQGame::getPlayArea
# 0x10261ff0 adds 70074+).
PLAY_AREAS = {
    1: "target", 2: "target2", 6: "draw deck", 7: "discard pile", 11: "hand",
    17: "this", 25: "owner of this", 29: "last played card",
    30: "opponent's hand", 35: "opponent's draw deck", 48: "dynamic card",
    55: "dynamic card 2", 58: "opponent's discard pile", 1055: "origin",
    1056: "active player", 1058: "target3", 1059: "target4",
    1060: "query item", 1061: "origin's bearer", 1062: "active player",
    70074: "your avatar", 70075: "you", 70077: "controlling player",
}
# ValueNode NodeProperty selectors (ValueNode::evaluate 0x101d9780, session
# 21): Property and NodeProperty both 0 = the stored constant; otherwise
# these NodeProperty values come first ("True node, this is always true"
# ...), anything else reads Property of the node's target.  The constant
# field of a True/False node is unused (False), which the renderer showed
# before session 21, so 16178 "always true" branches read "= False".
VALUE_SELECTORS = {24: "random number", 52: "custom number",
                   53: "custom number 2", 66: "False", 67: "True",
                   68: "is a cost response", 69: "number of previously selected targets",
                   80: "string-int map value", 81: "string-int map target"}

# Pile codes of Target/PileQuery nodes, as the engine names them in its
# command log (host LON_CMDLOG=1: "EQPileQueryNode::getCards N" then
# "pile: NAME", session 21).  Other codes fall back to PLAY_AREAS.
PILES = {12: "hand", 24: "forced active cards", 70195: "all active cards"}


def pile(c):
    return PILES.get(c) or play_area(c)


# MacroNode::getTarget 0x1015ee81 (1-5), EQMacroNode 0x102c2241 (70001+);
# props[47] = the target the macro compares with.
MACROS = {1: "This", 2: "Bearer", 3: "UnFriendly", 4: "Enemy Of",
          5: "LastEventCard", 70001: "Friendly",
          70002: "Within Range of Quest", 70003: "Friendly To",
          70004: "Has Same Faction As"}
# PileQueryNode Comparison (field 0x20; switch at 0x1017d2bb): 7 = the count
# itself, else count <op> value.
COMPARISONS = {1: "==", 2: "<", 3: ">", 4: "!=", 5: "<=", 6: ">=", 7: "count"}
# ActionNode / ETN property keys (mNodeKeyValueMap[k...Key]).  Only the
# ones confirmed from the DLL's asserts or obvious from use are named.
NODE_KEYS = {
    # ActionNode::buildCommandObject (base 0x10028060, EQ 0x101e7fe0) is a
    # switch over these keys with a log string per case; the command keys
    # (22-36, 88, 89) come from mNodeKeyValueMap[k...Key] asserts.  The
    # effect keys act on the node's target; 17/20/90/102 use its PropertyKey.
    0: "event", 1: "dummy event", 2: "install action", 3: "uninstall action",
    4: "discard", 5: "add keyword", 6: "remove keyword",
    7: "suppress effect", 8: "8 (two values)", 9: "valid action filter",
    10: "attach", 11: "cancel all", 12: "cancel event",
    13: "add attribute-mod filter", 14: "remove attribute-mod filter",
    15: "add inherited game text", 16: "remove inherited game text",
    17: "add", 18: "clone", 19: "suppress game text", 20: "set",
    22: "count", 23: "target text", 24: "random", 25: "target slot",
    26: "play area", 27: "show all", 28: "children", 29: "command object",
    30: "valid targets", 31: "validate count", 33: "text message",
    34: "phase", 35: "button 1 text", 36: "button 2 text", 47: "target",
    49: "draw cards", 73: "introduce card", 74: "add token",
    75: "remove token", 76: "remove from play", 77: "ready", 78: "exert",
    79: "value", 82: "pause display", 83: "set phase dialog",
    84: "lose game", 85: "win game", 86: "play sound",
    87: "add to integer list", 88: "action", 89: "check",
    90: "remove property", 91: "get top card", 92: "change turn",
    93: "clear hinting", 94: "show UI effect", 95: "show arrow",
    96: "hide arrows", 98: "info box", 102: "remove property",
    4125: "wait for",
    70001: "destroy", 70002: "damage", 70003: "melee battle",
    70004: "cost modifier", 70005: "cost modifier for target",
    70006: "remove damage", 70007: "ranged battle", 70008: "withdraw",
    70010: "reveal card", 70011: "prompt AI", 70012: "pop cursor",
    70013: "push cursor", 70014: "increase quests complete", 70016: "shift",
}
# Card property values with names (key -> value -> name).  71187 combat
# state: a game trace (host LON_TRACE_PROP=71187, session 20) shows 70002 at
# rest, 70010 for the attacking player and units, 70011 for the defender;
# the query filter matcher (0x1026a698) treats some filter values as groups:
# 70009 = any of 70004/5/7/8/10/11, 70010 also 70004, 70011 also 70005/70008,
# 70003 = 70004/70005, 70006 = 70007/70008 (melee / ranged, probably).
# Session 21: EQMeleeCombatState / EQRangedCombatState vtable slots 82/83
# return the attacker's / defender's state: melee 70010/70011, ranged
# 70007/70008.
VALUE_NAMES = {71187: {70002: "not in combat", 70003: "melee combatant?",
                       70004: "attacking (?)", 70005: "defending (?)",
                       70006: "ranged combatant?", 70007: "attacking (ranged)",
                       70008: "defending (ranged)", 70009: "any combatant",
                       70010: "attacking", 70011: "defending"}}

# Turn phases (EQGame::getActiveActionsAndCards "phase: N" in the game log
# next to the phase dialog texts); 41 = start of game.
PHASES = {41: "start of game", 70057: "Main Phase", 70058: "Draw Phase",
          70059: "Quest Phase", 70060: "Ready Phase"}

# Game events (session 21).  An event is a state pushed on the rules state
# machine (event object +0xf4 = ID, set by 0x1018d730, pushed by
# StateMachine::pushState 0x101a8fd0); the game log shows each one as
# "GENERATEEVENT: N".  Sources: the order of GENERATEEVENT lines in played
# games next to the engine's state labels, the turn scripts (base rules
# 1000059 Ready, 1000060 Quest, 1000061 Main, 1000062 Draw), the combat state
# vtables (slots 75-80 hand out 70361/70386/-/70387/70388/70362; ranged has
# no 70362), and the card texts of the rules that check each event.  "?" =
# inferred from card texts only, not seen in a game yet.  A LastActionQuery
# on an event is usually a timing gate ("while the current event is ...").
EVENTS = {
    13: "card put into a discard pile", 17: "card drawn",
    22: "card played", 50: "card discarded (from hand)",
    55: "card play announced (prevent check)", 67: "card leaves play?",
    76: "card about to be played", 78: "card about to go to a discard pile",
    394: "card readied", 395: "card exerted",
    10000: "player loses the game", 10001: "player wins the game?",
    70361: "combat: pre-combat", 70362: "combat: damage step (melee)",
    70363: "start of turn", 70364: "Ready Phase begins",
    70365: "Ready Phase ends", 70366: "Quest Phase begins",
    70367: "Quest Phase ends", 70368: "player attempts a quest",
    70369: "ability being applied at a quest",
    70370: "ability applied at a quest", 70371: "quest completed",
    70372: "quest completed (after rewards)", 70373: "quest played",
    70374: "quest attempt ends", 70375: "Main Phase begins",
    70376: "Main Phase ends", 70377: "Draw Phase begins",
    70378: "Draw Phase ends", 70379: "end of turn",
    70380: "card about to be destroyed", 70381: "card destroyed",
    70382: "card about to take damage", 70383: "card took damage",
    70384: "raid begins", 70385: "raid ends",
    70386: "combat: after the attack", 70387: "attacker wins the combat",
    70388: "defender wins the combat", 70389: "exerted for defense",
    70392: "exerted for attack", 70393: "exerted for damage bonus",
    70396: "combat tied", 70397: "combat: initial", 70405: "start of game: hands dealt",
    70406: "combat begins", 70407: "end of turn (before)",
    70408: "unit moves to a quest", 70409: "combat ends",
    70417: "turn begins", 70418: "card being destroyed",
    70420: "start of game: fabled", 70447: "becomes light",
    70448: "becomes shadow?", 70449: "faction changed?",
    70469: "player gains power", 70470: "level token placed at a quest",
    70471: "damage healed?", 70474: "card about to shift", 70475: "card shifted",
    70518: "after the draw", 70520: "avatar/item exerted for attack",
    70521: "?", 70531: "?", 70533: "card stays exerted in the Ready Phase",
    70547: "token put on a card?", 70561: "card joins the combat",
}

# Action property 15 = the action's timing (session 23): the event a passive
# fires on / an active action is offered in.  Every action has one.  Two
# values are not events: 1 on continuous passives (always checked; 927 of 931
# are passive) and 27 on Play, raid and [MAIN] actions (no event: the player
# picks the moment).  Property 18 = the phase the action is limited to
# (PHASES; 27 = any phase): 1853 of the 1859 timing-27 actions are Main Phase.
TIMINGS = {1: "always (continuous)", 27: "player's choice (no event)"}


# Hidden marker keywords that card rules set and clear (session 23, checked
# in a game with LON_CMDLOG=1 on Searcher of Valor / Valorous Patron).
MARKERS = {70750: "won this combat", 70423: "in this combat",
           70530: "destroy after this combat",
           70666: "card a shift just made"}


def timing_name(t):
    return TIMINGS.get(t) or f"“{EVENTS.get(t, f'event {t}')}”"


def event_name(e):
    return f"{e} ({EVENTS[e]})" if e in EVENTS else str(e)
OPS = {
    "AndExpression": "and", "OrExpression": "or", "LessThanExpression": "<",
    "GreaterThanExpression": ">", "EqualToExpression": "==",
    "GreaterEqualExpression": ">=", "LessEqualExpression": "<=",
    "NotEqualToExpression": "!=", "AddExpression": "+",
    "SubtractExpression": "-", "MultiplyExpression": "*",
    "MinExpression": "min", "MaxExpression": "max",
    "NegateExpression": "not", "IsBorneByExpression": "is borne by",
    "RepeatExpression": "repeat", "EQSumExpression": "sum",
    "DivideRoundExpression": "divide/round",
    "HasPropertyExpression": "has property",
}


def node_target(c):
    return NODE_TARGETS.get(c, str(c))


def play_area(c):
    return PLAY_AREAS.get(c, str(c))


# ---- parsing -------------------------------------------------------------
class RuleParser:
    """Reads one serialized node tree.  Each node becomes a dict with 'cls'
    (class name) and its fields."""

    def __init__(self, data):
        self.r = Reader(data)

    def peek(self):
        return Reader(self.r.data[self.r.pos:]).int()

    def hdr(self, cid):
        c, v = self.r.header()
        if c != cid:
            raise ValueError(f"header {c} where {cid} expected at {self.r.pos}")
        return v

    def nullable(self):
        return None if self.r.int() else self.obj()

    def value_data(self):
        """ValueData (22, v4): type, flag, value.  1 bool, 2 int, 3 str,
        5/9/10 nullable object, 6 int list, 7 str list, 8 object list,
        13 int->int map, 14 int->object map."""
        r = self.r
        self.hdr(22)
        t = r.int()
        r.int()
        if t in (1, 2):
            v = r.int()
            return bool(v) if t == 1 else v
        if t == 3:
            return r.str()
        if t in (5, 9, 10):
            return self.nullable()
        if t == 6:
            return [r.int() for _ in range(r.int())]
        if t == 7:
            return [r.str() for _ in range(r.int())]
        if t == 8:
            return [self.obj() for _ in range(r.int())]
        if t == 13:
            return {r.int(): r.int() for _ in range(r.int())}
        if t == 14:
            return {r.int(): self.obj() for _ in range(r.int())}
        raise ValueError(f"ValueData type {t} not decoded")

    def map(self):
        return {self.r.int(): self.obj() for _ in range(self.r.int())}

    # one method per class level; c = the most derived class ID
    def etn(self, n, c):
        self.hdr(c)
        n["props"] = self.map()

    def query(self, n, c):
        self.hdr(c)
        self.etn(n, c)
        n["filter"] = self.map()

    def expression(self, n, c):
        self.hdr(c)
        self.query(n, c)
        n["left"] = self.nullable()
        n["right"] = self.nullable()

    def ifthen(self, n, c):
        self.hdr(c)
        self.expression(n, c)
        n["else"] = self.nullable()

    def each(self, n, c):
        self.hdr(c)
        n["card_list_target"], n["play_area"] = self.r.int(), self.r.int()
        self.expression(n, c)

    def expr_ints(self, count):
        def f(n, c):
            self.hdr(c)
            self.expression(n, c)
            n["ints"] = [self.r.int() for _ in range(count)]
        return f

    def action(self, n, c):
        r = self.r
        v = self.hdr(c)
        self.etn(n, c)
        n["target"], n["event"], n["phase"] = r.int(), r.int(), r.int()
        n["object"] = self.nullable()
        n["prevent_text"] = self.nullable() if v > 1 else r.str()
        n["force"] = r.int()
        n["property_key"] = r.int() if v > 2 else 0

    def value(self, n, c):
        r = self.r
        self.hdr(c)
        self.etn(n, c)
        n["property"], n["node_property"], n["play_area"] = r.int(), r.int(), r.int()
        n["value"] = self.value_data()
        n["unknown"], n["of"] = r.int(), r.int()

    def set_env(self, n, c):
        r = self.r
        v = self.hdr(c)
        self.etn(n, c)
        n["var"], n["string"] = r.int(), r.str()
        n["ints"] = [r.int() for _ in range((v > 1) + (v > 2))]

    def target_query(self, n, c):
        r = self.r
        v = self.hdr(c)
        self.query(n, c)
        n["pile"], n["not"] = r.int(), bool(r.int())
        n["target1_text"] = self.nullable() if v > 1 else r.str()
        n["target2_text"] = self.nullable() if v > 1 else r.str()
        n["modifier_key"] = r.int()
        n["alt_play_area"] = self.nullable()

    def pile_query(self, n, c):
        self.hdr(c)
        self.query(n, c)
        n["pile"], n["comparison"] = self.r.int(), self.r.int()
        n["value"] = self.obj()

    def last_action(self, n, c):
        self.hdr(c)
        self.query(n, c)
        n["event_id"], n["caused_by"] = self.r.int(), self.r.int()

    def macro(self, n, c):
        self.hdr(c)
        self.etn(n, c)
        n["macro"] = self.r.int()

    def move(self, n, c):
        r = self.r
        self.hdr(c)
        self.etn(n, c)
        n["move_to"], n["move_from"], n["position"] = r.int(), r.int(), r.int()
        n["node_property"], n["emit_event"] = r.int(), r.int()

    def emit_text(self, n, c):
        v = self.hdr(c)
        self.etn(n, c)
        n["message"] = self.nullable() if v > 1 else self.r.str()
        n["target_class"] = self.r.int()

    def action_play(self, n, c):
        r = self.r
        v = self.hdr(c)
        self.etn(n, c)
        n["play_area"] = r.int()
        n["text"] = self.nullable() if v > 1 else r.str()
        n["default"] = r.int() if v > 2 else 0
        n["no_effect"] = r.int() if v > 3 else 0

    def message_text(self, n, c):
        v = self.hdr(c)
        n["message"] = self.r.int()
        if v < 2:
            raise ValueError("MessageText v1 not decoded")

    def wrap(self, base):
        def f(n, c):
            self.hdr(c)
            base(n, c)
        return f

    def readers(self):
        L = {39: self.etn, 41: self.query, 28: self.ifthen, 35: self.each,
             433: self.expr_ints(2), 349: self.expr_ints(1),
             44: self.action, 40: self.value, 74: self.set_env,
             75: self.target_query, 76: self.pile_query, 47: self.last_action,
             115: self.move, 48: self.emit_text, 49: self.action_play,
             337: self.message_text}
        for c in (25, 26, 27, 29, 30, 31, 32, 33, 34, 36, 37, 38, 50, 127,
                  135, 145):
            L[c] = self.expression
        L.update({70025: self.wrap(self.action), 70049: self.wrap(self.value),
                  70038: self.wrap(self.target_query),
                  70033: self.wrap(self.pile_query), 70023: self.wrap(self.macro),
                  70034: self.wrap(self.each),
                  70036: self.wrap(self.last_action),
                  70039: self.wrap(self.action_play),
                  70035: self.wrap(self.expr_ints(2)),
                  367: self.wrap(self.expression)})
        return L

    def obj(self):
        c = self.peek()
        if c == 22:                      # a bare ValueData (map values)
            return self.value_data()
        if not hasattr(self, "_L"):
            self._L = self.readers()
        if c not in self._L:
            raise ValueError(f"node class {c} ({class_name(c)}) not decoded")
        n = {"cls": class_name(c)}
        self._L[c](n, c)
        return n


def parse_rule(data, rid=None):
    """RuleSetData bytes -> root node (or None)."""
    p = RuleParser(data)
    p.hdr(5)
    got = p.r.int()
    if rid is not None and got != rid:
        raise ValueError(f"rule {got} where {rid} expected")
    root = p.nullable()
    if p.r.left():
        raise ValueError(f"{p.r.left()} bytes left over")
    return root


class Rules:
    """All rules, parsed on demand.  Needs a carddata.CardData (for the rule
    store, actions, message strings and enum names)."""

    def __init__(self, cd):
        self.cd = cd
        self.store = cd.rule_ids
        self._cache = {}

    def __contains__(self, rid):
        return rid in self.store

    def get(self, rid):
        if rid not in self._cache:
            self._cache[rid] = parse_rule(self.store.raw(rid), rid) if rid in self.store else None
        return self._cache[rid]

    # ---- rendering -------------------------------------------------------
    def key_name(self, k, card_key=False):
        """card_key: a card property (query filters, property reads), else
        a node key (the props map of action/macro/... nodes)."""
        name = self.cd_key(k) if card_key else (NODE_KEYS.get(k) or self.cd_key(k))
        return f"{k} {name}" if name else str(k)

    def cd_key(self, k):
        from carddata import KEYS
        return KEYS.get(k)

    def scalar(self, key, v):
        """A constant, with a name when the key says what it is."""
        if isinstance(v, bool) or not isinstance(v, int):
            return repr(v)
        if key in VALUE_NAMES and v in VALUE_NAMES[key]:
            return f"{v} ({VALUE_NAMES[key][v]})"
        if key == 1 and v in EVENTS:            # node key 1 = dummy event
            return event_name(v)
        if key is not None and key in self.cd_key_enums():
            name = self.cd.enum_name(key, v)
            if name != str(v):
                return f"{v} ({name})"
        if v in self.store and v > 1000000:
            return f"rule {v}"
        if v >= 0x80000000:
            return f"NOT {v - 0x80000000}"
        return str(v)

    def cd_key_enums(self):
        from carddata import KEY_ENUM
        return KEY_ENUM

    def message(self, node):
        if isinstance(node, dict) and node.get("cls") == "MessageText":
            t = self.cd.message(node["message"])
            return f"msg {node['message']}" + (f' "{t}"' if t else "")
        return repr(node)

    def render(self, n, ind=0, key=None):
        """Node tree -> list of text lines."""
        p = "  " * ind
        if n is None:
            return [p + "null"]
        if isinstance(n, list):
            out = []
            for x in n:
                out += self.render(x, ind, key)
            return out
        if isinstance(n, dict) and "cls" not in n and key == 0 and set(n) == {0, 1, 2}:
            return [p + f"event {event_name(n[2])} from {node_target(n[0])} to {node_target(n[1])}"]
        if isinstance(n, dict) and "cls" not in n:
            return [p + "{" + ", ".join(f"{k}: {self.scalar(None, v) if not isinstance(v, dict) else '...'}"
                                         for k, v in n.items()) + "}"]
        if not isinstance(n, dict):
            return [p + self.scalar(key, n)]
        c = n["cls"]
        sub = []                         # (label, node) children shown below

        def props(d, label="", card_key=False):
            for k, v in d.items():
                name = self.key_name(k, card_key)
                if isinstance(v, (dict, list)) and v and (not isinstance(v, dict) or "cls" in v
                                                          or any(isinstance(x, dict) for x in v.values())):
                    sub.append((f"{label}{name}", v, k))
                elif not card_key and k == 0 and isinstance(v, dict) and set(v) == {0, 1, 2}:
                    head_bits.append(f"event {event_name(v[2])} from {node_target(v[0])} to {node_target(v[1])}")
                else:
                    head_bits.append(f"{label}{name}={self.scalar(k, v) if not isinstance(v, (dict, list)) else v}")

        head_bits = []
        if c.endswith("ValueNode"):
            sel = n["node_property"]
            if sel in VALUE_SELECTORS:
                if sel in (66, 67):
                    return [p + ("= True" if sel == 67 else "= False")]
                head = f"= {VALUE_SELECTORS[sel]}"
                if n["value"] not in (False, 0, None):
                    head += f" ({n['value']!r})"
                if not n["props"]:
                    return [p + head]
                props(n["props"])
                return [p + head + ("  " + " ".join(head_bits) if head_bits else "")]
            if not n["property"] and not n["of"] and not n["props"]:
                return [p + "= " + self.scalar(key, n["value"])]
            head = f"property {self.key_name(n['property'], True)} of {node_target(n['of'])}"
            if n["node_property"] or n["play_area"]:
                head += f" (node property {n['node_property']}, play area {play_area(n['play_area'])})"
            if n["value"] not in (False, 0, None):
                head += f" default {n['value']!r}"
            if n["unknown"]:
                head += f" [{n['unknown']}]"
        elif c.endswith("ActionNode") and "target" in n:
            head = f"ACT on {node_target(n['target'])}"
            if n["property_key"]:
                head += f", property {self.key_name(n['property_key'], True)}"
            if n["event"] or n["phase"]:
                head += f", install event {event_name(n['event'])} phase {PHASES.get(n['phase'], n['phase'])}"
            if n["force"]:
                head += f", force {n['force']}"
            if n["prevent_text"]:
                head += f", prevented by {self.message(n['prevent_text'])}"
            if n["object"] is not None:
                sub.append(("object", n["object"], None))
        elif c.endswith("MacroNode"):
            head = f"MACRO {MACROS.get(n['macro'], n['macro'])}"
        elif c == "SetEnvironmentNode":
            head = f"SET var {n['var']}" + (f" '{n['string']}'" if n["string"] else "") + \
                   (f" {n['ints']}" if any(n["ints"]) else "")
        elif c.endswith("TargetQueryNode"):
            head = f"{'NO ' if n['not'] else ''}CARDS in {pile(n['pile'])}"
            if n["modifier_key"]:
                head += f", modifier {self.key_name(n['modifier_key'], True)}"
            for t in ("target1_text", "target2_text"):
                if n[t] is not None:
                    head += f", {t[:7]} {self.message(n[t])}"
            if n["alt_play_area"] is not None:
                sub.append(("alt play area", n["alt_play_area"], None))
        elif c.endswith("PileQueryNode"):
            cmp = COMPARISONS.get(n["comparison"], n["comparison"])
            head = f"COUNT in {pile(n['pile'])}"
            if cmp != "count":
                head += f" {cmp} {n['value']!r}"
        elif c.endswith("LastActionQueryNode"):
            head = f"LAST ACTION event {event_name(n['event_id'])} caused by {node_target(n['caused_by'])}"
        elif c == "MoveActionNode":
            head = (f"MOVE from {play_area(n['move_from'])} to {play_area(n['move_to'])}"
                    f" position {n['position']} node property {n['node_property']} emit {event_name(n['emit_event'])}")
        elif c == "EmitTextMessageNode":
            head = f"TEXT {self.message(n['message'])} to class {n['target_class']}"
        elif c.endswith("ActionPlayNode"):
            head = f"PLAY in {play_area(n['play_area'])} {self.message(n['text'])}"
            if n["default"] or n["no_effect"]:
                head += f" default {n['default']} no effect {n['no_effect']}"
        elif c == "MessageText":
            return [p + self.message(n)]
        elif c == "IfThenExpression":
            head = "IF"
        elif c in OPS or c.endswith("Expression"):
            head = OPS.get(c, c).upper() if OPS.get(c, c).isalpha() else OPS.get(c, c)
            if "ints" in n:
                head += f" {n['ints']}"
            if "card_list_target" in n:
                head = f"EACH card list {node_target(n['card_list_target'])} play area {play_area(n['play_area'])}"
        else:
            head = c
        if "props" in n:
            props(n["props"])
        if n.get("filter"):
            props(n["filter"], "where ", card_key=True)
        if c == "IfThenExpression":
            sub += [("if", n["left"], None), ("then", n["right"], None), ("else", n["else"], None)]
        elif "left" in n:
            if n["left"] is not None or n["right"] is not None:
                sub += [("", n["left"], None), ("", n["right"], None)]
        line = p + head + ("  " + " ".join(head_bits) if head_bits else "")
        out = [line]
        for label, v, k in sub:
            body = self.render(v, ind + 2, k)
            if label and len(body) == 1:
                out.append("  " * (ind + 1) + label + ": " + body[0].strip())
            else:
                if label:
                    out.append("  " * (ind + 1) + label + ":")
                out += body if label else self.render(v, ind + 1, k)
        return out

    def referenced(self, n, acc=None):
        """Rule IDs a tree points at (filter / property values that are rule IDs)."""
        acc = [] if acc is None else acc
        if isinstance(n, dict):
            for k, v in n.items():
                if isinstance(v, int) and not isinstance(v, bool) and v > 1000000 and v in self.store \
                        and k not in ("cls",) and v not in acc:
                    acc.append(v)
                elif isinstance(v, (dict, list)):
                    self.referenced(v, acc)
        elif isinstance(n, list):
            for x in n:
                self.referenced(x, acc)
        return acc

    def describe_rule(self, rid, seen=None, depth=0):
        seen = set() if seen is None else seen
        if rid in seen:
            return []
        seen.add(rid)
        tree = self.get(rid)
        out = [f"rule {rid}:"] + self.render(tree, 1)
        for ref in self.referenced(tree):
            out += self.describe_rule(ref, seen, depth + 1)
        return out

    def describe_action(self, aid):
        a = self.cd.action(aid)
        if a is None:
            return [f"action {aid}: not in actionStorage.dat"]
        out = [f"action {aid} (base {a['base']} variant {a['variant']}"
               f"{', passive' if a['passive'] else ''}): {a['prompt'] or ''}"]
        seen = set()
        for label, key in (("requirement", 20), ("effect", 12)):
            rid = a["props"].get(key)
            if rid:
                out.append(f" {label} = rule {rid}")
                out += ["  " + l for l in self.describe_rule(rid, seen)]
        return out


def stats(rules):
    cls, targets, keys, macros = (collections.Counter() for _ in range(4))

    def walk(n):
        if isinstance(n, list):
            for x in n:
                walk(x)
        elif isinstance(n, dict):
            if "cls" in n:
                cls[n["cls"]] += 1
                if "target" in n and n["cls"].endswith("ActionNode"):
                    targets[node_target(n["target"])] += 1
                    for k in n["props"]:
                        keys[(node_target(n["target"]), k)] += 1
                if "macro" in n:
                    macros[n["macro"]] += 1
            for v in n.values():
                if isinstance(v, (dict, list)):
                    walk(v)
    for rid in rules.store:
        walk(rules.get(rid))
    print("node classes:", cls.most_common())
    print("action targets:", targets.most_common())
    print("action target + property key:", keys.most_common(60))
    print("macros:", macros.most_common())


def main(argv):
    from carddata import CardData
    if not argv:
        print(__doc__)
        return 1
    cd = CardData()
    rules = Rules(cd)
    cmd = argv[0]
    if cmd == "stats":
        stats(rules)
    elif cmd == "raw":
        for a in argv[1:]:
            print(json.dumps(rules.get(int(a)), indent=1))
    elif cmd == "action":
        for a in argv[1:]:
            print("\n".join(rules.describe_action(int(a))))
    elif cmd == "card":
        q = " ".join(argv[1:])
        ids = cd.find(q)
        if not ids:
            print("no such card:", q)
            return 1
        cid = ids[0]
        props = cd.props(cid)
        print(f"{props.get(1)} ({cid}): {props.get(630, '')}")
        for aid in (props.get(566) or []) + (props.get(567) or []):
            print("\n".join(rules.describe_action(aid)))
            print()
    else:
        for a in argv:
            print("\n".join(rules.describe_rule(int(a))))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
