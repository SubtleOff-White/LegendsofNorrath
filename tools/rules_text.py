#!/usr/bin/env python3
"""Legends of Norrath rules as English sentences (session 22).

Turns the node trees from rules.py into readable text:
  - a requirement (action property 20) becomes a condition, simplified as
    boolean algebra: IF c THEN True ELSE e = "c, or e", nested IF chains turn
    into "all of" / "one of" lists, negations are pushed into the leaves;
  - an effect (action property 12) becomes one imperative line per step,
    with IF / EACH blocks indented;
  - card queries ("CARDS in X where filters") become noun phrases ("a ready
    attacking opposing Unit in play").
Anything without a phrasing falls back to the one-line tree text from
rules.py in [brackets], so nothing is hidden; `rules_text.py stats` counts
those fallbacks over every action.

usage:
  rules_text.py action ACTIONID...    one action as sentences
  rules_text.py card NAME|ID          every action of a card
  rules_text.py RULEID...             one rule (as an effect)
  rules_text.py stats [N]             fallback counts over all actions
                                      (or every Nth action)
"""
import collections, os, re, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rules as R

# ---- names used in sentences ---------------------------------------------
WHO = {1: "this card", 2: "target 1", 3: "target 2", 4: "the last played card",
       5: "this card's owner", 7: "your draw deck", 12: "your hand",
       15: "the last owner", 16: "the opponent's draw deck",
       17: "the target's owner", 20: "the dynamic card", 55: "the origin card",
       58: "target 3", 59: "target 4", 60: "it", 62: "the active player",
       70074: "your avatar", 70075: "you", 70077: "the controlling player"}
POSSESSIVE = {"it": "its", "you": "your"}
# Play areas / piles as places ("in play", "in your hand") or things.
PLACES = {6: "your draw deck", 9: "the revealed cards", 7: "your discard pile", 11: "your hand",
          12: "your hand", 24: "in play", 30: "the opponent's hand",
          35: "the opponent's draw deck", 58: "the opponent's discard pile",
          70195: "in play (all active cards)"}
AREA_WHO = {1: "target 1", 2: "target 2", 17: "this card", 25: "this card's owner",
            29: "the last played card", 48: "the dynamic card",
            55: "the dynamic card 2", 1055: "the origin card",
            1056: "the active player", 1058: "target 3", 1059: "target 4",
            1060: "it", 1061: "the origin card's bearer", 1062: "the active player",
            70074: "your avatar", 70075: "you", 70077: "the controlling player"}
COMBAT = {70002: "not in combat", 70003: "in melee combat", 70004: "attacking (70004)",
          70005: "defending (70005)", 70006: "in ranged combat",
          70007: "attacking (ranged)", 70008: "defending (ranged)",
          70009: "in combat", 70010: "attacking", 70011: "defending"}
CMP_WORDS = {"==": ("is", "is not"), "!=": ("is not", "is"),
             "<": ("is less than", "is at least"), ">": ("is more than", "is at most"),
             "<=": ("is at most", "is more than"), ">=": ("is at least", "is less than")}
CMP_OPS = {"LessThanExpression": "<", "GreaterThanExpression": ">",
           "EqualToExpression": "==", "NotEqualToExpression": "!=",
           "GreaterEqualExpression": ">=", "LessEqualExpression": "<="}
ARITH = {"AddExpression": "+", "SubtractExpression": "-", "MultiplyExpression": "*"}
MACRO_ADJ = {1: "this card", 2: "the bearer", 3: "opposing", 4: "an enemy of",
             5: "the last event card", 70001: "friendly",
             70002: "within range of the quest", 70003: "friendly to",
             70004: "of the same faction as"}
# Card type filter values beyond the deck-builder enum: EQCard's type matcher
# (vtable slot 69, 0x1021cf60) treats 25 as any card and 70068 as Unit or
# Avatar; other values are an is-a test (archetypes: 70020 Player, 70067
# Damage Card, 70069 Marker; 20 has no special case, probably the player).
TYPES = {25: "card", 70068: "Unit or Avatar", 70020: "Player",
         70067: "Damage Card", 70069: "Marker", 20: "player (type 20?)"}
# Node keys that only drive the client display: left out of the sentences.
COSMETIC = {82, 86, 93, 94, 95, 96}
NOT = 0x80000000


def signed(v):
    """Constants are 32-bit: >= 2^31 is negative (filters use that bit as
    NOT instead, see desc_parts)."""
    if isinstance(v, int) and not isinstance(v, bool) and v >= NOT:
        return v - 0x100000000
    return v


def who(c):
    return WHO.get(c) or f"[target {c}]"


def poss(name):
    if name in POSSESSIVE:
        return POSSESSIVE[name]
    return name + "'s"


def plural(noun):
    if noun.endswith("y") and not noun.endswith("ey"):
        return noun[:-1] + "ies"
    return noun + "s"


# ---- condition structures --------------------------------------------------
# A condition is TRUE, FALSE, Leaf(pos, neg), ("all", [..]), ("any", [..]) or
# ("if", c, then, else).  Leaves carry their own negation.
TRUE, FALSE = "TRUE", "FALSE"


class Leaf:
    def __init__(self, pos, neg=None, always=False):
        self.pos, self.neg, self.always = pos, neg or f"not ({pos})", always

    def __repr__(self):
        return self.pos


def neg(c):
    if c is TRUE:
        return FALSE
    if c is FALSE:
        return TRUE
    if isinstance(c, Leaf):
        return Leaf(c.neg, c.pos)
    if c[0] == "all":
        return ("any", [neg(x) for x in c[1]])
    if c[0] == "any":
        return ("all", [neg(x) for x in c[1]])
    if c[0] == "if":
        return ("if", c[1], neg(c[2]), neg(c[3]))
    raise ValueError(c)


def all_of(items):
    out = []
    for x in items:
        if x is FALSE:
            return FALSE
        if x is TRUE:
            continue
        out += x[1] if isinstance(x, tuple) and x[0] == "all" else [x]
    return TRUE if not out else out[0] if len(out) == 1 else ("all", out)


def any_of(items):
    out = []
    for x in items:
        if x is TRUE:
            return TRUE
        if x is FALSE:
            continue
        out += x[1] if isinstance(x, tuple) and x[0] == "any" else [x]
    return FALSE if not out else out[0] if len(out) == 1 else ("any", out)


def if_then(c, t, e):
    """Simplify IF c THEN t ELSE e."""
    if c is TRUE:
        return t
    if c is FALSE:
        return e
    if t is TRUE and e is FALSE:
        return c
    if t is FALSE and e is TRUE:
        return neg(c)
    if t is TRUE:
        return any_of([c, e])
    if e is FALSE:
        return all_of([c, t])
    if t is FALSE:
        return all_of([neg(c), e])
    if e is TRUE:
        return any_of([neg(c), t])
    return ("if", c, t, e)


def cond_lines(c, d=0, top=False):
    """Condition structure -> (depth, text) lines."""
    if c is TRUE:
        return [(d, "always")]
    if c is FALSE:
        return [(d, "never")]
    if isinstance(c, Leaf):
        return [(d, c.pos)]
    if c[0] in ("all", "any"):
        word = " and " if c[0] == "all" else " or "
        if all(isinstance(x, Leaf) for x in c[1]):
            text = word.join(x.pos for x in c[1])
            if len(text) <= 100:
                return [(d, text)]
        out = [] if top and c[0] == "all" else [(d, "all of:" if c[0] == "all" else "one of:")]
        dd = d if top and c[0] == "all" else d + 1
        for x in c[1]:
            out += cond_lines(x, dd)
        return out
    if c[0] == "if":
        out, word = [], "if"
        while isinstance(c, tuple) and c[0] == "if":
            out.append((d, f"{word} {inline(c[1])}:"))
            out += cond_lines(c[2], d + 1)
            word, c = "otherwise, if", c[3]
        return out + [(d, "otherwise:")] + cond_lines(c, d + 1)
    raise ValueError(c)


def inline(c):
    """Condition structure -> one line."""
    if isinstance(c, Leaf):
        return c.pos
    if c in (TRUE, FALSE):
        return "always" if c is TRUE else "never"
    if c[0] in ("all", "any"):
        w = " and " if c[0] == "all" else " or "
        return "(" + w.join(inline(x) for x in c[1]) + ")"
    return f"(if {inline(c[1])} then {inline(c[2])} else {inline(c[3])})"


# ---- the renderer -----------------------------------------------------------
class Text:
    def __init__(self, rules):
        self.rules = rules
        self.cd = rules.cd
        self.fallbacks = collections.Counter()
        self.title = None

    # -- helpers --
    def raw(self, n, why):
        """Fallback: the tree text on one line."""
        self.fallbacks[why] += 1
        lines = self.rules.render(n, 0)
        s = "; ".join(l.strip() for l in lines)
        return f"[{s[:300]}{'…' if len(s) > 300 else ''}]"

    def msg(self, m):
        if isinstance(m, dict) and m.get("cls") == "MessageText":
            t = self.cd.message(m["message"])
            if not t:
                return None
            if self.title:
                t = t.replace("#title#", self.title)
            return t
        return None

    def prop(self, k):
        return self.cd_key(k) or f"property {k}"

    def cd_key(self, k):
        from carddata import KEYS
        return KEYS.get(k)

    def enum(self, key, v):
        """A constant compared with / stored in card property `key`."""
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, list):
            return " or ".join(self.enum(key, x) for x in v)
        if not isinstance(v, int):
            return repr(v)
        if v >= NOT:
            return "not " + self.enum(key, v - NOT)
        if key == 71187 and v in COMBAT:
            return COMBAT[v]
        if v in R.EVENTS and key in (1, 0):
            return f"“{R.EVENTS[v]}”"
        if key == 28 and v in TYPES:
            return TYPES[v]
        if key in R.cd_key_enums_static():
            name = self.cd.enum_name(key, v)
            if name != str(v):
                return name
        if key in (762, 71474) and v in self.cd._own:
            return f"“{self.cd.props(v).get(1, v)}”"
        if key == 2:
            return f"keyword {v} ({R.MARKERS[v]})" if v in R.MARKERS else f"keyword {v}"
        if key == 28:
            return TYPES.get(v, f"type-{v} card")
        return str(v)

    def with_prop(self, k, vv, negd=False):
        """'with attack 3' / 'with property 71178 = 0'."""
        name = self.cd_key(k)
        if name:
            return f"with {name} {'not ' if negd else ''}{vv}"
        return f"with property {k} {'≠' if negd else '='} {vv}"

    # -- values (noun phrases) --
    def val(self, n, key=None):
        if n is None:
            return "nothing"
        if isinstance(n, (bool, int, str)):
            return self.enum(key, n)
        if isinstance(n, list):
            return ", ".join(self.val(x, key) for x in n)
        if not isinstance(n, dict) or "cls" not in n:
            self.fallbacks["value: map"] += 1
            return "{" + ", ".join(f"{k}: {self.val(x, k if k in (762, 2, 28) else None)}"
                                   for k, x in n.items()) + "}"
        c = n["cls"]
        if c.endswith("ValueNode"):
            sel = n["node_property"]
            if sel in (66, 67):
                return "true" if sel == 67 else "false"
            if sel in R.VALUE_SELECTORS:
                return "the " + R.VALUE_SELECTORS[sel]
            if not n["property"] and not n["of"] and not n["props"]:
                return self.enum(key, signed(n["value"]))
            if n["property"] == 574:
                s = who(n["of"])
            elif n["property"] == 158 and n["of"] == 1:
                s = "you"           # the controller of this card
            else:
                s = f"{poss(who(n['of']))} {self.prop(n['property'])}"
            if n["play_area"]:
                s += f" (in {self.place(n['play_area'])})"
            return s
        if c in ARITH:
            return f"{self.val(n['left'], key)} {ARITH[c]} {self.val(n['right'], key)}"
        if c in ("MaxExpression", "MinExpression"):
            word = "larger" if c == "MaxExpression" else "smaller"
            return f"the {word} of {self.val(n['left'], key)} and {self.val(n['right'], key)}"
        if c.endswith("PileQueryNode"):
            if n["comparison"] == 7:
                return f"the number of {self.cards(n, plural_=True)}"
            return "the " + self.cards(n)            # the card(s) that match
        if c == "IfThenExpression":
            return f"({self.val(n['right'], key)} if {inline(self.cond(n['left']))}, " \
                   f"else {self.val(n['else'], key)})"
        if c == "NegateExpression":
            return f"-{self.val(n['left'] if n['left'] is not None else n['right'], key)}"
        if c in ("AndExpression", "OrExpression"):
            return "(" + inline(self.cond(n)) + ")"
        if c in ("EQSumExpression", "SumExpression") and len(n.get("ints") or []) == 2:
            pl, pk = n["ints"]
            return f"the total {self.prop(pk)} of {self.desc(n.get('filter'), True)} {self.place(pl)}"
        if c == "DivideRoundExpression":
            return f"{self.val(n['left'], key)} / {self.val(n['right'], key)} (rounding {n['ints'][0]})"
        if c == "MessageText":
            t = self.msg(n)
            return f"“{t}”" if t else f"message {n['message']}"
        if c.endswith("TargetQueryNode"):
            return self.target_phrase(n)
        if c.endswith("MacroNode"):
            return self.macro(n)
        return self.raw(n, f"value: {c}")

    # -- card descriptions --
    def place(self, code):
        if code in PLACES:
            p = PLACES[code]
            return p if p.startswith("in ") else "in " + p
        if code in AREA_WHO:
            return "in " + AREA_WHO[code]
        return f"in [pile {code}]"

    def desc_parts(self, filt):
        """Query filters -> (adjectives, noun, extras)."""
        adjs, noun, extra = [], "card", []
        for k, v in (filt or {}).items():
            isnode = isinstance(v, dict) and "cls" in v
            negd = isinstance(v, int) and not isinstance(v, bool) and v >= NOT
            sv = v - NOT if negd else v
            if isinstance(v, list):                   # any of several values
                extra.append(self.with_prop(k, self.enum(k, v)))
            elif k == 28 and not isnode:
                name = self.enum(28, sv)
                if negd:
                    adjs.append(f"non-{name}")
                else:
                    noun = name
            elif k == 2 and not isnode:
                extra.append(f"{'without' if negd else 'with'} {self.enum(2, sv)}")
            elif k == 777 and not isnode and not negd:
                adjs.append("ready" if sv else "exerted")
            elif k == 71187 and not isnode and sv in COMBAT:
                s = ("not " if negd else "") + COMBAT[sv]
                (extra if " " in s else adjs).append(s)
            elif k in (671, 675) and isinstance(v, int) and v in self.rules:
                ref = self.rules.get(v)
                if isinstance(ref, dict) and ref.get("cls", "").endswith("MacroNode"):
                    m = self.macro(ref, adj=True)
                    if m.startswith("the ") or m == "this card":
                        extra.append("that is " + m)
                    else:
                        (extra if " " in m else adjs).append(m)
                else:
                    extra.append("where " + self.cond_inline(self.cond(ref)))
            elif k == 158 and isnode:
                owner = self.val(v)
                if owner == "you":
                    adjs.insert(0, "your")
                else:
                    extra.append(f"controlled by {owner}")
            elif k == 624 and isnode:              # quest = a quest's element ID
                extra.append(f"at {self.val(v)}")
            elif k == 574 and isnode:
                extra.append(f"that is {self.val(v)}")
            elif k == 762 and not isnode:
                extra.append(("not " if negd else "") + f"named {self.enum(762, sv)}")
            else:
                vv = self.val(v, k) if isnode else self.enum(k, sv)
                extra.append(self.with_prop(k, vv, negd))
        wh = [x[6:] for x in extra if x.startswith("where ")]
        extra = [x for x in extra if not x.startswith("where ")]
        if wh:
            extra.append("where " + " and ".join(wh))
        return adjs, noun, extra

    def desc(self, filt, plural_=False, place=None):
        """Query filters -> noun phrase (no article, no place)."""
        adjs, noun, extra = self.desc_parts(filt)
        if noun.endswith(" card") and plural_:
            noun = noun[:-5] + " cards"
        elif plural_:
            noun = " or ".join(plural(x) for x in noun.split(" or "))
        wh = [x for x in extra if x.startswith("where ")]
        extra = [x for x in extra if not x.startswith("where ")]
        return " ".join(adjs + [noun] + extra + ([place] if place else []) + wh)

    def article(self, phrase):
        if phrase.startswith("your "):
            return phrase
        vowel = phrase[:1].lower() in "aeiou" and not phrase.lower().startswith(("uni", "use", "one"))
        return ("an " if vowel else "a ") + phrase

    def cards(self, n, plural_=False):
        """PileQuery / TargetQuery -> 'ready Units in play' (with place)."""
        p = n["pile"]
        if p in (17, 1060):
            return self.desc(n.get("filter"), plural_, f"that is {AREA_WHO[p]}")
        return self.desc(n.get("filter"), plural_, self.place(p))

    def target_phrase(self, n):
        """A TargetQuery used as a thing."""
        p = n["pile"]
        if p in AREA_WHO and p not in (1, 2, 1058, 1059) and not n.get("filter"):
            return AREA_WHO[p]
        if p in (1, 2, 1058, 1059):
            return self.choice(n)
        return "the " + self.cards(n)

    def choice(self, n):
        """TargetQuery on a target slot: what may be chosen."""
        filt, where = n.get("filter"), ""
        alt = n.get("alt_play_area")
        if isinstance(alt, dict) and alt.get("cls", "").endswith("QueryNode"):
            if not filt:
                filt = alt.get("filter")
            where = " " + self.place(alt["pile"])
        adjs, noun, extra = self.desc_parts(filt)
        if noun == "card" and not adjs and len(extra) == 1 and extra[0].startswith("that is "):
            d = extra[0][8:] + where              # "the last event card"
        else:
            d = self.article(self.desc(filt, place=where.strip() or None))
        prompt = self.msg(n.get("target1_text"))
        return d + (f" (prompt “{prompt}”)" if prompt else "")

    def macro(self, n, adj=False):
        m = n["macro"]
        name = MACRO_ADJ.get(m, f"[macro {m}]")
        other = n["props"].get(47)
        if other is not None and name.endswith((" to", " as", " of")):
            name += " " + self.val(other)
        if adj:
            return name
        return name if name.startswith("the ") or name == "this card" else f"an {name} card" \
            if name[:1] in "aeiou" else f"a {name} card"

    # -- conditions --
    def cond(self, n):
        if n is None:
            return TRUE
        if not isinstance(n, dict) or "cls" not in n:
            return Leaf(f"{self.val(n)} is set")
        c = n["cls"]
        if c.endswith("ValueNode"):
            if n["node_property"] == 67:
                return TRUE
            if n["node_property"] == 66:
                return FALSE
            if not n["property"] and not n["of"] and not n["props"] and isinstance(n["value"], bool):
                return TRUE if n["value"] else FALSE
            v = self.val(n)
            return Leaf(f"{v} is set", f"{v} is not set")
        if c == "IfThenExpression":
            return if_then(self.cond(n["left"]), self.cond(n["right"]), self.cond(n["else"]))
        if c == "AndExpression":
            return all_of([self.cond(n["left"]), self.cond(n["right"])])
        if c == "OrExpression":
            return any_of([self.cond(n["left"]), self.cond(n["right"])])
        if c == "NegateExpression":
            return neg(self.cond(n["left"] if n["left"] is not None else n["right"]))
        if c in CMP_OPS:
            return self.compare(n["left"], CMP_OPS[c], n["right"])
        if c.endswith("TargetQueryNode"):
            return self.query_cond(n)
        if c.endswith("PileQueryNode"):
            op = R.COMPARISONS.get(n["comparison"])
            if op == "count":
                return Leaf(*self.exists(self.cards(n)))
            return self.compare(n, op, n["value"])
        if c.endswith("LastActionQueryNode"):
            return self.event_cond(n)
        if c.endswith("MacroNode"):
            name = self.macro(n, adj=True)
            return Leaf(f"it is {name}", f"it is not {name}")
        if c == "HasPropertyExpression":
            k, v = (n.get("ints") or [0, 0])[:2]
            pv = f"{self.prop(k)} {self.enum(k, v)}" if self.cd_key(k) else f"property {k} = {self.enum(k, v)}"
            return Leaf(f"this card has {pv}", f"this card does not have {pv}")
        if c == "SetEnvironmentNode":
            return Leaf("(" + self.set_env(n) + ")", always=True)
        if c.endswith("EachExpression"):
            body = self.stmts(n, 0)
            return Leaf("(" + body[0][1].rstrip(":") + ": " + "; ".join(t for _, t in body[1:]) + ")", always=True)
        if c.endswith("ActionNode") or c in ("MoveActionNode", "EmitTextMessageNode"):
            return Leaf("(does: " + "; ".join(t for _, t in self.stmts(n)) + ")", always=True)
        return Leaf(self.raw(n, f"condition: {c}"))

    def compare(self, left, op, right):
        """A comparison; counts against 0 read as 'there is (no) ...'."""
        pos_w, neg_w = CMP_WORDS[op]
        is_count = isinstance(left, dict) and left.get("cls", "").endswith("PileQueryNode")
        rv = right
        if isinstance(rv, dict) and rv.get("cls", "").endswith("ValueNode") and not rv["property"] \
                and not rv["of"] and not rv["props"] and rv["node_property"] not in R.VALUE_SELECTORS:
            rv = signed(rv["value"])
        if is_count and isinstance(rv, int) and not isinstance(rv, bool):
            one, many = self.cards(left), self.cards(left, plural_=True)
            there, none = self.exists(one)
            if (op, rv) in ((">", 0), (">=", 1), ("!=", 0)):
                return Leaf(there, none)
            if (op, rv) in (("==", 0), ("<", 1), ("<=", 0)):
                return Leaf(none, there)
            words = {">": "more than", ">=": "at least", "<": "fewer than",
                     "<=": "at most", "==": "exactly", "!=": "not exactly"}
            nwords = {">": "at most", ">=": "fewer than", "<": "at least",
                      "<=": "more than", "==": "not exactly", "!=": "exactly"}
            return Leaf(f"there are {words[op]} {rv} {many}", f"there are {nwords[op]} {rv} {many}")
        key = left.get("property") if isinstance(left, dict) and left.get("cls", "").endswith("ValueNode") else None
        lv, r = self.val(left), self.val(right, key)
        return Leaf(f"{lv} {pos_w} {r}", f"{lv} {neg_w} {r}")

    def exists(self, d):
        """'there is a ... / there is no ...' ('you have' for your cards)."""
        if d.startswith("your "):
            return f"you have {self.article(d[5:])}", f"you have no {d[5:]}"
        return f"there is {self.article(d)}", f"there is no {d}"

    def query_cond(self, n):
        """A TargetQuery as a test."""
        p, not_ = n["pile"], n["not"]
        if p in (1, 2, 1058, 1059) and (n.get("target1_text") is not None or n.get("alt_play_area") is not None):
            # with a prompt / candidate pile: the player picks this target
            slot = AREA_WHO[p]
            c = Leaf(f"{slot} can be chosen: {self.choice(n)}",
                     f"{slot} cannot be chosen: {self.choice(n)}")
            return neg(c) if not_ else c
        d = self.desc(n.get("filter"))
        if p in AREA_WHO:
            subj = AREA_WHO[p]
            verb = "are" if subj == "you" else "is"
            adjs, noun, extra = self.desc_parts(n.get("filter"))
            if noun == "card":
                # "this card is ready and attacking, without keyword 70732"
                adjs = ["yours" if a == "your" else a for a in adjs]
                preds = [f"{verb} " + " and ".join(adjs)] if adjs else []
                for x in extra:
                    if x.startswith("with "):
                        preds.append(("have " if verb == "are" else "has ") + x[5:])
                    elif x.startswith("without "):
                        preds.append(("lack " if verb == "are" else "lacks ") + x[8:])
                    elif x.startswith("where "):
                        preds.append(x[6:])
                    elif x.startswith("that is "):
                        preds.append(f"{verb} {x[8:]}")
                    else:
                        preds.append(f"{verb} {x}")
                if not preds:
                    c = TRUE                    # "this card is a card"
                    return neg(c) if not_ else c
                pos = f"{subj} " + (", ".join(preds[:-1]) + " and " + preds[-1] if len(preds) > 1 else preds[0])
                swap = {"has ": "lacks ", "lacks ": "has ", "have ": "lack ", "lack ": "have "}
                one = preds[0] if len(preds) == 1 else ""
                sw = next((w for w in swap if one.startswith(w)), None)
                if one.startswith(verb + " "):
                    ng = f"{subj} {verb} not {one[len(verb) + 1:]}"
                elif sw:
                    ng = f"{subj} {swap[sw]}{one[len(sw):]}"
                else:
                    ng = f"not ({pos})"
            else:
                pos = f"{subj} {verb} {self.article(d)}"
                ng = f"{subj} {verb} not {self.article(d)}"
            c = Leaf(pos, ng)
            return neg(c) if not_ else c
        adjs, noun, extra = self.desc_parts(n.get("filter"))
        if noun == "card" and not adjs and len(extra) == 1 and extra[0].startswith("that is "):
            x = extra[0][8:]                    # "this card is in play"
            c = Leaf(f"{x} is {self.place(p)}", f"{x} is not {self.place(p)}")
        else:
            d = self.desc(n.get("filter"), place=self.place(p))
            c = Leaf(*self.exists(d))
        return neg(c) if not_ else c

    def event_cond(self, n):
        e = n["event_id"]
        name = R.EVENTS.get(e, f"event {e}")
        s = f"the current event is “{name}”"
        by = n["caused_by"]
        f = n.get("filter")
        self_card = f and set(f) == {574} and isinstance(f[574], dict) and self.val(f[574]) == "this card"
        if by and not (by == 1 and self_card):
            s += f" caused by {who(by)}"
        if f:
            if self_card:
                s += " for this card"
            else:
                s += f" for {self.article(self.desc(f))}"
        if e == 0:
            s = "[event 0]"
        return Leaf(s, s.replace("the current event is", "the current event is not", 1))

    def cond_inline(self, c):
        if isinstance(c, Leaf):
            return c.pos
        if c in (TRUE, FALSE):
            return "always" if c is TRUE else "never"
        if c[0] in ("all", "any"):
            w = " and " if c[0] == "all" else " or "
            return "(" + w.join(self.cond_inline(x) for x in c[1]) + ")"
        return f"(if {self.cond_inline(c[1])} then {self.cond_inline(c[2])} else {self.cond_inline(c[3])})"

    # -- statements (effects) --
    def set_env(self, n):
        """SetEnvironmentNode: var N is a target slot (1 target 1, 2 target
        2, 1058/1059 target 3/4: the play-area codes); var 0 holds flags
        (keys 58, 60, ...)."""
        if n["var"] == 0 and set(n["props"]) & {52, 53} and not n["string"]:
            parts = [f"let the {R.VALUE_SELECTORS[k]} be {self.val(v)}" for k, v in n["props"].items() if k in (52, 53)]
            rest = [f"key {k} = {self.val(v)}" for k, v in n["props"].items() if k not in (52, 53)]
            return "; ".join(parts) + (f" (flags: {', '.join(rest)})" if rest else "")
        rest = {k: v for k, v in n["props"].items() if k not in (79, 47)}
        what = n["props"].get(79, n["props"].get(47))
        var = n["var"]
        name = AREA_WHO.get(var, f"var {var}") if var in (1, 2, 1058, 1059) else f"var {var}"
        s = f"let {name}" + (f" “{n['string']}”" if n["string"] else "")
        if isinstance(what, dict) and "cls" not in what and set(what) == {0, 2}:
            # a pick: candidates (0) ordered by a card property (2); the SET
            # node's extra ints (seen [0, 1]) probably say lowest / highest
            s += f" be {self.val(what[0])}, picked by {self.prop(what[2])}"
            if any(n["ints"]):
                s += f" (SET ints {n['ints']})"
        elif what is not None:
            s += " be " + self.val(what)
        if rest:
            flags = ", ".join(f"{R.NODE_KEYS.get(k, f'key {k}')} = {self.val(v)}" for k, v in rest.items())
            s = f"set flags on var {var}: {flags}" if what is None else s + f" ({flags})"
        return s

    def stmts(self, n, d=0):
        """Effect node -> (depth, text) lines."""
        if n is None:
            return []
        if isinstance(n, list):
            out = []
            for x in n:
                out += self.stmts(x, d)
            return out
        if not isinstance(n, dict) or "cls" not in n:
            return [(d, self.raw(n, "statement: value"))]
        c = n["cls"]
        if c.endswith("ActionNode") and "target" in n:
            return self.action(n, d)
        if c == "SetEnvironmentNode":
            s = self.set_env(n)
            return [(d, s[:1].upper() + s[1:] + ".")]
        if c == "IfThenExpression":
            then = self.stmts(n["right"], d + 1)
            if not then and n["else"] is not None and not self._is_const(n["else"]):
                return [(d, "If " + inline(neg(self.cond(n["left"]))) + ":")] + self.stmts(n["else"], d + 1)
            out = [(d, "If " + self.cond_inline_or_block(n["left"]) + ":")]
            out += then or [(d + 1, "(nothing)")]
            if n["else"] is not None and not self._is_const(n["else"]):
                out += [(d, "Otherwise:")] + self.stmts(n["else"], d + 1)
            return out
        if c == "AndExpression":
            return self.stmts(n["left"], d) + self.stmts(n["right"], d)
        if c == "OrExpression":
            return ([(d, "Either:")] + self.stmts(n["left"], d + 1) + [(d, "or, if that fails:")]
                    + self.stmts(n["right"], d + 1))
        if c == "RepeatExpression":
            return [(d, f"Repeat {self.val(n['left'])} times:")] + self.stmts(n["right"], d + 1)
        if c.endswith("EachExpression"):
            head = f"For each {self.desc(n.get('filter'))} {self.place(n['play_area'])}"
            if n["card_list_target"]:
                head += f" (list {who(n['card_list_target'])})"
            body = self.stmts(n["left"], d + 1) + self.stmts(n["right"], d + 1)
            return [(d, head + " (as target 1):")] + body
        if c == "MoveActionNode":
            s = f"Move {AREA_WHO.get(n['move_from'], self.place(n['move_from']))} to " \
                f"{self.place(n['move_to'])[3:] if self.place(n['move_to']).startswith('in ') else self.place(n['move_to'])}"
            if n["position"] not in (0, 1):
                s += f" (position {n['position']})"
            if n["emit_event"]:
                s += f", event “{R.EVENTS.get(n['emit_event'], n['emit_event'])}”"
            return [(d, s + ".")]
        if c == "EmitTextMessageNode":
            t = self.msg(n["message"])
            if t:
                return [(d, f"Log: “{t}”")]
            m = n["message"]
            return [(d, f"Log message {m['message'] if isinstance(m, dict) else m} (no English text).")]
        if c.endswith("ActionPlayNode"):
            t = self.msg(n["text"])
            return [(d, f"Play a card {self.place(n['play_area'])}" + (f" (“{t}”)" if t else "") + ".")]
        if c.endswith("ValueNode"):
            if n["node_property"] == 67 or n["value"] is True:
                return []
            if n["node_property"] == 66 or n["value"] is False:
                return [(d, "Stop (fails).")]
            if not n["property"] and not n["of"] and not n["props"]:
                return []                       # a bare constant: no effect
        if c in CMP_OPS or c.endswith("QueryNode") or c.endswith("MacroNode"):
            return [(d, "Check: " + self.cond_inline(self.cond(n)) + ".")]
        return [(d, self.raw(n, f"statement: {c}"))]

    def _is_const(self, n):
        return isinstance(n, dict) and n.get("cls", "").endswith("ValueNode") and \
            (n["node_property"] in (66, 67) or isinstance(n["value"], bool) and not n["property"])

    def cond_inline_or_block(self, n):
        return self.cond_inline(self.cond(n))

    def action(self, n, d):
        t, props = n["target"], n["props"]
        if t == 10:                                   # sequence
            return self.stmts(props.get(28), d)
        if t == 27:                                   # event
            ev = props.get(0)
            if isinstance(ev, dict) and set(ev) >= {0, 1, 2}:
                return [(d, f"Event “{R.EVENTS.get(ev[2], ev[2])}” ({who(ev[0])} → {who(ev[1])}).")]
            return [(d, self.raw(n, "event"))]
        if t == 14:                                   # valid targets
            slot = props.get(25)
            vt = props.get(30)
            prompt = self.msg(props.get(23))
            what = self.choice(vt) if isinstance(vt, dict) and vt.get("cls", "").endswith("TargetQueryNode") \
                else self.val(vt)
            if prompt and f"(prompt “{prompt}”)" not in what:
                what += f" (prompt “{prompt}”)"
            name = AREA_WHO.get(slot, f"target {self.val(slot)}") if slot in (1, 2, 1058, 1059) \
                else f"target {self.val(slot)}"
            return [(d, f"Choose {name}: {what}.")]
        if t == 13:                                   # custom dialog
            buttons = [b for b in (self.msg(props.get(35)), self.msg(props.get(36))) if b]
            out = [(d, f"Ask: “{self.msg(props.get(23)) or ''}”"
                       + (" [" + "] / [".join(buttons) + "]" if buttons else ""))]
            kids = props.get(28)
            if isinstance(kids, list):
                for i, k in enumerate(kids):
                    label = buttons[i] if i < len(buttons) else f"choice {i + 1}"
                    out += [(d + 1, f"on [{label}]:")] + (self.stmts(k, d + 2) or [(d + 2, "(nothing)")])
            return out
        if t == 1000 and set(props) == {99}:          # CreateObject (vtable slot 53)
            return [(d, self.create(props[99]))]
        if t == 999:                                  # MappedAttributeMod (slot 52)
            return [(d, self.attribute_mod(n, k, v)) for k, v in props.items()]
        if t == 65:                                   # while
            return ([(d, f"While {inline(self.cond(props.get(89)))}:")]
                    + (self.stmts(props.get(88), d + 1) or [(d + 1, "(nothing)")]))
        if t == 11 and 4 in props:                    # discard from a pile
            cnt = props.get(22)
            s = f"Discard {self.val(cnt) if cnt is not None else 'a'} card{'s' if cnt not in (1, None) and not (isinstance(cnt, dict) and cnt.get('value') == 1) else ''}"
            if props.get(24):
                s += " at random"
            area = props[4]
            s += f" from {self.place(area)[3:] if isinstance(area, int) else self.val(area)}"
            rest = [k for k in props if k not in (4, 22, 24)]
            for k in rest:
                s += f"; {R.NODE_KEYS.get(k, f'key {k}')} {self.val(props[k])}"
            return [(d, s + ".")]
        if t == 95:                                   # remove installed action
            return [(d, f"Remove installed action {self.val(props.get(88))} from {self.val(props.get(47))}.")]
        if t == 9:                                    # reveal: fills pile 9
            area = props.get(26)
            bits = []
            if props.get(22):
                bits.append(f"{self.val(props.get(22))} cards")
            for k, w in ((24, "at random"), (27, "show all")):
                if props.get(k):
                    bits.append(w)
            for k in (41, 43):
                if props.get(k) not in (None, False, 0):
                    bits.append(f"key {k} = {self.val(props.get(k))}")
            where = self.place(area)[3:] if isinstance(area, int) else self.val(area)
            return [(d, f"Reveal {where}" + (f" ({', '.join(bits)})" if bits else "") + ".")]
        if t in (6, 18):                              # command object: choose, then do
            cnt, prompt = props.get(22), self.msg(props.get(23))
            vt = props.get(30)
            what = self.choice(vt) if isinstance(vt, dict) and vt.get("cls", "").endswith("TargetQueryNode") \
                else self.val(vt)
            s = f"Choose {self.val(cnt) if cnt is not None else 'some'}: {what}"
            if prompt and "(prompt" not in s:
                s += f" (prompt “{prompt}”)"
            if props.get(31):
                s += ", count checked"
            out = [(d, s + "; for each chosen card (as target 1):")]
            out += self.stmts(props.get(32), d + 1)
            known = {22, 23, 29, 30, 31, 32}
            for k, v in props.items():
                if k not in known:
                    out.append((d + 1, self.verb(n, "the chosen card", k, v)))
            return out
        subj = who(t)
        out = []
        for k, v in props.items():
            if k in COSMETIC:
                continue
            out.append((d, self.verb(n, subj, k, v)))
        tail = []
        if n["event"] or n["phase"]:
            tail.append(f"installed for event “{R.EVENTS.get(n['event'], n['event'])}”"
                        + (f", {R.PHASES.get(n['phase'], n['phase'])}" if n["phase"] else ""))
        pt = self.msg(n["prevent_text"])
        if pt:
            tail.append(f"can be prevented: “{pt}”")
        if n["force"]:
            tail.append("forced")
        if out and tail:
            dd, s = out[-1]
            out[-1] = (dd, s[:-1] + " (" + "; ".join(tail) + ").")
        if n["object"] is not None:
            out += [(d, "With object:")] + self.stmts(n["object"], d + 1)
        return out

    def create(self, m):
        """CreateObject (target 1000, key 99): {0: where (a node target
        code), 1: filters of the archetype to create (762), 2: owner (a
        query; the DLL logs "found non-default owner"), 3: a flag}."""
        if not isinstance(m, dict) or "cls" in m:
            return f"Create a card ({self.val(m)})."
        what = m.get(1)
        if isinstance(what, dict) and "cls" not in what and set(what) == {762}:
            arch = self.val(what[762], 762)
            name = f"card {arch}" if arch.startswith("“") else f"card of archetype {arch}"
        elif isinstance(what, dict) and "cls" not in what:
            name = self.desc(what)
        else:
            name = f"card ({self.val(what)})"
        s = f"Create a new {name}"
        if 0 in m:
            s += f" for {who(m[0])}" if m[0] in (70074, 70075, 5, 62, 70077) else f" at {who(m[0])}"
        if 2 in m:
            s += f", owned by {self.val(m[2])}"
        if m.get(3) not in (None, False, 0):
            s += f" (flag 3 = {self.val(m[3])})"
        return s + "."

    def attribute_mod(self, n, k, v):
        """MappedAttributeMod (target 999): the value map {0: kind, 1: value,
        2: target} is added (17) to a list property (220) of the game."""
        pk = n["property_key"]
        if k == 17 and isinstance(v, dict) and "cls" not in v and set(v) >= {0, 1, 2}:
            kind = v[0]
            what = {5: "add keyword?", 6: "remove keyword?"}.get(kind, "?")
            val = self.enum(2, v[1]) if kind in (5, 6) and isinstance(v[1], int) else self.val(v[1])
            if isinstance(v[1], dict) and v[1].get("cls", "").endswith("ValueNode") and not v[1]["property"] \
                    and isinstance(v[1]["value"], int) and kind in (1, 5, 6):
                val = self.enum(2, v[1]["value"])
            return (f"Add a lasting attribute modifier (kind {kind}: {what}) to {self.val(v[2])}: {val}"
                    f" (property {pk} list).")
        return f"Attribute modifier: {R.NODE_KEYS.get(k, k)} {self.val(v)} (property {pk})."

    def same_prop(self, x, n):
        """x reads the property node n sets, on the same target."""
        return isinstance(x, dict) and x.get("cls", "").endswith("ValueNode") \
            and x["property"] == n["property_key"] and x["of"] == n["target"] and not x["node_property"]

    def self_change(self, n, v):
        """SET P = P ± x / max(P - x, 0) / min(P + x, cap) on one target ->
        'Add / Remove x ...'."""
        subj, pname = who(n["target"]), self.prop(n["property_key"])
        if not isinstance(v, dict):
            return None
        floor = ""
        c = v.get("cls", "")
        if c in ("MaxExpression", "MinExpression"):
            a, b = v.get("left"), v.get("right")
            if isinstance(b, dict) and b.get("cls") in ("AddExpression", "SubtractExpression"):
                a, b = b, a                     # max(0, P - x)
            if isinstance(a, dict):
                lim = self.val(b)
                floor = f" (not below {lim})" if c == "MaxExpression" else f" (at most {lim})"
                v = a
                c = v.get("cls", "")
        if c in ("AddExpression", "SubtractExpression") and self.same_prop(v.get("left"), n):
            amt = self.val(v["right"])
            if c == "AddExpression":
                return f"Add {amt} to {poss(subj)} {pname}{floor}."
            return f"Subtract {amt} from {poss(subj)} {pname}{floor}."
        return None

    def any_text(self, x):
        """A string, MessageText or message ID -> text (None if none)."""
        if isinstance(x, str):
            return x or None
        if isinstance(x, dict):
            return self.msg(x)
        if isinstance(x, int) and not isinstance(x, bool) and x:
            return self.cd.message(x)
        return None

    def verb(self, n, subj, k, v):
        pk = n["property_key"]
        pname = self.prop(pk) if pk else "?"
        V = lambda: self.val(v, pk or None)       # noqa: E731
        S = subj[0].upper() + subj[1:]
        if k == 17:
            return f"Add {V()} to {poss(subj)} {pname}."
        if k == 20:
            s = self.self_change(n, v)
            return s or f"Set {poss(subj)} {pname} to {V()}."
        if k in (90, 102):
            return f"Remove {poss(subj)} {self.prop(v) if isinstance(v, int) else pname}."
        if k == 87:
            return f"Add {V()} to {poss(subj)} {pname}."
        if k == 78:
            return f"Exert {subj}." if v is True or v == 1 else f"Exert {subj} ({self.val(v)})."
        if k == 77:
            return f"Ready {subj}." if v is True or v == 1 else f"Ready {subj} ({self.val(v)})."
        if k in (5, 6):
            kw = v[0] if isinstance(v, list) and v else v
            word = "Give" if k == 5 else "Remove"
            what = self.enum(2, kw) if isinstance(kw, int) else self.val(kw, 2)
            return f"Give {subj} {what}." if k == 5 else f"Remove {what} from {subj}."
        if k == 4:
            return f"Discard {subj}."
        if k == 21 and "draw deck" in subj:          # only ever on draw decks
            return f"Shuffle {subj} (key 21, probably)."
        if k == 70001:
            return f"Destroy {subj}."
        if k == 70002:
            amt = v.get(1) if isinstance(v, dict) and "cls" not in v else v
            return f"Deal {self.val(amt)} damage to {subj}."
        if k == 70006:
            amt = v.get(1) if isinstance(v, dict) and "cls" not in v else v
            return f"Heal {self.val(amt)} damage on {subj}."
        if k in (70003, 70007):
            kind = "melee" if k == 70003 else "ranged"
            if isinstance(v, dict) and "cls" not in v:
                parts = ", ".join(f"{a}: {self.val(b)}" for a, b in v.items())
                return f"Start a {kind} battle with {subj} ({parts})."
            return f"Start a {kind} battle with {subj}."
        if k == 49:
            if subj == "your draw deck":
                return f"Draw {V()} cards."
            if subj == "the opponent's draw deck":
                return f"The opponent draws {V()} cards."
            return f"{S} draws {V()} cards."
        if k == 74:
            return f"Put {V()} tokens on {subj}."
        if k == 75:
            return f"Remove {V()} tokens from {subj}."
        if k == 76:
            return f"Remove {subj} from play."
        if k == 84:
            return f"{S} loses the game."
        if k == 85:
            return f"{S} wins the game."
        if k == 70014:
            return f"Increase {poss(subj)} quests completed by {V()}."
        if k in (70004, 70005):
            return f"Change {poss(subj)} cost by {V()}" + (" (for target)" if k == 70005 else "") + "."
        if k == 70008:
            return f"{S} withdraws from combat."
        if k == 70016:
            if isinstance(v, dict) and "cls" not in v and set(v) == {1}:
                into = self.val(v[1], 762)
                return f"Shift {subj} into " + (f"card {into}" if into.startswith("“") else into) + "."
            return f"Shift {subj} ({V()})."
        if k == 98:
            if isinstance(v, dict) and "cls" not in v:
                # info box map: 3 = the text, 4 = the button (string, message
                # or message ID); 0-2/7-9 = layout ("Center", ...)
                text, button = self.any_text(v.get(3)), self.any_text(v.get(4))
                if text:
                    text = re.sub(r"<br>|\n", " ", text)
                    text = re.sub(r"\s+", " ", text).strip()
                    return f"Show info box: “{text[:160]}{'…' if len(text) > 160 else ''}”" + \
                        (f" [{button}]" if button else "") + "."
            t = self.msg(v)
            return f"Show info box: “{t}”." if t else f"Show info box {self.val(v)}."
        if k == 73:
            return f"Put {subj} into play (introduce card)."
        if k == 83:
            texts = [self.any_text(x) for x in (v.values() if isinstance(v, dict) and "cls" not in v else [v])]
            texts = [t for t in dict.fromkeys(texts) if t]
            return "Set the phase dialog" + (": " + " / ".join(f"“{t}”" for t in texts) if texts else "") + "."
        if k == 70010:
            return f"Reveal {subj}." if v not in (False, 0) else f"Reveal {subj} (value {self.val(v)})."
        if k == 2:
            return f"Install action {self.val(v)} on {subj}."
        if k == 3:
            return f"Uninstall action {self.val(v)} from {subj}."
        if k == 0:
            if isinstance(v, dict) and set(v) >= {0, 1, 2}:
                return f"Event “{R.EVENTS.get(v[2], v[2])}” ({who(v[0])} → {who(v[1])}) on {subj}."
        name = R.NODE_KEYS.get(k, f"key {k}")
        if isinstance(v, dict) and "cls" not in v:
            vs = ", ".join(f"{a}: {self.val(b)}" for a, b in v.items())
        else:
            vs = self.val(v, pk or None)
        self.fallbacks[f"verb {k} {name}"] += 1
        return f"{S}: {name} {vs}" + (f" ({pname})" if pk else "") + "."

    # -- whole actions --
    def action_lines(self, aid, title=None):
        """An action as (depth, text) lines."""
        self.title = title
        a = self.cd.action(aid)
        if a is None:
            return [(0, f"action {aid}: not in actionStorage.dat")]
        prompt = (a["prompt"] or "").replace("#title#", title) if title else (a["prompt"] or "")
        out = [(0, f"{prompt or '(passive)'}  [action {aid}]")]
        req = a["props"].get(20)
        eff = a["props"].get(12)
        t = a["props"].get(15)
        if t:
            ph = a["props"].get(18)
            ph = f", {R.PHASES.get(ph, f'phase {ph}')} only" if ph and ph != 27 else ""
            out.append((1, f"{'Triggered by' if a['passive'] and t != 1 else 'Timing'}: {R.timing_name(t)}{ph}"))
        if req:
            c = self.cond(self.rules.get(req))
            label = "When:" if a["passive"] else "Usable when:"
            if c is not TRUE:
                lines = cond_lines(c, 2, top=True)
                if len(lines) == 1:
                    out.append((1, f"{label} {lines[0][1]}"))
                else:
                    out += [(1, label)] + lines
        if eff:
            body = self.stmts(self.rules.get(eff), 2)
            out += [(1, "Effect:")] + (body or [(2, "(nothing)")])
        return out


def fmt(lines):
    out = []
    for d, t in lines:
        if d >= 2:
            out.append("  " * (d - 1) + "• " + t)
        else:
            out.append("  " * d + t)
    return "\n".join(out)


def _key_enums():
    from carddata import KEY_ENUM
    return KEY_ENUM


R.cd_key_enums_static = _key_enums


def main(argv):
    from carddata import CardData
    if not argv:
        print(__doc__)
        return 1
    cd = CardData()
    T = Text(R.Rules(cd))
    cmd = argv[0]
    if cmd == "action":
        for a in argv[1:]:
            print(fmt(T.action_lines(int(a))))
    elif cmd == "card":
        q = " ".join(argv[1:])
        ids = cd.find(q)
        if not ids:
            print("no such card:", q)
            return 1
        props = cd.props(ids[0])
        print(f"{props.get(1)} ({ids[0]}): {props.get(630, '')}")
        for aid in (props.get(566) or []) + (props.get(567) or []):
            print(fmt(T.action_lines(aid, props.get(1))))
            print()
    elif cmd == "stats":
        step = int(argv[1]) if len(argv) > 1 else 1
        aids = sorted(cd.action_store)[::step]
        bad = 0
        for aid in aids:
            before = sum(T.fallbacks.values())
            T.action_lines(aid)
            bad += sum(T.fallbacks.values()) > before
        print(f"{len(aids)} actions, {bad} with a fallback")
        for k, v in T.fallbacks.most_common(40):
            print(f"{v:7d}  {k}")
    else:
        for a in argv:
            print(fmt(T.stmts(T.rules.get(int(a)))))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
