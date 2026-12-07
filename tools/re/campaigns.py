#!/usr/bin/env python3
"""Dump data/campaign.dat: campaigns, their scenarios and all raw fields.
usage: campaigns.py [--all]   (default: only the first scenario's raw fields)"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from lonproto import Reader
P = os.path.join(os.path.dirname(os.path.abspath(__file__)), "../../LegendsOfNorrath Client/data/campaign.dat")

def read_campaigns(path=P):
    r = Reader(open(path, "rb").read())
    out = []
    for _ in range(r.int()):
        c = {"hdr": r.header(), "id": r.int(), "i1": r.int(),
             "title": r.str(), "thumb": r.str(), "desc": r.str(), "scen": []}
        for _ in range(r.int()):
            s = {"hdr": r.header(), "i0": r.int(), "strs": [r.str() for _ in range(5)],
                 "ints": [r.int() for _ in range(7)], "s6": r.str()}
            c["scen"].append(s)
        c["key"], c["i2"], c["i3"] = r.int(), r.int(), r.int()
        out.append(c)
    assert r.left() == 0, r.left()
    return out

if __name__ == "__main__":
    for c in read_campaigns():
        print(f"#{c['id']} key={c['key']} i1={c['i1']} i2={c['i2']} i3={c['i3']} {c['title']}")
        for s in c["scen"]:
            print(f"   i0={s['i0']} ints={s['ints']} s6={s['s6']!r} | {s['strs'][0]} | {s['strs'][2]} | {s['strs'][4][:60]!r}")


# --------------------------------------------------------------------------
# Scenario rewards.  The descriptions name them in text:
#   "Reward card - NAME[, SUBTITLE]."  or
#   "Reward card - A (Fighter, Scout, or Generic) or B (Mage or Priest)."
# "Loot card - ..." entries are all "TBD" and are ignored.
# --------------------------------------------------------------------------
import re
ARCH_CODES = {"fighter": 70001, "generic": 70002, "mage": 70003, "priest": 70004, "scout": 70005}
ALL_ARCHS = tuple(ARCH_CODES.values())


def reward_options(desc):
    """[(card text, (archetype codes...))] or [] if the scenario has no reward card."""
    m = re.search(r"Reward cards? ?[-:] ?(.+?)\.(?:\s|$)", desc)
    if not m:
        return []
    out = []
    for part in re.split(r"\)\s+or\s+", m.group(1)):
        pm = re.match(r"(.+?)\s*\(([^)]*)\)?\s*$", part)
        if pm:
            archs = tuple(ARCH_CODES[w] for w in re.findall(r"[a-z]+", pm.group(2).lower()) if w in ARCH_CODES)
            out.append((pm.group(1), archs))
        else:
            out.append((part, ALL_ARCHS))
    return out


def scenario_rewards(cards=None):
    """{script name: {"campaign", "key", "title", "lower": bool,
                      "cards": [(archetype ID, (avatar archetype codes...))]}}
    "lower": winning on Medium/Hard also grants the lower difficulties' rewards."""
    from cards import card_props, find_card
    cards = cards or card_props()
    out = {}
    for c in read_campaigns():
        for s in c["scen"]:
            desc = s["strs"][2]
            opts = []
            for text, archs in reward_options(desc):
                aid = find_card(cards, text)
                if aid:
                    opts.append((aid, archs))
            out[s["strs"][3]] = {"campaign": c["id"], "key": c["key"], "title": s["strs"][0],
                                 "lower": "each lower difficulty" in desc, "cards": opts,
                                 "missing": [t for t, _ in reward_options(desc) if not find_card(cards, t)]}
    return out
