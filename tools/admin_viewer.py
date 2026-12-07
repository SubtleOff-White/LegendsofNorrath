#!/usr/bin/env python3
"""Admin viewer: browse the decoded Legends of Norrath data in a browser.

Cards (stats, text, actions, art from cards.rcc), sets, campaigns with their
reward cards, and the fake server's accounts (account properties, reward
cards, spent products, saved decks).  Reads everything live from the client
folder and tools/accounts, tools/decks; changes nothing.

usage: admin_viewer.py [--port N]      then open http://127.0.0.1:N/ (8088)
Only listens on 127.0.0.1: account data stays on this machine.

Pages: admin_viewer.html (one page, no external files).  JSON API:
  /api/cards               every card, short form (for the grid)
  /api/card/ID             one card in full + its other printings
  /api/action/ID           one action record
  /api/rules/ID[?title=T]  an action's rules (or one rule): the tree as text
                           (rules.py) + English sentences (rules_text.py) as
                           [depth, text] lines, #title# replaced by T
  /api/meta                sets, enums
  /api/campaigns           campaigns, scenarios, reward cards
  /api/accounts            user names
  /api/account/NAME        one user: properties, rewards, decks
  /api/collection/NAME     one user's whole collection (archetype counts)
  /api/products            products and what they open into
  /api/decks               the decks shipped in data/decks/
  /api/messages?q=&n=      message strings (msgStorageen.dat) matching q
  /api/search?q=&timing=   actions whose English rules contain q (and/or
                           fire on a timing): the cards that have them
  /art/ID                  card art (JPEG/PNG), 404 if none
  /cardimg/NAME            a card frame piece from cards.rcc /images/card/
                           (template_*, type_*, icon_*, text_icon_* ...)
  /foilmask/ID.png         where the foil shimmer goes on foil card ID (from foil.rcc masks)
  /foilfx/foil_NNNN.png    a foil shimmer frame (foil.rcc /images/effects/, 0000-0089)
  /font/NAME               a client font from cards.rcc /fonts/ (vera*.ttf)"""
import glob, http.server, json, os, re, struct, sys, threading, time, urllib.parse, zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "re"))
from carddata import CardData, STAT_KEYS
from lonproto import Reader, read_property_set
from rcc import Rcc, LANG_C
from rules import Rules
from rules_text import Text
import campaigns as camp

CLIENT = os.path.join(HERE, "..", "LegendsOfNorrath Client")
ACCOUNTS = os.path.join(HERE, "accounts")
DECKS = os.path.join(HERE, "decks")
PAGE = os.path.join(HERE, "admin_viewer.html")
CLIENT_DECKS = os.path.join(CLIENT, "data", "decks")
COLLECTION_FILE = os.path.join(CLIENT, "data", "collections", "default.cln")
COLLECTION_COPIES = 4          # as fake_server.py (LON_COPIES)
PACK_LAYOUT = (11, 3, 1)       # fake_server.py's guess: commons, uncommons, rares
FOIL_OFFSET = 300000
GIF = bytes.fromhex("47494638396101000100800000000000ffffff21f90401000000002c00000000010001000002024401003b")

# Account property keys we know (fake_server.py has the details).
ACCOUNT_KEYS = {1220: "loot preference (2 EQII, 3 EQ)", 0xfc5: "event scenario flags",
                0x1054: "scenario wins per class"}


def json_default(o):
    if isinstance(o, (bytes, bytearray)):
        return o.hex()
    if isinstance(o, (set, tuple)):
        return list(o)
    return str(o)


class Data:
    """Everything the viewer shows, loaded once (accounts re-read per request)."""

    def __init__(self):
        self.cd = CardData()
        self.rules = Rules(self.cd)
        self.text = Text(self.rules)
        self.rcc = Rcc(os.path.join(CLIENT, "cards.rcc"))
        self.foilrcc = Rcc(os.path.join(CLIENT, "foil.rcc"))       # foil shimmer frames + masks
        self.foilmasks = {}
        self.art = self._art_paths()
        self.summary = [self._summary(a) for a in self.cd.ids()]
        self.by_name = {}
        for s in self.summary:
            self.by_name.setdefault(s["name"].lower(), []).append(s["id"])
        self.campaigns = self._campaigns()
        self.progress_keys = {c["key"]: c["title"] for c in self.campaigns}
        self.lock = threading.Lock()
        self._base = None
        self.messages = {m: self.cd.message(m) for m in sorted(self.cd.msg_store.index)}
        self.search_index = None          # built in the background (≈15 s)
        threading.Thread(target=self._build_search, daemon=True).start()

    # ---- art ---------------------------------------------------------------
    def _art_paths(self):
        """card ID -> path in cards.rcc.  /images/card/ID.jpg for most cards;
        some only have a PNG under /images/card/uncompressed*/.  A copy that
        exists only in French/German (e.g. uncompressed_set8/100017128.png)
        loses to an English one."""
        out = {}
        rank = lambda p: (self.rcc.files_lang[p] != LANG_C, not p.endswith(".jpg"))
        for p in self.rcc.files:
            m = re.match(r"/images/card/(?:uncompressed[^/]*/)?(\d+)\.(jpg|png)$", p)
            if m:
                aid = int(m.group(1))
                if aid not in out or rank(p) < rank(out[aid]):
                    out[aid] = p
        return out

    def art_for(self, aid):
        """Art path for a card, in the client's order (session 44, DLL
        0x103b5d10): a card with key 300 (base printing) shows that card's art,
        :/images/card/<300>.jpg, even when it has an image of its own (Tahka
        the avatar shows the Tahka unit's art; hybrid avatars name theirs,
        'fighter_mage'); else a foil shows its base card's; else its own.
        Loot cards and products (key 797) look up their own image first
        (0x10228220), which the fallback chain below does."""
        rec = aid - FOIL_OFFSET if aid not in self.cd._own and aid % 1000000 // 100000 in (3, 4) else aid
        p = self.cd.props(rec) if rec in self.cd._own else {}
        b = str(p.get(300, ""))
        if b and p.get(797) not in (2, 3, 4, 7, 8):
            if b.isdigit() and int(b) in self.art:
                return self.art[int(b)]
            if f"/images/card/{b}.jpg" in self.rcc.files:
                return f"/images/card/{b}.jpg"
        seen = set()
        while aid and aid not in seen:
            seen.add(aid)
            if aid in self.art:
                return self.art[aid]
            p = self.cd.own(aid) if aid in self.cd._own else {}
            base = str(p.get(300, ""))
            if base.isdigit():                            # can be text ('fighter_mage')
                aid = int(base)
            elif aid % 1000000 // 100000 in (3, 4):      # foil ID
                aid -= FOIL_OFFSET
            else:
                return None
        return None

    # ---- cards -------------------------------------------------------------
    ITEM_GRANT = 100005215

    def kind(self, aid, c):
        """Card type, or what else the record is: loot cards (parent Item
        Grant), products (packs, starter decks, Event Pass: property 797),
        the type archetypes themselves, other."""
        t = c.get("type")
        if t and not str(t).isdigit():
            return t
        if t and t != "0":
            return f"Other (type {t})"
        p = self.cd.props(aid)
        if self.ITEM_GRANT in self.cd.parents(aid) or aid == self.ITEM_GRANT:
            return "Loot card"
        if 797 in p:
            return "Product"
        return "Other"

    def _summary(self, aid):
        c = self.cd.card(aid)
        s = {"id": aid, "name": str(c.get("name", "")), "subtitle": str(c.get("subtitle", "")),
             "type": self.kind(aid, c), "class": c.get("class", ""),
             "set": self.cd.props(aid).get(73), "rarity": c.get("rarity", ""),
             "traits": c.get("traits", []), "keywords": c.get("keywords", []),
             "text": str(c.get("rules text", "")), "art": self.art_for(aid) is not None,
             "reprint": 300 in self.cd.own(aid), "face": self.face(aid, c)}
        for k in STAT_KEYS:
            if k in c:
                s[k] = c[k]
        return s

    # ---- card faces (session 23) ---------------------------------------------
    # The client draws a card from pieces in cards.rcc /images/card/: a frame
    # template_<class>_<dark|light|neutral>[_ur][_foil].png (350x489, the art
    # window transparent), the art under it (325x325), the type orb
    # type_<type>_<alignment>.png top left (the cost goes on it), stat icons
    # icon_attack/defense/damage/health.png down the left side, and inline
    # text icons (text_icon_main/arrow/attack/defense/light/dark_<black|white>).
    FRAME_CLASS = {"Fighter": "fighter", "Mage": "mage", "Priest": "priest",
                   "Scout": "rogue", "Generic": "generic"}
    RARITY_CODE = {"Common": "C", "Uncommon": "U", "Rare": "R", "Ultra Rare": "UR",
                   "Promo": "P", "Fixed": "F", "Raid": "M", "EQ": "L", "EQII": "L",
                   "EQP": "LP", "EQIIP": "LP", "AI only": "A"}    # corner codes: DLL map 0x101d2a58

    # Card key 71265 (holiday frame): the client builds :/images/card/template_<name>
    # (+ "_foil" for foils when foil animation is on; only holiday and halloween have one).
    HOLIDAY_FRAME = {70001: "holiday", 70002: "halloween", 70003: "erollisi",
                     70004: "bristlebaneday", 70005: "brewday"}

    # Card key 71293 (raid) on a Raid-rarity card: icon in the top right circle,
    # drawn at (276,5) (DLL 0x1022a5aa).
    RAID_ICON = {70001: "trakanon", 70002: "chardok", 70003: "cheldrak", 70004: "ralkor",
                 70005: "protector", 70006: "balrog", 70008: "anashti", 70009: "khati_sha"}

    def _cardimg(self, name):
        return name if f"/images/card/{name}" in self.rcc.files else None

    def face(self, aid, c):
        traits = [str(t) for t in c.get("traits", [])]
        align = "light" if "Light" in traits else "dark" if "Shadow" in traits else "neutral"
        foil = aid % 1000000 // 100000 in (3, 4)
        rarity = str(c.get("rarity", ""))
        typ = str(c.get("type", ""))
        rec = aid if aid in self.cd._own else aid - FOIL_OFFSET     # foils have no record of their own
        kind = self.kind(rec, c)
        cls = "raid" if rarity == "Raid" else self.FRAME_CLASS.get(str(c.get("class", "")), "generic")
        ur = "_ur" if rarity == "Ultra Rare" else ""
        f = ""        # the client draws a foil on the plain frame plus a masked shimmer (foilmask), not template_*_foil
        holiday = self.HOLIDAY_FRAME.get(self.cd.props(rec).get(71265))
        if kind == "Loot card":
            frames = [f"template_loot{f}.png", "template_loot.png"]
        elif holiday:     # card key 71265: a holiday frame replaces class + alignment (0x10229c35)
            frames = [f"template_{holiday}.png"]
        else:
            frames = [f"template_{cls}_{align}{ur}{f}.png", f"template_{cls}_{align}{ur}.png",
                      f"template_{cls}_{align}.png", f"template_{cls}_neutral.png", "template_generic_neutral.png"]
        frame = next(x for x in frames if self._cardimg(x))
        # foil animation Off (prefs/ui/foils = 2, session 43): the client draws the static
        # <frame>_foil.png instead of plain frame + shimmer; the viewer's "Foil animation" switch
        frame_foil = self._cardimg(frame[:-4] + "_foil.png") if foil else None
        orb = self._cardimg("type_quest.png" if typ == "Quest" else f"type_{typ.lower()}_{align}.png")
        line = ", ".join([typ] + [t for t in traits if t not in ("Light", "Shadow")]) if typ and not typ.isdigit() else kind
        # keywords open the rules text (blue link line); the slot goes right-aligned on the type line
        kws = [str(k) for k in c.get("keywords", [])]
        slots = [str(x) for x in c.get("slots", [])]
        slot = ("Two-Hand" if sorted(slots) == ["Primary", "Secondary"] else
                "One-Hand" if "One-Hand" in kws else ", ".join(slots))
        kws = [k for k in kws if k not in ("Legend", "One-Hand") and not k.isdigit()]
        num = c.get("number") or None
        setno = self.cd.props(rec).get(73)
        plain = kind == "Product" or kind.startswith("Other")    # not a card: its own image, no frame
        if kind == "Loot card":       # client: full-height art, the subtitle ("EverQuest Loot Card") as type line, no text
            line = str(c.get("subtitle", "") or "")
        return {"plain": plain, "loot": kind == "Loot card", "foil": foil and not plain, "frame": frame, "frame_foil": frame_foil,
                "raid_icon": self._cardimg(f"raid_icon_{self.RAID_ICON.get(self.cd.props(rec).get(71293))}.png")
                             if rarity == "Raid" else None, "orb": orb, "dark": align == "dark",
                "name": str(c.get("name", "")), "line": line, "slot": slot, "keywords": kws,
                "legend": str(c.get("subtitle", "")) if "Legend" in [str(k) for k in c.get("keywords", [])] else "",
                "text": str(c.get("rules text", "")), "flavor": str(c.get("flavor text", "") or ""),
                "artist": str(c.get("artist", "") or ""),
                # set code like the client prints it: blank without a rarity, loot numbers two digits ("1L05")
                "code": (f"{setno if setno is not None else ''}{self.RARITY_CODE[rarity]}"
                         f"{(f'{num:02d}' if kind == 'Loot card' and isinstance(num, int) else num) or ''}"
                         if rarity in self.RARITY_CODE else ""),
                "stats": {k: c[k] for k in ("cost", "attack", "defense", "damage", "health", "level") if k in c}}

    # ---- foils (session 42) ---------------------------------------------------
    # The client's zoom draws a foil as the plain card plus an animated shimmer
    # (foil.rcc /images/effects/foil_0000-0089.png, 350x489) through 1-bit masks
    # (foil.rcc /images/foils/large/, 350x489, white = shimmer): foil_layer_1[_ur|_loot]
    # (the frame border), the card's own mask <ID>.bmp (the art minus its subject;
    # foil_layer_2_<type>[_ur] = the whole art window when a card has none), and
    # icon_<stat>_foil for each stat shown.
    def _bmp1(self, name):
        p = "/images/foils/large/" + name
        if p not in self.foilrcc.files:
            return None
        d = self.foilrcc.read(p)
        off = struct.unpack("<I", d[10:14])[0]
        w, h = struct.unpack("<ii", d[18:26])
        white = d[54:57] == b"\xff\xff\xff"               # palette entry 0
        stride = (w + 31) // 32 * 4
        rows = []
        for y in range(abs(h)):
            r = d[off + y * stride: off + y * stride + stride]
            rows.append(bytes(255 if ((r[x >> 3] >> (7 - (x & 7))) & 1) != white else 0 for x in range(w)))
        return rows[::-1] if h > 0 else rows

    def foilmask(self, aid):
        """PNG (white, alpha = mask) of where the shimmer goes on foil card aid."""
        if aid in self.foilmasks:
            return self.foilmasks[aid]
        base = aid - FOIL_OFFSET if aid % 1000000 // 100000 in (3, 4) else aid
        c = self.cd.card(base)
        f = self.face(aid, c)
        typ = str(c.get("type", "")).lower()
        ur = "_ur" if str(c.get("rarity", "")) == "Ultra Rare" else ""
        if f["loot"]:
            names = ["foil_layer_1_loot.bmp", "foil_layer_2_loot.bmp"]
        else:
            # the card's own mask, else its key 300's (0x10225106), else the whole art window
            b300 = str(self.cd.props(base).get(300, "")) if base in self.cd._own else ""
            own = next((f"{n}.bmp" for n in (base, b300) if n and f"/images/foils/large/{n}.bmp" in self.foilrcc.files), None)
            names = [f"foil_layer_1{ur}.bmp", own or f"foil_layer_2_{typ}{ur}.bmp"]
            st = f["stats"]
            for k in ("attack", "defense", "damage", "health", "level"):
                if st.get(k) is None or (k == "damage" and not st[k]) or (k == "level" and st.get("health") is not None):
                    continue
                names.append(f"icon_{k}_foil.bmp")
        layers = [m for m in (self._bmp1(n) for n in names) if m]
        w, h = 350, 489
        raw = bytearray()
        for y in range(h):
            raw.append(0)
            for x in range(w):
                a = 255 if any(m[y][x] for m in layers) else 0
                raw += bytes((255, 255, 255, a))
        chunk = lambda t, b: struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b))
        png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
               + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b""))
        self.foilmasks[aid] = png
        return png

    def card(self, aid):
        if aid not in self.cd._own and aid % 1000000 // 100000 in (3, 4):    # foil: the base card's data
            c = self.card(aid - FOIL_OFFSET)
            c.update(id=aid, name=f"{c.get('name')} (foil)", base_id=aid - FOIL_OFFSET,
                     face=self.face(aid, self.cd.card(aid - FOIL_OFFSET)))
            return c
        c = self.cd.card(aid)
        own = self.cd.own(aid)
        c["raw"] = {str(k): v for k, v in sorted(self.cd.props(aid).items())}
        c["own_keys"] = sorted(str(k) for k in own)
        c["parents"] = [{"id": p, "name": self.cd.own(p).get(1)} for p in self.cd.parents(aid)]
        c["printings"] = [s for s in self.summary_by_ids(self.by_name.get(str(c.get("name", "")).lower(), []))
                          if s["id"] != aid]
        c["art"] = self.art_for(aid) is not None
        c["kind"] = self.kind(aid, c)
        c["face"] = self.face(aid, c)
        if str(own.get(300, "")).isdigit():
            c["base_id"] = int(own[300])
        return c

    def summary_by_ids(self, ids):
        idx = {s["id"]: s for s in self.summary}
        return [idx[i] for i in ids if i in idx]

    def name_of(self, aid):
        p = self.cd._own.get(aid)
        if p is None and aid % 1000000 // 100000 in (3, 4):
            p = self.cd._own.get(aid - FOIL_OFFSET)
            return f"{p.get(1)} (foil)" if p else str(aid)
        return str(p.get(1)) if p else str(aid)

    # ---- campaigns ---------------------------------------------------------
    def _campaigns(self):
        rewards = camp.scenario_rewards(self.cd._own)
        out = []
        for c in camp.read_campaigns():
            scen = []
            for s in c["scen"]:
                script = s["strs"][3]
                rw = rewards.get(script, {})
                scen.append({"title": s["strs"][0], "script": script, "description": s["strs"][2],
                             "strings": s["strs"], "ints": s["ints"],
                             "rewards": [{"id": a, "name": self.name_of(a),
                                          "classes": [self.cd.enums["class"].get(x, x) for x in archs]}
                                         for a, archs in rw.get("cards", [])],
                             "missing": rw.get("missing", [])})
            out.append({"id": c["id"], "title": c["title"], "description": c["desc"],
                        "key": c["key"], "scenarios": scen})
        return out

    # ---- accounts ----------------------------------------------------------
    def users(self):
        names = set()
        for f in glob.glob(os.path.join(ACCOUNTS, "*")):
            names.add(urllib.parse.unquote(os.path.basename(f).split(".")[0]))
        for d in glob.glob(os.path.join(DECKS, "*")):
            names.add(urllib.parse.unquote(os.path.basename(d)))
        return sorted(names)

    def account(self, user):
        q = urllib.parse.quote(user, safe="")
        out = {"name": user, "properties": [], "rewards": None, "decks": []}
        try:
            raw = open(os.path.join(ACCOUNTS, q + ".props"), "rb").read()
            props = read_property_set(Reader(raw))
            out["properties_source"] = f"{q}.props (uploaded by the client)"
        except OSError:
            try:
                props = {int(k): v for k, v in json.load(open(os.path.join(ACCOUNTS, q + ".json"))).items()}
                out["properties_source"] = f"{q}.json (hand-made)"
            except OSError:
                props = {}
        for k, v in sorted(props.items()):
            label = ACCOUNT_KEYS.get(k)
            if k in self.progress_keys:
                label = f"campaign progress: {self.progress_keys[k]} (scenarios won)"
            out["properties"].append({"key": k, "label": label or "", "value": v})
        try:
            rw = json.load(open(os.path.join(ACCOUNTS, q + ".rewards.json")))
            out["rewards"] = {
                "instances": self._instances(rw.get("instances", [])),
                "removed": self._instances(rw.get("removed", [])),
                "granted": [{"what": k, "id": v[0], "name": self.name_of(v[0])}
                            for k, v in rw.get("granted", {}).items()]}
        except OSError:
            pass
        for f in sorted(glob.glob(os.path.join(DECKS, q, "*.eqd"))):
            try:
                out["decks"].append(self.deck(open(f, "rb").read(), os.path.basename(f)))
            except (ValueError, IndexError) as e:
                out["decks"].append({"file": os.path.basename(f), "error": str(e)})
        return out

    def _instances(self, rows):
        """[archetype, instance hi, instance lo] rows -> grouped by card."""
        groups = {}
        for row in rows:
            groups.setdefault(row[0], []).append(row)
        return [{"id": a, "name": self.name_of(a), "count": len(r), "instances": r}
                for a, r in sorted(groups.items(), key=lambda kv: self.name_of(kv[0]))]

    def deck(self, b, fname):
        """EQDeck (70002, 2 headers): DeckID, str, name, str, flag, cards
        (archetype, instance) pairs, versioned extras, avatar, int, the 4
        quests (archetype, instance)."""
        r = Reader(b)
        r.header()
        _, ver = r.header()
        deck_id, _, name, _ = (r.str() for _ in range(4))
        r.int()
        cards = [(r.int(), r.int()) for _ in range(r.int())]
        if ver >= 2: r.int()
        if ver < 4: r.int()
        if ver >= 6: r.int(); r.int()
        if ver >= 8: r.int()
        if ver >= 10: r.int()
        avatar = r.int()
        r.int()
        quests = [pair[0] for pair in ((r.int(), r.int()) for _ in range(r.int()))]
        counts = {}
        for a, _ in cards:
            counts[a] = counts.get(a, 0) + 1
        return {"file": urllib.parse.unquote(fname), "id": deck_id, "name": name,
                "avatar": {"id": avatar, "name": self.name_of(avatar)},
                "quests": [{"id": a, "name": self.name_of(a)} for a in quests],
                "size": len(cards),
                "cards": sorted(({"id": a, "name": self.name_of(a), "count": n} for a, n in counts.items()),
                                key=lambda c: c["name"])}


    # ---- collections (session 23) -------------------------------------------
    def base_collection(self):
        """fake_server.py's shared collection: default.cln (every card x16,
        products x100) capped at COLLECTION_COPIES copies per card (lists of
        more than 16 kept whole) -> {archetype: count}."""
        if self._base is None:
            r = Reader(open(COLLECTION_FILE, "rb").read())
            r.header()
            for _ in range(3):
                r.str()
            base = {}
            for _ in range(r.int()):
                r.int()
                r.header()
                aid = r.int(); r.int(); r.int()
                for lst in range(2):
                    n = r.int()
                    for _ in range(n):
                        r.header(); r.int(); r.int(); r.int()
                    if lst == 0 and n:
                        base[aid] = n if n > 16 else min(n, COLLECTION_COPIES)
            self._base = base
        return self._base

    def collection(self, user):
        """Base collection + the user's added instances (rewards, opened
        products) - the ones they used up, as fake_server.user_collection."""
        counts = dict(self.base_collection())
        q = urllib.parse.quote(user, safe="")
        try:
            rw = json.load(open(os.path.join(ACCOUNTS, q + ".rewards.json")))
        except OSError:
            rw = {}
        added = {}
        for row in rw.get("instances", []):
            counts[row[0]] = counts.get(row[0], 0) + 1
            added[row[0]] = added.get(row[0], 0) + 1
        for row in rw.get("removed", []):
            counts[row[0]] = counts.get(row[0], 0) - 1
        cards = [{"id": a, "count": n, "added": added.get(a, 0)} for a, n in counts.items() if n > 0]
        for c in cards:                                # foils have no record: base card + foil frame
            a = c["id"]
            if a in self.cd._own:
                continue
            if self.cd.own(a - FOIL_OFFSET).get(1):
                base = self.cd.card(a - FOIL_OFFSET)
                c.update(name=f"{base.get('name')} (foil)", base=a - FOIL_OFFSET, face=self.face(a, base))
            else:
                c.update(name=f"archetype {a} (no card record)", unknown=True)
        return {"name": user, "total": sum(c["count"] for c in cards), "distinct": len(cards),
                "added": sum(added.values()), "removed": len(rw.get("removed", [])), "cards": cards,
                "note": f"default.cln capped at {COLLECTION_COPIES} copies per card + rewards - spent"}

    # ---- products and shipped decks -------------------------------------------
    def shipped_decks(self):
        out = []
        for f in sorted(glob.glob(os.path.join(CLIENT_DECKS, "*.eqd"))):
            name = os.path.basename(f)[:-4]
            try:
                d = self.deck(open(f, "rb").read(), os.path.basename(f))
            except (ValueError, IndexError) as e:
                d = {"file": os.path.basename(f), "error": str(e), "cards": []}
            if name.isdigit():
                d["product"] = {"id": int(name), "name": self.name_of(int(name))}
            out.append(d)
        return out

    def products(self):
        decks = {d.get("product", {}).get("id"): d for d in self.shipped_decks()}
        out = []
        for s in self.summary:
            if s["type"] != "Product":
                continue
            aid, p = s["id"], self.cd.props(s["id"])
            item = {"id": aid, "name": s["name"], "art": s["art"], "kind": p.get(797)}
            if aid in decks:
                item["contents"] = "deck"
                item["deck"] = decks[aid]
            elif aid % 1000000 == 900001 and aid >= 1000000:
                setno = aid // 1000000
                pools = []
                for rar, n in zip(("Common", "Uncommon", "Rare"), PACK_LAYOUT):
                    ids = [c["id"] for c in self.summary if c.get("set") == setno and c["rarity"] == rar
                           and not c["reprint"] and c["id"] >= 100000000]
                    pools.append({"rarity": rar, "per_pack": n, "pool": len(ids), "ids": ids})
                item["contents"] = "booster"
                item["set"] = setno
                item["pools"] = pools
            else:
                item["contents"] = "unknown"
            out.append(item)
        return out

    # ---- rules search (session 23) -------------------------------------------
    def _build_search(self):
        """Every action's English rules as one lower-case string, its timing
        (property 15), and the cards that have it."""
        owners = {}
        for aid in self.cd.ids():
            p = self.cd.props(aid)
            for key in (566, 567):                     # built-in actions, actions
                v = p.get(key)
                for a in (v if isinstance(v, list) else []):
                    if isinstance(a, int):
                        owners.setdefault(a, []).append(aid)
        txt = Text(Rules(self.cd))                    # own instance: no lock needed
        idx = []
        for a in sorted(owners):
            act = self.cd.action(a)
            if not act:
                continue
            try:
                lines = txt.action_lines(a, "this card")
            except Exception as e:                    # keep going
                lines = [(0, f"error {e}")]
            idx.append((a, act["props"].get(15, 0), act.get("passive"), (act["prompt"] or "").replace("#title#", "this card"),
                        "\n".join(t for _, t in lines[1:]).lower(), owners[a]))
        # A base action shared by many cards is a built-in rule (keywords,
        # exert for attack ...): hidden unless asked for.
        per_base = {}
        for a, *_, cards in idx:
            per_base.setdefault(a >> 12, set()).update(cards)
        self.search_index = [(a, t, passive, prompt, text, cards, len(per_base[a >> 12]) > 40)
                             for a, t, passive, prompt, text, cards in idx]

    def search(self, q, timing, builtin=False):
        if self.search_index is None:
            return {"building": True}
        q = q.lower().strip()
        hits = {}
        for a, t, passive, prompt, text, cards, generic in self.search_index:
            if generic and not builtin:
                continue
            if timing and str(t) != timing:
                continue
            if q and q not in text and q not in prompt.lower():
                continue
            for c in cards:
                hits.setdefault(c, []).append(a)
        built = {a for a, *_ in self.search_index}
        return {"actions": sum(len(v) for v in hits.values()), "cards": len(hits), "indexed": len(built),
                "results": [{"id": c, "actions": v[:8]} for c, v in
                            sorted(hits.items(), key=lambda kv: self.name_of(kv[0]))][:600]}


class Handler(http.server.BaseHTTPRequestHandler):
    data = None

    def log_message(self, fmt, *args):
        pass

    def send(self, code, body, ctype="application/json", cache=False):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if cache:
            self.send_header("Cache-Control", "max-age=86400")
        self.end_headers()
        self.wfile.write(body)

    def json(self, obj):
        self.send(200, json.dumps(obj, default=json_default))

    def do_GET(self):
        d = self.data
        path = urllib.parse.urlparse(self.path).path
        parts = [urllib.parse.unquote(p) for p in path.strip("/").split("/")]
        try:
            if path in ("/", "/index.html"):
                page = open(PAGE, "rb").read()
                av = str(int(max(os.path.getmtime(os.path.join(HERE, f)) for f in ("rcc.py", "admin_viewer.py"))))
                page = page.replace(b"__ASSET_V__", av.encode())
                # ?shot=MS (for headless screenshots, which are taken at the
                # load event): an image answered MS later holds the load
                # event back until the page's own requests are done.
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                if "shot" in q:
                    page = page.replace(b"</body>", f'<img src="/delay/{int(q["shot"][0])}" hidden></body>'.encode())
                return self.send(200, page, "text/html; charset=utf-8")
            if parts[0] == "delay" and len(parts) == 2:
                time.sleep(min(int(parts[1]), 20000) / 1000)
                return self.send(200, GIF, "image/gif")
            if parts[0] == "art" and len(parts) == 2:
                p = d.art_for(int(parts[1]))
                if not p:
                    return self.send(404, "no art", "text/plain")
                with d.lock:
                    body = d.rcc.read(p)
                return self.send(200, body, "image/png" if p.endswith(".png") else "image/jpeg", cache=True)
            if parts[0] == "cardimg" and len(parts) == 2 and re.fullmatch(r"[\w.-]+", parts[1]):
                if not d._cardimg(parts[1]):
                    return self.send(404, "no such image", "text/plain")
                with d.lock:
                    body = d.rcc.read("/images/card/" + parts[1])
                return self.send(200, body, "image/png" if parts[1].endswith(".png") else "image/jpeg", cache=True)
            if parts[0] == "foilmask" and len(parts) == 2 and parts[1].endswith(".png"):
                with d.lock:
                    body = d.foilmask(int(parts[1][:-4]))
                return self.send(200, body, "image/png", cache=True)
            if parts[0] == "foilfx" and len(parts) == 2 and re.fullmatch(r"foil_\d{4}\.png", parts[1]):
                with d.lock:
                    body = d.foilrcc.read("/images/effects/" + parts[1])
                return self.send(200, body, "image/png", cache=True)
            if parts[0] == "font" and len(parts) == 2 and re.fullmatch(r"vera\w*\.ttf", parts[1]):
                if "/fonts/" + parts[1] not in d.rcc.files:
                    return self.send(404, "no such font", "text/plain")
                with d.lock:
                    body = d.rcc.read("/fonts/" + parts[1])
                return self.send(200, body, "font/ttf", cache=True)
            if parts[0] != "api":
                return self.send(404, "not found", "text/plain")
            what = parts[1] if len(parts) > 1 else ""
            arg = parts[2] if len(parts) > 2 else None
            if what == "cards":
                return self.json(d.summary)
            if what == "card" and arg:
                return self.json(d.card(int(arg)))
            if what == "action" and arg:
                return self.json(d.cd.action(int(arg)))
            if what == "rules" and arg:
                i = int(arg)
                with d.lock:
                    lines = (d.rules.describe_action(i) if d.cd.action(i)
                             else d.rules.describe_rule(i) if i in d.rules else ["no such action or rule"])
                    title = (urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("title") or [None])[0]
                    if d.cd.action(i):
                        say = d.text.action_lines(i, title)[1:]
                    elif i in d.rules:
                        d.text.title = title
                        say = d.text.stmts(d.rules.get(i), 2)
                    else:
                        say = []
                return self.json({"id": i, "text": "\n".join(lines), "sentences": say})
            if what == "meta":
                return self.json({"sets": d.cd.sets, "enums": d.cd.enums})
            if what == "campaigns":
                return self.json(d.campaigns)
            if what == "collection" and arg:
                return self.json(d.collection(arg))
            if what == "products":
                return self.json(d.products())
            if what == "decks":
                return self.json(d.shipped_decks())
            if what in ("messages", "search"):
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                q = (qs.get("q") or [""])[0]
                if what == "search":
                    return self.json(d.search(q, (qs.get("timing") or [""])[0], (qs.get("all") or [""])[0] == "1"))
                ql = q.lower()
                hits = [{"id": m, "text": t} for m, t in d.messages.items()
                        if t and (not ql or ql in t.lower() or q == str(m))]
                n = int((qs.get("n") or ["300"])[0])
                return self.json({"total": len(d.messages), "matches": len(hits), "results": hits[:n]})
            if what == "timings":
                from rules import EVENTS, TIMINGS
                used = sorted({t for _, t, *_ in (d.search_index or [])})
                return self.json([{"id": t, "name": TIMINGS.get(t) or EVENTS.get(t, f"event {t}")} for t in used])
            if what == "accounts":
                return self.json(d.users())
            if what == "account" and arg:
                return self.json(d.account(arg))
            return self.send(404, json.dumps({"error": "unknown"}))
        except (KeyError, ValueError) as e:
            return self.send(404, json.dumps({"error": f"{type(e).__name__}: {e}"}))


def main(argv):
    port = 8088
    if "--port" in argv:
        port = int(argv[argv.index("--port") + 1])
    print("loading card data ...", file=sys.stderr)
    Handler.data = Data()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"admin viewer on http://127.0.0.1:{port}/  ({len(Handler.data.summary)} cards,"
          f" {len(Handler.data.art)} images)", file=sys.stderr)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main(sys.argv[1:])
