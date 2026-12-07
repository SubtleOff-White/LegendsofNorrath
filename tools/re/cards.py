#!/usr/bin/env python3
"""Cards from data/archetypes/storage.dat (EQArchetype records).

Each record: EQArchetype header x2, archetype ID, a few bytes, then a
PropertySet (23).  Known property keys:
  1 name, 5 subtitle, 28 card type, 300 base archetype (variant/promo
  printings), 630 rules text, 643 flavor text, 71177 avatar archetype
  (70001 Fighter, 70002 Generic, 70003 Mage, 70004 Priest, 70005 Scout),
  576 cost, 71165 attack, 71166 defense, 71167 health, 71168 damage bonus (?).
Foil printings aren't records: foil ID = base ID + 300000 (the client treats
(id % 1000000) // 100000 in (3, 4) as foil).

usage: cards.py [NAME-SUBSTRING]   prints ID, name, subtitle, base."""
import os, sys, zlib
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from lonproto import Reader, read_property_set
P = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                 "../../LegendsOfNorrath Client/data/archetypes/storage.dat")
ARCHETYPES = {70001: "Fighter", 70002: "Generic", 70003: "Mage", 70004: "Priest", 70005: "Scout"}
FOIL_OFFSET = 300000


def records(path=P):
    d, pos = open(path, "rb").read(), 0
    while (i := d.find(b"\x78\x9c", pos)) >= 0:
        try:
            z = zlib.decompressobj()
            out = z.decompress(d[i:])
            yield out
            pos = len(d) - len(z.unused_data)
        except zlib.error:
            pos = i + 1


def card_props(path=P):
    """{archetype ID: PropertySet dict}"""
    out = {}
    for rec in records(path):
        r = Reader(rec)
        r.header(); r.header()
        aid = r.int()
        r.pos = rec.find(b"\x27\x01\x01", r.pos)
        out[aid] = read_property_set(r)
    return out


def card_names(path=P):
    """{archetype ID: name}"""
    return {a: p[1] for a, p in card_props(path).items() if 1 in p}


# Reward names in campaign.dat that don't match the card's name.
ALIASES = {
    "troll tunneller": "troll tunneler",
    "tahka estarim": "tahka, estarim protector",
    "mark of mithaniel marr": "mark of mithaniel's might",   # best guess
}


def find_card(cards, text):
    """Archetype ID for a card named in text ("Name" or "Name, Subtitle").
    Prefers the base printing (no property 300).  None if not found."""
    text = text.strip().lower()
    text = ALIASES.get(text, text)
    hits = [a for a, p in cards.items()
            if str(p.get(1, "")).strip().lower() == text
            or f"{str(p.get(1, '')).strip()}, {str(p.get(5, '')).strip()}".lower() == text]
    if not hits and "," in text:
        return find_card(cards, text.split(",")[0])
    hits.sort(key=lambda a: (300 in cards[a], a))
    return hits[0] if hits else None


if __name__ == "__main__":
    q = sys.argv[1].lower() if len(sys.argv) > 1 else ""
    for aid, p in sorted(card_props().items()):
        if q in str(p.get(1, "")).lower():
            print(aid, p.get(1), "|", p.get(5, ""), "| base", p.get(300, "-"))
