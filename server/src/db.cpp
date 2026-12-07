#include "db.h"

#include <mysql.h>

#include <fstream>
#include <sstream>

#include "log.h"

namespace lon {

Db::~Db() {
    if (db_) mysql_close(db_);
}

bool Db::connect(const DbConfig& cfg) {
    cfg_ = cfg;
    if (db_) mysql_close(db_);
    db_ = mysql_init(nullptr);
    if (!mysql_real_connect(db_, cfg.host.c_str(), cfg.user.c_str(), cfg.password.c_str(), cfg.name.c_str(),
                            cfg.port, nullptr, CLIENT_MULTI_STATEMENTS)) {
        log("db: connect to " + cfg.user + "@" + cfg.host + "/" + cfg.name + " failed: " + mysql_error(db_));
        mysql_close(db_);
        db_ = nullptr;
        return false;
    }
    mysql_set_character_set(db_, "latin1");   // the client's strings are latin-1
    return true;
}

bool Db::ensure() {
    if (db_ && mysql_ping(db_) == 0) return true;
    log("db: connection lost, reconnecting");
    return connect(cfg_);
}

bool Db::apply_schema(const std::string& path) {
    std::ifstream f(path);
    if (!f) {
        log("db: can't read " + path);
        return false;
    }
    std::stringstream ss;
    ss << f.rdbuf();
    if (!ensure()) return false;
    if (mysql_real_query(db_, ss.str().data(), ss.str().size())) {
        log(std::string("db: schema failed: ") + mysql_error(db_));
        return false;
    }
    // multi-statement: drain every result
    do {
        if (MYSQL_RES* res = mysql_store_result(db_)) mysql_free_result(res);
        if (mysql_errno(db_)) {
            log(std::string("db: schema failed: ") + mysql_error(db_));
            return false;
        }
    } while (mysql_next_result(db_) == 0);
    if (mysql_errno(db_)) {
        log(std::string("db: schema failed: ") + mysql_error(db_));
        return false;
    }
    return true;
}

bool Db::exec(const std::string& sql) {
    if (!ensure()) return false;
    if (mysql_real_query(db_, sql.data(), sql.size())) {
        log("db: " + std::string(mysql_error(db_)) + " in: " + sql.substr(0, 200));
        return false;
    }
    if (MYSQL_RES* res = mysql_store_result(db_)) mysql_free_result(res);
    return true;
}

std::vector<Db::Row> Db::query(const std::string& sql) {
    std::vector<Row> rows;
    if (!ensure()) return rows;
    if (mysql_real_query(db_, sql.data(), sql.size())) {
        log("db: " + std::string(mysql_error(db_)) + " in: " + sql.substr(0, 200));
        return rows;
    }
    MYSQL_RES* res = mysql_store_result(db_);
    if (!res) return rows;
    unsigned n = mysql_num_fields(res);
    while (MYSQL_ROW r = mysql_fetch_row(res)) {
        unsigned long* len = mysql_fetch_lengths(res);
        Row row(n);
        for (unsigned k = 0; k < n; ++k)
            if (r[k]) row[k] = std::string(r[k], len[k]);
        rows.push_back(std::move(row));
    }
    mysql_free_result(res);
    return rows;
}

std::string Db::esc(const std::string& s) {
    std::string out(s.size() * 2 + 1, '\0');
    out.resize(mysql_real_escape_string(db_, out.data(), s.data(), s.size()));
    return "'" + out + "'";
}

std::string Db::hex(const uint8_t* p, size_t n) {
    if (!n) return "''";
    static const char d[] = "0123456789abcdef";
    std::string out = "0x";
    out.reserve(2 + n * 2);
    for (size_t k = 0; k < n; ++k) {
        out += d[p[k] >> 4];
        out += d[p[k] & 15];
    }
    return out;
}

static uint32_t to_u32(const std::optional<std::string>& v) { return v ? static_cast<uint32_t>(std::stoul(*v)) : 0; }
static int32_t to_i32(const std::optional<std::string>& v) { return v ? static_cast<int32_t>(std::stol(*v)) : 0; }

std::optional<Account> Db::account_where(const std::string& cond) {
    auto rows = query("SELECT id, name, password_hash IS NOT NULL, gender, is_guest FROM accounts WHERE " + cond);
    if (rows.empty()) return std::nullopt;
    Account a;
    a.id = to_u32(rows[0][0]);
    a.name = rows[0][1].value_or("");
    a.has_password = to_i32(rows[0][2]) != 0;
    a.gender = to_i32(rows[0][3]);
    a.guest = to_i32(rows[0][4]) != 0;
    return a;
}

std::optional<Account> Db::account_by_name(const std::string& name) {
    if (!ensure()) return std::nullopt;
    return account_where("name = " + esc(name));
}

std::optional<Account> Db::create_account(const std::string& name, const std::string* password) {
    if (!ensure() || !exec("INSERT INTO accounts (name) VALUES (" + esc(name) + ")")) return std::nullopt;
    uint32_t id = static_cast<uint32_t>(mysql_insert_id(db_));
    if (password) set_password(id, *password);
    return account_where("id = " + std::to_string(id));
}

void Db::set_password(uint32_t id, const std::string& password) {
    exec("UPDATE accounts SET password_salt = MD5(RAND()), "
         "password_hash = SHA2(CONCAT(password_salt, " + esc(password) + "), 256) WHERE id = " + std::to_string(id));
}

bool Db::check_password(uint32_t id, const std::string& password) {
    if (!ensure()) return false;
    auto rows = query("SELECT password_hash = SHA2(CONCAT(password_salt, " + esc(password) +
                      "), 256) FROM accounts WHERE id = " + std::to_string(id));
    return !rows.empty() && to_i32(rows[0][0]) == 1;
}

std::optional<Account> Db::create_guest() {
    if (!ensure()) return std::nullopt;
    for (int n = 1; n < 100000; ++n) {
        std::string name = "Guest" + std::to_string(n);
        if (account_where("name = " + esc(name))) continue;   // taken (a guest, or someone's real name)
        if (!exec("INSERT INTO accounts (name, is_guest) VALUES (" + esc(name) + ", 1)")) return std::nullopt;
        return account_where("id = " + std::to_string(mysql_insert_id(db_)));
    }
    return std::nullopt;
}

void Db::delete_account(uint32_t id) {
    exec("DELETE FROM accounts WHERE id = " + std::to_string(id));
}

int Db::delete_guests() {
    if (!ensure() || !exec("DELETE FROM accounts WHERE is_guest = 1")) return 0;
    return static_cast<int>(mysql_affected_rows(db_));
}

// ---------------------------------------------------------------------------
// Login tickets
// ---------------------------------------------------------------------------
static std::optional<std::string> random_hex(size_t bytes) {
    std::ifstream f("/dev/urandom", std::ios::binary);
    std::string raw(bytes, '\0');
    if (!f.read(raw.data(), static_cast<std::streamsize>(bytes))) return std::nullopt;
    static const char d[] = "0123456789abcdef";
    std::string out;
    for (unsigned char ch : raw) {
        out += d[ch >> 4];
        out += d[ch & 15];
    }
    return out;
}

std::optional<std::string> Db::issue_ticket(const std::string& name, int ttl, const std::string& issuer) {
    auto t = random_hex(16);   // 128 bits
    if (!t || !ensure()) return std::nullopt;
    if (!exec("INSERT INTO login_tickets (ticket, account_name, issuer, expires_at) VALUES (" + esc(*t) + ", " +
              esc(name) + ", " + esc(issuer) + ", NOW() + INTERVAL " + std::to_string(ttl) + " SECOND)"))
        return std::nullopt;
    return t;
}

std::optional<std::string> Db::redeem_ticket(const std::string& ticket) {
    if (ticket.empty() || ticket.size() > 64 || !ensure()) return std::nullopt;
    // the UPDATE is the check: only one login can flip used_at
    if (!exec("UPDATE login_tickets SET used_at = NOW() WHERE ticket = " + esc(ticket) +
              " AND used_at IS NULL AND expires_at > NOW()") ||
        mysql_affected_rows(db_) != 1)
        return std::nullopt;
    auto rows = query("SELECT account_name FROM login_tickets WHERE ticket = " + esc(ticket));
    if (rows.empty() || !rows[0][0]) return std::nullopt;
    return rows[0][0];
}

int Db::purge_tickets() {
    if (!ensure() || !exec("DELETE FROM login_tickets WHERE expires_at < NOW() - INTERVAL 1 DAY")) return 0;
    return static_cast<int>(mysql_affected_rows(db_));
}

void Db::touch_login(uint32_t id) {
    exec("UPDATE accounts SET last_login = NOW() WHERE id = " + std::to_string(id));
}

PropEntries Db::properties(uint32_t id) {
    PropEntries out;
    for (auto& r : query("SELECT prop_key, value FROM account_properties WHERE account_id = " + std::to_string(id))) {
        const std::string& v = r[1].value_or("");
        out[to_i32(r[0])] = Bytes(v.begin(), v.end());
    }
    return out;
}

void Db::set_properties(uint32_t id, const PropEntries& entries) {
    if (entries.empty()) return;
    std::string sql = "REPLACE INTO account_properties (account_id, prop_key, value) VALUES ";
    bool first = true;
    for (auto& [k, v] : entries) {
        if (!first) sql += ", ";
        first = false;
        sql += "(" + std::to_string(id) + ", " + std::to_string(k) + ", " + hex(v.data(), v.size()) + ")";
    }
    exec(sql);
}

void Db::delete_property(uint32_t id, int32_t key) {
    exec("DELETE FROM account_properties WHERE account_id = " + std::to_string(id) +
         " AND prop_key = " + std::to_string(key));
}

std::vector<std::pair<std::string, Bytes>> Db::decks(uint32_t id) {
    std::vector<std::pair<std::string, Bytes>> out;
    for (auto& r : query("SELECT deck_id, data FROM decks WHERE account_id = " + std::to_string(id) +
                         " ORDER BY deck_id")) {
        const std::string& v = r[1].value_or("");
        out.emplace_back(r[0].value_or(""), Bytes(v.begin(), v.end()));
    }
    return out;
}

void Db::save_deck(uint32_t id, const std::string& deck_id, const Bytes& data, std::optional<int32_t> format) {
    if (!ensure()) return;
    exec("REPLACE INTO decks (account_id, deck_id, data, format) VALUES (" + std::to_string(id) + ", " +
         esc(deck_id) + ", " + hex(data.data(), data.size()) + ", " +
         (format ? std::to_string(*format) : std::string("NULL")) + ")");
}

bool Db::delete_deck(uint32_t id, const std::string& deck_id) {
    if (!ensure() || !exec("DELETE FROM decks WHERE account_id = " + std::to_string(id) + " AND deck_id = " + esc(deck_id)))
        return false;
    return mysql_affected_rows(db_) > 0;
}

std::vector<CollectionChange> Db::collection_changes(uint32_t id) {
    std::vector<CollectionChange> out;
    for (auto& r : query("SELECT change_type, archetype, sub_id, serial FROM collection_changes WHERE account_id = " +
                         std::to_string(id) + " ORDER BY seq"))
        out.push_back({to_i32(r[0]), {to_i32(r[1]), to_i32(r[2]), to_i32(r[3])}});
    return out;
}

int Db::count_added(uint32_t id, int32_t archetype) {
    auto rows = query("SELECT COUNT(*) FROM collection_changes WHERE change_type = 1 AND account_id = " +
                      std::to_string(id) + " AND archetype = " + std::to_string(archetype));
    return rows.empty() ? 0 : to_i32(rows[0][0]);
}

int Db::scenario_reward_count() {
    if (!ensure()) return 0;
    auto rows = query("SELECT COUNT(DISTINCT script) FROM scenario_rewards");
    return rows.empty() ? 0 : to_i32(rows[0][0]);
}

std::vector<RewardOption> Db::scenario_rewards(const std::string& script) {
    std::vector<RewardOption> out;
    if (!ensure()) return out;
    for (auto& r : query("SELECT card, archetypes, title FROM scenario_rewards WHERE script = " + esc(script) +
                         " ORDER BY opt")) {
        RewardOption o;
        o.card = to_i32(r[0]);
        std::string a = r[1].value_or("");
        for (size_t p = 0; p < a.size();) {
            size_t c = a.find(',', p);
            if (c == std::string::npos) c = a.size();
            if (c > p) o.archetypes.push_back(static_cast<int32_t>(std::stol(a.substr(p, c - p))));
            p = c + 1;
        }
        o.title = r[2].value_or("");
        out.push_back(std::move(o));
    }
    return out;
}

bool Db::reward_granted(uint32_t id, const std::string& key) {
    if (!ensure()) return false;
    return !query("SELECT 1 FROM rewards_granted WHERE account_id = " + std::to_string(id) +
                  " AND reward_key = " + esc(key)).empty();
}

bool Db::grant_reward(uint32_t id, const std::string& key, const Instance& inst, const std::string& source) {
    if (!ensure()) return false;
    std::string ids = std::to_string(id), a = std::to_string(inst.archetype), sub = std::to_string(inst.sub),
                serial = std::to_string(inst.serial);
    if (!exec("START TRANSACTION")) return false;
    bool ok = exec("INSERT INTO rewards_granted VALUES (" + ids + ", " + esc(key) + ", " + a + ", " + sub + ", " +
                   serial + ")") &&
              exec("INSERT INTO collection_changes (account_id, change_type, archetype, sub_id, serial, source) "
                   "VALUES (" + ids + ", 1, " + a + ", " + sub + ", " + serial + ", " + esc(source) + ")");
    exec(ok ? "COMMIT" : "ROLLBACK");
    return ok;
}

std::map<int32_t, int> Db::added_counts(uint32_t id) {
    std::map<int32_t, int> out;
    for (auto& r : query("SELECT archetype, COUNT(*) FROM collection_changes WHERE change_type = 1 AND account_id = " +
                         std::to_string(id) + " GROUP BY archetype"))
        out[to_i32(r[0])] = to_i32(r[1]);
    return out;
}

bool Db::change_collection(uint32_t id, const std::vector<Instance>& removed, const std::vector<Instance>& added,
                           const std::string& source) {
    if (removed.empty() && added.empty()) return true;
    if (!ensure()) return false;
    std::string ids = std::to_string(id), src = esc(source), sql;
    auto row = [&](int type, const Instance& i) {
        if (!sql.empty()) sql += ", ";
        sql += "(" + ids + ", " + std::to_string(type) + ", " + std::to_string(i.archetype) + ", " +
               std::to_string(i.sub) + ", " + std::to_string(i.serial) + ", " + src + ")";
    };
    for (auto& i : removed) row(2, i);
    for (auto& i : added) row(1, i);
    if (!exec("START TRANSACTION")) return false;
    bool ok = exec("INSERT INTO collection_changes (account_id, change_type, archetype, sub_id, serial, source) VALUES " + sql);
    exec(ok ? "COMMIT" : "ROLLBACK");
    return ok;
}

std::optional<Product> Db::product(int32_t archetype) {
    if (!ensure()) return std::nullopt;
    auto rows = query("SELECT archetype, name, set_no, kind FROM products WHERE archetype = " + std::to_string(archetype));
    if (rows.empty()) return std::nullopt;
    return Product{to_i32(rows[0][0]), rows[0][1].value_or(""), to_i32(rows[0][2]), rows[0][3].value_or("")};
}

std::vector<int32_t> Db::booster_pool(int32_t set_no, int32_t rarity) {
    std::vector<int32_t> out;
    if (!ensure()) return out;
    for (auto& r : query("SELECT card FROM booster_pool WHERE set_no = " + std::to_string(set_no) +
                         " AND rarity = " + std::to_string(rarity) + " ORDER BY card"))
        out.push_back(to_i32(r[0]));
    return out;
}

int Db::product_count() {
    if (!ensure()) return 0;
    auto rows = query("SELECT COUNT(*) FROM products WHERE kind <> 'unknown'");
    return rows.empty() ? 0 : to_i32(rows[0][0]);
}

}  // namespace lon
