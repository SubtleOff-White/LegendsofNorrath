// MariaDB store: accounts, account properties, decks, collection changes.
// Thin wrapper over libmariadb's text protocol; values are escaped, blobs
// sent as hex literals.  Single-threaded (the server has one loop).
#pragma once

#include <cstdint>
#include <map>
#include <optional>
#include <string>
#include <vector>

#include "wire.h"

struct st_mysql;

namespace lon {

struct DbConfig {
    std::string host = "localhost", user = "lon", password = "lon", name = "lon";
    unsigned port = 3306;
};

struct Account {
    uint32_t id = 0;
    std::string name;
    bool has_password = false;
    int gender = 0;
    bool guest = false;
};

struct Instance {   // an InstanceID: archetype, sub ID, serial
    int32_t archetype, sub, serial;
    bool operator==(const Instance& o) const { return archetype == o.archetype && sub == o.sub && serial == o.serial; }
};

struct RewardOption {   // a row of scenario_rewards
    int32_t card;
    std::vector<int32_t> archetypes;   // avatar archetype codes that get this option
    std::string title;
};

struct Product {        // a row of products
    int32_t archetype = 0;
    std::string name;
    int32_t set_no = 0;
    std::string kind;   // deck, booster, unknown
};

struct CollectionChange {
    int type;   // 1 added, 2 removed
    Instance inst;
};

class Db {
public:
    ~Db();
    bool connect(const DbConfig& cfg);
    bool apply_schema(const std::string& path);

    std::optional<Account> account_by_name(const std::string& name);
    std::optional<Account> create_account(const std::string& name, const std::string* password);
    bool check_password(uint32_t id, const std::string& password);
    void set_password(uint32_t id, const std::string& password);
    void touch_login(uint32_t id);
    // Guests: a temporary account GuestN (lowest free N); deleted with
    // everything it owns (foreign keys cascade).
    std::optional<Account> create_guest();
    void delete_account(uint32_t id);
    int delete_guests();

    // One-time login tickets (login_tickets): issue returns a fresh random
    // ticket for `name`, valid `ttl` seconds; redeem marks it used and returns
    // the account name, or nothing if it's unknown, used or expired.
    std::optional<std::string> issue_ticket(const std::string& name, int ttl, const std::string& issuer);
    std::optional<std::string> redeem_ticket(const std::string& ticket);
    int purge_tickets();   // drops used and expired tickets older than a day

    PropEntries properties(uint32_t id);
    void set_properties(uint32_t id, const PropEntries& entries);   // upsert these keys
    void delete_property(uint32_t id, int32_t key);

    std::vector<std::pair<std::string, Bytes>> decks(uint32_t id);   // by DeckID
    void save_deck(uint32_t id, const std::string& deck_id, const Bytes& data, std::optional<int32_t> format);
    bool delete_deck(uint32_t id, const std::string& deck_id);

    std::vector<CollectionChange> collection_changes(uint32_t id);
    int count_added(uint32_t id, int32_t archetype);   // added instances of this archetype

    std::map<int32_t, int> added_counts(uint32_t id);   // archetype -> added instances
    // Removes and adds collection instances (one transaction).
    bool change_collection(uint32_t id, const std::vector<Instance>& removed, const std::vector<Instance>& added,
                           const std::string& source);

    // game data (tools/gen_gamedata.py)
    std::optional<Product> product(int32_t archetype);
    std::vector<int32_t> booster_pool(int32_t set_no, int32_t rarity);
    int product_count();

    // scenario rewards
    int scenario_reward_count();
    std::vector<RewardOption> scenario_rewards(const std::string& script);
    bool reward_granted(uint32_t id, const std::string& key);
    // Records the grant and adds the instance to the collection (one transaction).
    bool grant_reward(uint32_t id, const std::string& key, const Instance& inst, const std::string& source);

private:
    using Row = std::vector<std::optional<std::string>>;
    bool exec(const std::string& sql);
    std::vector<Row> query(const std::string& sql);
    bool ensure();
    std::string esc(const std::string& s);
    static std::string hex(const uint8_t* p, size_t n);
    std::optional<Account> account_where(const std::string& cond);

    st_mysql* db_ = nullptr;
    DbConfig cfg_;
};

}  // namespace lon
