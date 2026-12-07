// Opening products (Collection -> Packs -> right-click -> "Open a deck"),
// ported from fake_server.py.  See NOTES.md "Collection screen" for the
// messages.  Product data comes from the products / booster_pool tables
// (server/tools/gen_gamedata.py).
#include <algorithm>
#include <fstream>
#include <iterator>
#include <set>

#include "log.h"
#include "server.h"

namespace lon {

static constexpr int32_t RARITY_COMMON = 70035, RARITY_UNCOMMON = 70036, RARITY_RARE = 70037;
static constexpr int LOOT_PREF_KEY = 1220;   // account property: 3 EQ, 2 EQII (the client's default)

// Loot rarities by preference: (loot, rare loot).
static std::pair<int32_t, int32_t> loot_rarities(int pref) {
    return pref == 3 ? std::make_pair(70042, 70044) : std::make_pair(70043, 70045);
}

// Archetype IDs of an .eqd deck's cards, ascending.  EQDeck (70002, 2
// headers): 4 strings, an int, then count x (archetype, instance).
static std::optional<std::vector<int32_t>> deck_archetypes(const std::string& path) {
    std::ifstream f(path, std::ios::binary);
    if (!f) return std::nullopt;
    Bytes data(std::istreambuf_iterator<char>(f), {});
    try {
        Reader r(data);
        r.headers(2);
        for (int k = 0; k < 4; ++k) r.s();
        r.i();
        std::vector<int32_t> out;
        for (uint32_t n = r.u(); n; --n) {
            out.push_back(r.i());
            r.i();
        }
        std::sort(out.begin(), out.end());
        return out;
    } catch (const WireError&) {
        log("bad deck file " + path);
        return std::nullopt;
    }
}

const std::vector<int32_t>& Server::pool(int32_t set_no, int32_t rarity) {
    auto key = std::make_pair(set_no, rarity);
    auto it = pools_.find(key);
    if (it == pools_.end()) it = pools_.emplace(key, db_.booster_pool(set_no, rarity)).first;
    return it->second;
}

int Server::loot_preference(uint32_t account) {
    auto props = db_.properties(account);
    auto it = props.find(LOOT_PREF_KEY);
    if (it != props.end()) {
        try {
            Reader r(it->second);
            r.header();   // ValueData
            int32_t type = r.i();
            r.i();
            if (type == VT_INT) {
                int32_t v = r.i();
                if (v == 2 || v == 3) return v;
            }
        } catch (const WireError&) {
        }
    }
    return 2;
}

// The real pack layout is unknown; this is fake_server.py's guess: LON_PACK
// commons/uncommons/rares, a loot card for the account's preference replaces
// the first common with LON_LOOT_CHANCE (a rare loot card 1 in 5 of those),
// and one common/uncommon/rare becomes foil with LON_FOIL_CHANCE.
std::vector<int32_t> Server::roll_booster(int32_t set_no, uint32_t account) {
    std::uniform_real_distribution<double> chance(0, 1);
    auto pick = [&](const std::vector<int32_t>& v) {
        return v[std::uniform_int_distribution<size_t>(0, v.size() - 1)(rng_)];
    };
    const int32_t rarities[] = {RARITY_COMMON, RARITY_UNCOMMON, RARITY_RARE};
    std::vector<int32_t> cards;
    std::vector<bool> foilable;
    for (size_t k = 0; k < 3 && k < cfg_.pack_layout.size(); ++k) {
        const auto& p = pool(set_no, rarities[k]);
        if (p.empty()) continue;
        for (int n = 0; n < cfg_.pack_layout[k]; ++n) {
            cards.push_back(pick(p));
            foilable.push_back(true);
        }
    }
    if (cards.empty()) return cards;
    if (chance(rng_) < cfg_.loot_chance) {
        auto [common, rare] = loot_rarities(loot_preference(account));
        const std::vector<int32_t>* p = chance(rng_) < 0.2 ? &pool(set_no, rare) : nullptr;
        if (!p || p->empty()) p = &pool(set_no, common);
        if (!p->empty()) {
            cards[0] = pick(*p);
            foilable[0] = false;
        }
    }
    if (chance(rng_) < cfg_.foil_chance) {
        size_t i = std::uniform_int_distribution<size_t>(0, cards.size() - 1)(rng_);
        if (foilable[i]) cards[i] += FOIL_OFFSET;
    }
    return cards;
}

std::optional<std::vector<int32_t>> Server::product_contents(const Product& p, uint32_t account) {
    if (p.kind == "deck") return deck_archetypes(cfg_.client_dir + "/data/decks/" + std::to_string(p.archetype) + ".eqd");
    if (p.kind == "booster") {
        auto cards = roll_booster(p.set_no, account);
        if (!cards.empty()) return cards;
    }
    return std::nullopt;
}

// C->S SynchronizationCommand_ProcessBulkFulfillment (313, v1, 3 headers):
// list of InstanceID, the products to open.  Per product: S->C
// RemoveInstances (143, v1, 3 headers: list of InstanceID) for the product,
// then StartDelivery (source = product name) + Complete with its cards.
void Server::h_process_bulk_fulfillment(Session& s, Reader& r) {
    r.headers(3);
    std::vector<Instance> products;
    for (uint32_t n = r.u(); n; --n) {
        r.header();
        Instance in;
        in.archetype = r.i();
        in.sub = r.i();
        in.serial = r.i();
        products.push_back(in);
    }
    auto coll = user_collection(s.account, nullptr);
    std::vector<Instance> owned;
    for (auto& p : products)
        if (std::find(coll.begin(), coll.end(), p) != coll.end()) owned.push_back(p);
    auto counts = db_.added_counts(s.account);
    std::set<std::tuple<int32_t, int32_t, int32_t>> opened;
    for (auto& p : products) {
        std::string what = "(" + std::to_string(p.archetype) + ", " + std::to_string(p.sub) + ", " +
                           std::to_string(p.serial) + ")";
        auto info = db_.product(p.archetype);
        std::string name = info ? info->name : std::to_string(p.archetype);
        auto key = std::make_tuple(p.archetype, p.sub, p.serial);
        if (std::find(owned.begin(), owned.end(), p) == owned.end() || opened.count(key)) {
            log("    open: " + what + " '" + name + "': not owned, ignored");
            continue;
        }
        auto contents = info ? product_contents(*info, s.account) : std::nullopt;
        if (!contents) {
            log("    open: " + what + " '" + name + "': contents unknown, ignored");
            continue;
        }
        std::vector<Instance> cards;
        for (int32_t a : *contents) cards.push_back({a, 0, REWARD_SERIAL_BASE + ++counts[a]});
        if (!db_.change_collection(s.account, {p}, cards, name)) {
            log("    open: " + what + " '" + name + "': database error, ignored");
            counts = db_.added_counts(s.account);
            continue;
        }
        opened.insert(key);
        log("    open: " + s.user + " opened " + what + " '" + name + "': " + std::to_string(cards.size()) + " cards");
        Writer w;
        w.headers(cls::SynchronizationCommand_RemoveInstances, 1, 3);
        w.i(1).header(cls::InstanceID, 1).i(p.archetype).i(p.sub).i(p.serial);
        send(s, w.frame());
        deliver(s, cards, name);
    }
}

}  // namespace lon
