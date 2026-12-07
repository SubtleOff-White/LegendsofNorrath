#!/usr/bin/env python3
"""Print SQL that fills the lon database's game data tables from the client's
data files, so lon_server never parses card data itself:
  scenario_rewards  each scenario's reward card(s), read from its description
                    in data/campaign.dat (tools/re/campaigns.py, the same table
                    fake_server.py builds at startup)
  products          products (card property 797 = 2 pack / 3 deck / 4 Event
                    Pass): name, set, kind (deck = data/decks/<id>.eqd exists,
                    booster = <set>900001, else unknown = can't be opened)
  booster_pool      base printings per (set, rarity) that boosters roll from
                    (as fake_server.set_pool: no foils, no variants)
Re-runnable (replaces the tables' rows).

usage: python3 server/tools/gen_gamedata.py | mariadb -ulon -plon lon
(run lon_server once first, so the tables exist)."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RE = os.path.join(HERE, "..", "..", "tools", "re")
DECKS = os.path.join(HERE, "..", "..", "LegendsOfNorrath Client", "data", "decks")
sys.path.insert(0, RE)
from campaigns import scenario_rewards  # noqa: E402
from cards import card_props  # noqa: E402

POOL_RARITIES = (70035, 70036, 70037,          # common, uncommon, rare
                 70042, 70043, 70044, 70045)   # loot EQ / EQII, rare loot EQ / EQII


def q(s):
    return "'" + str(s).replace("\\", "\\\\").replace("'", "''") + "'"


def rows(table, values, chunk=500):
    for i in range(0, len(values), chunk):
        print(f"INSERT INTO {table} VALUES " + ", ".join(values[i:i + chunk]) + ";")


cards = card_props()
print("START TRANSACTION;")

# scenario rewards
table = scenario_rewards(cards)
vals = []
for script, info in sorted(table.items()):
    for opt, (card, archs) in enumerate(info["cards"]):
        vals.append(f"({q(script)}, {opt}, {card}, {q(','.join(map(str, archs)))}, {q(info['title'])}, "
                    f"{int(info['lower'])})")
    for t in info["missing"]:
        print(f"-- {script}: no card found for {t!r}")
print("DELETE FROM scenario_rewards;")
rows("scenario_rewards", vals)
print(f"-- scenario_rewards: {len(vals)} options for {sum(1 for v in table.values() if v['cards'])} scenarios",
      file=sys.stderr)

# products
vals = []
kinds = {}
for aid, p in sorted(cards.items()):
    if p.get(797) not in (2, 3, 4) or aid >= 100000000:
        continue
    if os.path.exists(os.path.join(DECKS, f"{aid}.eqd")):
        kind = "deck"
    elif aid % 1000000 == 900001 and aid >= 1000000:
        kind = "booster"
    else:
        kind = "unknown"
    kinds[kind] = kinds.get(kind, 0) + 1
    vals.append(f"({aid}, {q(p.get(1, aid))}, {p.get(73) or 'NULL'}, {q(kind)})")
print("DELETE FROM products;")
rows("products", vals)
print(f"-- products: {kinds}", file=sys.stderr)

# booster pools
vals = []
for aid, p in sorted(cards.items()):
    if (aid >= 100000000 and (aid % 1000000) // 100000 not in (3, 4) and 300 not in p
            and p.get(73) is not None and p.get(76) in POOL_RARITIES):
        vals.append(f"({p[73]}, {p[76]}, {aid})")
print("DELETE FROM booster_pool;")
rows("booster_pool", vals)
print(f"-- booster_pool: {len(vals)} cards", file=sys.stderr)
print("COMMIT;")
