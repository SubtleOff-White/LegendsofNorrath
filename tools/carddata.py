#!/usr/bin/env python3
"""Legends of Norrath card data: every card with its stats, rules text and
actions, read from the client's data/archetypes/ stores.

Stores (each a storage file + an index):
  storage.dat / index.dat              EQArchetype (70037) records: the cards
  actionStorage.dat / actionIndex.dat  Action (18) records
  ruleStorage.dat / ruleIndex.dat      RuleSetData (5) records (decoded by rules.py)
  msgStorageen.dat / msgIndexen.dat    English message strings
Index: compact ints (wire format): a flag, a timestamp, then per record
(ID, stored length, raw length, offset); raw length 0 = stored uncompressed
(the message strings), otherwise one zlib stream.

Cards inherit: property 569 is the parent archetype (Object 100004287 ->
Avatar 100004290, Item ..91, Ability ..92, Quest ..93, Unit ..94, Tactic
..95; Item Grant 100005215 for loot cards); a card's missing properties come
from its parents.  Enum values (card type, traits, ...) are named from
lon_enums.json (tools/re/enumscan.py, from the DLL).

usage:
  carddata.py list [TEXT]       one line per card (name/subtitle contains TEXT)
  carddata.py show [-v] NAME|ID...  a card with its actions (-v: also unnamed
                                zero-valued keys and which keys are inherited)
  carddata.py json [OUT]        all cards, actions and sets as JSON (default
                                cards.json), for tools that browse the data
  carddata.py action ID...      one action record
"""
import json, os, sys, zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lonproto import Reader, read_value_data, read_property_set

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "..", "LegendsOfNorrath Client", "data", "archetypes")
ENUMS = os.path.join(HERE, "lon_enums.json")

# Card property keys.  "?" = meaning guessed from the values.
KEYS = {
    1: "name", 5: "subtitle", 28: "type", 62: "gender", 73: "set",
    74: "number", 76: "rarity", 300: "base printing", 566: "built-in actions",
    567: "actions", 569: "parent", 576: "cost", 630: "rules text",
    643: "flavor text", 673: "deck limit", 797: "product kind",
    1220: "loot game", 1221: "loot item", 71163: "traits", 71164: "slots",
    # 71166 / 71168: the #damage_bonus# / #defense# text placeholders read
    # these (0x10019173); session 16 had them swapped.
    71165: "attack", 71166: "damage", 71167: "health", 71168: "defense",
    71176: "level", 71177: "class", 71224: "playmat",
    2: "keywords", 70961: "format version", 71169: "artist",
    # Session 43 (from the DLL's property reads, tools/re/propuse.py; "data only" =
    # the client never reads it, named from the cards that carry it):
    # 62 gender: 1 male / 2 female / 3 monster: death/damage sounds
    #    (snd_npc_male_death ..., 0x102b294e) and his/her/their texts.
    # 70961 format version: 1 Oathbound-era card data (incl. Legacies reprints
    #    of Oathbound cards), 2 later sets; data only.
    # 71347 AI strategies: the computer player's strategy list for this avatar
    #    (EQAIController::getInput, switch at 0x102135c3; AI_STRATEGY below).
    # 71265 holiday frame: :/images/card/template_<holiday>[_foil].png (0x10229c35).
    # 71293 raid: raid icon on raid cards (rarity 70046, 0x1022a5b0).
    # 71259 raid party size: hosted raid's players besides the boss (create
    #    match dialog sets value + 1 seats and locks it).
    # 71246 chain avatar: the boss's next form ("Avatar has chain key %d").
    # 71195 reshuffle: discard reshuffled when the draw deck runs out:
    #    0 never, 1 once (reset to 0 after), 2 always (raid bosses).
    # 71174 / 71262: player counts the client writes on a raid boss at setup.
    # 71201 cost rule: rule ID run for a dynamic cost ("Costs For Playing").
    # 71234 second class: a hybrid avatar's other class.
    # 71351 / 71354 / 70967: Ultra Rare effect image prefix / frame count /
    #    has-effect flag (data only).  71348: loot video (:/videos/card/%1).
    # 71268: the win-condition text (conditionsBox).  1131: not a deck card
    #    (Archetype vtable[61] answers false: AI-only, raid, deck products).
    # 795: the type's default play action.  Products: 299 product image ID,
    #    1147 description, 1272 choose-an-item redemption, 1288 / 1492 the
    #    choice's set / its archetype list (WAItemGrantChoiceDialog), 1155
    #    physical goods (asks for a postal address), 1271 loot card (data only),
    #    1289 tournament pack.
    71347: "AI strategies", 71265: "holiday frame", 71293: "raid", 71259: "raid party size",
    71246: "chain avatar", 71195: "reshuffle", 71174: "player count", 71262: "player count + 1",
    71201: "cost rule", 71234: "second class", 71351: "UR effect", 71354: "UR effect frames",
    70967: "has UR effect", 71348: "loot video", 71268: "win conditions", 1131: "not a deck card",
    795: "default play action", 299: "product image", 1147: "description", 1272: "choose an item",
    1288: "choice set", 1492: "choices", 1155: "physical goods", 1271: "loot card", 1289: "tournament pack",
    # Runtime properties (set and read by rules; names from how card texts
    # use them, session 20; "?" = less certain).
    # Session 21 checked these in a game (host LON_TRACE_PROP getter trace
    # and the LON_CMDLOG SetProperty lines): 158 = the controlling player's
    # element ID (X000001), 574 = the card's own element ID, 624 = element
    # ID of the quest the card is at, 71184 = 1 on every unit in the
    # current raid (set before event 70384, cleared before 70385), 777 = 1
    # ready / 0 exerted (the engine's ready/exert commands set it; filters
    # "777=1" = ready cards), 71197 = 1 on a quest after a raid from it,
    # cleared at end of turn.  From the rules only: 71294 solo combat
    # ("begin solo combat" sets it, Reinforce skips it), 702 = card count of
    # a pile ("702 of draw deck > 0"), 71686 = 1 on a player whose card
    # shifted, 762 = archetype ID (filters hold archetype IDs), 71264 = a
    # per-card counter (0..5).  Session 23 (a game with shift cards):
    # 71474 = shift target: the archetype a card shifts into (set just before event 70474),
    # 71364 = a card's faction value (set on play; the player's faction 71179
    # moves by it, down for shadow cards, up for light), 71196 = the pending
    # damage amount (changes once per "about to take damage" event),
    # 71191 = raids allowed from a quest per turn (a raid needs "raided from
    # this turn" < it; Terin's second raid adds 1 as an attribute modifier,
    # "Add Attribute Modifier: 71191" in the command log, checked live).
    # 66 (once named "raid again?") is used by no rule.
    158: "controller", 574: "element ID", 624: "quest", 629: "tokens",
    71170: "power", 71172: "quests completed",
    71179: "faction", 71182: "damage taken", 71184: "in raid",
    71186: "rune", 71187: "combat state", 71196: "damage amount",
    71245: "linked to", 71307: "next play cost modifier?",
    777: "ready", 71197: "raided from this turn", 71294: "solo combat",
    702: "card count", 71686: "a card shifted", 71685: "created card?", 762: "archetype",
    71474: "shift target", 71191: "raids allowed", 71364: "faction value", 71264: "counter", 71866: "per-turn (player)?",
}
# Which enum table names a key's values.
KEY_ENUM = {71169: ["artist"], 28: ["card_type"], 76: ["rarity"], 71163: ["trait", "alignment"],
            71164: ["slot"], 71177: ["class"], 2: ["keyword"], 62: ["gender"],
            71347: ["ai_strategy"], 71265: ["holiday"], 71293: ["raid"], 71234: ["class"]}
# Value names not in the deck builder's filter panel (so not in lon_enums.json),
# session 43.  Rarities: the client's corner codes (map at 0x101d2a58) are
# 70040 "A", 70041 "S" (no card), 70046 "M", 70047 "PA"; 70040 = cards only the
# computer opponent uses (scenario/raid bosses, collector #0, never owned),
# 70047 = packs and event products.
EXTRA_ENUMS = {
    "rarity": {70040: "AI only", 70041: "S (unused)", 70047: "Pack"},
    "gender": {1: "Male", 2: "Female", 3: "Monster"},
    # EQAIController strategies; 70007 adds both Prep-Raid and Raid, 70012 and
    # 70016+ add nothing, 70013 makes the next strategy use another scorer.
    "ai_strategy": {70001: "Quest", 70002: "Assault", 70003: "Beatdown", 70004: "Wall",
                    70005: "Roadblock", 70006: "Shop", 70007: "Prep-Raid + Raid",
                    70008: "Always Raid", 70009: "Heal", 70010: "x_Stomp", 70011: "x_Depravity",
                    70012: "(none)", 70013: "(next: alternate scoring)", 70014: "Nuke",
                    70015: "x_FireyAvenger", 70029: "x_Hunter", 70032: "x_StrikeOfStorms"},
    "holiday": {70001: "holiday", 70002: "halloween", 70003: "erollisi",
                70004: "bristlebaneday", 70005: "brewday"},
    "raid": {70001: "Trakanon", 70002: "Chardok", 70003: "Cheldrak", 70004: "Ralkor",
             70005: "Protector", 70006: "Balrog", 70007: "(no icon)", 70008: "Anashti",
             70009: "Khati Sha"},
}
LOOT_GAME = {2: "EQII", 3: "EQ"}
ROOT = 100004287          # "Object", the root archetype


class Store:
    """One storage file + its index: records by ID."""

    def __init__(self, index, storage):
        d = open(os.path.join(DATA, index), "rb").read()
        r = Reader(d)
        r.int(), r.int()                       # flag, timestamp
        self.index = {}
        while r.pos < len(d):
            rid, stored, raw, off = r.int(), r.int(), r.int(), r.int()
            self.index[rid] = (stored, raw, off)
        self.data = open(os.path.join(DATA, storage), "rb").read()

    def __contains__(self, rid):
        return rid in self.index

    def __iter__(self):
        return iter(self.index)

    def raw(self, rid):
        stored, raw, off = self.index[rid]
        b = self.data[off:off + stored]
        return zlib.decompress(b) if raw else b


class CardData:
    def __init__(self):
        self.cards_store = Store("index.dat", "storage.dat")
        self.action_store = Store("actionIndex.dat", "actionStorage.dat")
        self.msg_store = Store("msgIndexen.dat", "msgStorageen.dat")
        self.rule_ids = Store("ruleIndex.dat", "ruleStorage.dat")
        enums = json.load(open(ENUMS))
        self.enums = {t: {int(k): v for k, v in d.items()} for t, d in enums.items()}
        for t, d in EXTRA_ENUMS.items():
            self.enums.setdefault(t, {}).update(d)
        self._own = {}
        self._actions = {}
        self._msgs = {}
        for aid in self.cards_store:
            self._own[aid] = self._read_card(aid)
        self.sets = self._set_names()

    # ---- records ---------------------------------------------------------
    def _read_card(self, aid):
        """EQArchetype (70037): 2 headers, archetype ID, a few ints, then a
        PropertySet (23, v1)."""
        rec = self.cards_store.raw(aid)
        r = Reader(rec)
        r.header(), r.header()
        assert r.int() == aid
        r.pos = rec.find(b"\x27\x01\x01", r.pos)     # PropertySet header
        return read_property_set(r)

    def message(self, mid):
        """English message string (None if there's no such message)."""
        if mid not in self._msgs:
            self._msgs[mid] = Reader(self.msg_store.raw(mid)).str() if mid in self.msg_store else None
        return self._msgs[mid]

    def action(self, aid):
        """Action (18, v9): ID, an int (0), MessageText (337, v2: message ID)
        = the prompt, ValueData (type 10, a nullable object) holding a second
        MessageText = the game-log line, three ints (0), then a property map
        (count, key + ValueData).  Known action properties: 25 = built-in
        base action (10859 exert for attack, 10860 defense, 10861 damage,
        10865 raid, ...), 12 and 20 = rule IDs (RuleSetData), 4 = 1 for
        actions a player uses, 2 for passive ones (5 = True)."""
        if aid in self._actions:
            return self._actions[aid]
        if aid not in self.action_store:
            return None
        r = Reader(self.action_store.raw(aid))
        r.header()
        assert r.int() == aid
        r.int()
        r.header()
        prompt = r.int()
        r.header(), r.int(), r.int()              # ValueData type 10
        log = None
        if r.int() == 0:                          # nullable: 0 = object follows
            r.header()
            log = r.int()
        extra = [r.int(), r.int(), r.int()]
        props = {}
        for _ in range(r.int()):
            k = r.int()
            props[k] = read_value_data(r)
        # A card's action ID = base action * 4096 + variant (base = property
        # 25, a small built-in ID like 10859); the small base records
        # themselves (1311, 10001, ...) have no base.
        base = props.get(25)
        a = {"id": aid, "base": base,
             "variant": aid & 0xfff if base and aid >> 12 == base else None,
             "prompt": self.message(prompt) if prompt else None,
             "log": self.message(log) if log else None,
             "prompt_id": prompt, "log_id": log, "extra": extra,
             "passive": bool(props.get(5)),
             "rules": [x for x in (props.get(12), props.get(20)) if x],
             "props": props}
        self._actions[aid] = a
        return a

    # ---- cards -----------------------------------------------------------
    def ids(self):
        return sorted(self._own)

    def own(self, aid):
        """The card's own properties (no inheritance)."""
        return self._own[aid]

    def parents(self, aid):
        out, p = [], self._own[aid].get(569)
        while p and p in self._own and p not in out:
            out.append(p)
            p = self._own[p].get(569)
        return out

    def props(self, aid):
        """Properties with inheritance: parents first, the card's own win.
        Action lists (567) are taken from the nearest archetype that has
        them; the parent types' defaults are generic versions the card's own
        list replaces."""
        merged = {}
        for p in reversed([aid] + self.parents(aid)):
            merged.update(self._own[p])
        return merged

    def enum_name(self, key, v):
        for t in KEY_ENUM.get(key, []):
            if v in self.enums[t]:
                return self.enums[t][v]
        return str(v)

    def _set_names(self):
        """Set number (property 73) -> name, from each set's booster pack."""
        out = {0: "Promo / event"}
        for aid, p in self._own.items():
            n = p.get(1, "")
            if isinstance(n, str) and n.endswith(" Booster Pack") and 73 in p:
                out.setdefault(p[73], n[:-len(" Booster Pack")])
        return out

    def card(self, aid):
        """A readable dict for one card (inherited properties resolved)."""
        p = self.props(aid)
        own = self._own[aid]
        c = {"id": aid}
        for k, v in sorted(p.items()):
            if k == 569:
                continue
            name = KEYS.get(k, str(k))
            if k in KEY_ENUM:
                v = [self.enum_name(k, x) for x in v] if isinstance(v, list) else self.enum_name(k, v)
            elif k == 73:
                v = f"{v} {self.sets.get(v, '?')}"
            elif k == 1220:
                v = LOOT_GAME.get(v, v)
            elif k in (566, 567):
                continue
            c[name] = v
        if aid not in (ROOT,) and self.parents(aid):
            c["parent"] = self._own[self.parents(aid)[0]].get(1)
        c["actions"] = [self.action(a) for a in p.get(567, []) if self.action(a)]
        c["built-in actions"] = [self.action(a) for a in p.get(566, []) if self.action(a)]
        c["inherited"] = sorted(KEYS.get(k, str(k)) for k in p if k not in own and k != 569)
        return c

    def find(self, text):
        """IDs for a numeric ID or a card name (exact, else substring)."""
        if text.isdigit() and int(text) in self._own:
            return [int(text)]
        t = text.lower()
        exact = [a for a, p in self._own.items() if str(p.get(1, "")).lower() == t]
        if exact:
            return sorted(exact, key=lambda a: (300 in self._own[a], a))
        return sorted(a for a, p in self._own.items() if t in str(p.get(1, "")).lower())


# ---- output ----------------------------------------------------------------
STAT_KEYS = ["cost", "attack", "defense", "health", "damage", "level"]


def line(c):
    stats = " ".join(f"{k[:3]} {c[k]}" for k in STAT_KEYS if k in c and c[k] not in (0, None))
    kind = c.get("type") or c.get("parent") or ""
    traits = ", ".join(c.get("traits", []))
    return (f"{c['id']:>10}  {c.get('name', '?')[:34]:<34} {kind:<8} {c.get('class', ''):<8}"
            f" {stats:<34} {traits}")


def show(cd, c, verbose=False):
    out = [f"{c.get('name')}" + (f", {c['subtitle']}" if c.get("subtitle") else "") + f"  [{c['id']}]"]
    for k, v in c.items():
        if k in ("id", "name", "subtitle", "actions", "built-in actions", "inherited"):
            continue
        if not verbose and k.isdigit() and v in (0, "0", False, ""):
            continue          # unnamed type defaults (all in the JSON)
        out.append(f"  {k}: {', '.join(map(str, v)) if isinstance(v, list) else v}")
    if c["inherited"] and verbose:
        out.append(f"  (inherited: {', '.join(c['inherited'])})")
    for title in ("actions", "built-in actions"):
        if c[title]:
            out.append(f"  {title}:")
            for a in c[title]:
                what = a["prompt"] or ("(passive)" if a["passive"] else "(no text)")
                out.append(f"    {a['id']} (base {a['base']}/{a['variant']}): {what}")
    return "\n".join(out)


def to_json(cd):
    """{"sets", "enums", "cards", "actions"}: cards list their action IDs;
    every action used by a card is in "actions" once (cards share them,
    e.g. every plain unit has the Unit type's 15)."""
    cards, actions = {}, {}
    for a in cd.ids():
        c = cd.card(a)
        for k in ("actions", "built-in actions"):
            for x in c[k]:
                actions[x["id"]] = x
            c[k] = [x["id"] for x in c[k]]
        cards[a] = c
    return {"sets": cd.sets, "enums": cd.enums, "cards": cards,
            "actions": dict(sorted(actions.items()))}


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return
    cd = CardData()
    cmd, args = argv[0], argv[1:]
    if cmd == "list":
        q = args[0].lower() if args else ""
        for a in cd.ids():
            c = cd.card(a)
            if q in f"{c.get('name', '')} {c.get('subtitle', '')}".lower():
                print(line(c))
    elif cmd == "show":
        verbose = "-v" in args
        for t in [a for a in args if a != "-v"]:
            ids = cd.find(t)
            if not ids:
                print(f"no card {t!r}")
            for a in ids[:10]:
                print(show(cd, cd.card(a), verbose))
            if len(ids) > 10:
                print(f"... {len(ids) - 10} more matches")
    elif cmd == "action":
        for t in args:
            print(json.dumps(cd.action(int(t)), indent=1, default=str))
    elif cmd == "json":
        out = args[0] if args else "cards.json"
        with open(out, "w") as f:
            json.dump(to_json(cd), f, indent=1, default=str)
        print(f"wrote {out}: {len(cd.ids())} cards", file=sys.stderr)
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
