#include "server.h"

#include <algorithm>
#include <cctype>
#include <ctime>
#include <fstream>
#include <iterator>

#include "json.h"
#include "log.h"
#include "messages.h"

namespace lon {

// ---------------------------------------------------------------------------
// Constants (see NOTES.md for where each comes from)
// ---------------------------------------------------------------------------
// Lobby IDs are names to the client (EQLobbyTranslator): 2 Casual Games,
// 3 Trade, 5 Tournaments, 9 Tunare, 10 Karana, ...  Lobby type 1 = plain.
static constexpr int MAIN_LOBBY = 2;
static const int LOBBIES[] = {MAIN_LOBBY, 3, 5, 9, 10};
static constexpr int PLAIN_LOBBY_TYPE = 1;

// Account property 0xfc5 (ValueData string list) = feature flags.
// "RegisteredUser" = a paying account (needed to enter tournament queues);
// the Show* flags list the one-off event scenarios.
static constexpr int FEATURE_FLAGS_KEY = 0xfc5;
static const char* const ACCOUNT_FLAGS[] = {"RegisteredUser"};
// Guests get "ConventionGuest" instead: the client then refuses trades with
// them (WATradeManager 0x104bce62) and, lacking RegisteredUser, tournament entry.
static const char* const GUEST_FLAGS[] = {"ConventionGuest"};
static const char* const SCENARIO_FLAGS[] = {
    "ShowHoliday", "ShowLivingLegacy", "ShowHalloween", "ShowFrostfell", "ShowShadowOdyssey",
    "ShowRingOfScale", "ShowMasterBrewer", "ShowMasterOfMischief", "ShowBewareOfOgres",
    "ShowHeartsAFlutter", "ShowMechamaticGuardian", "ShowFanFaire2009", "ShowBigGameHunting",
    "ShowSpiderQueen", "ShowSporaliMindMeld", "ShowBrains", "ShowKaggyKrup", "ShowTimeToSleigh",
    "ShowGiantProblems", "ShowUnderfoot", "ShowSpreadTheWord", "ShowEverlastingBrew",
    "ShowBristlebanesDay", "ShowTheNightShift", "ShowFallOfErudin", "ShowOwlbearNuisance",
    "ShowGrowzzatQueen", "ShowBootsOfZorash", "ShowTrollTroubles", "ShowHauntedMansion",
    "ShowFippysRevenge", "ShowTheGiftgiversDilemma", "ShowAnarchsRisen",
    "ShowANecklaceForErollisi", "ShowBoneMarrowBrew", "ShowSleightOfHand", "ShowVenomLord",
};

// The starter decks every account has (client data/decks/<name>.eqd).
static const char* const STARTER_DECKS[] = {"FighterStarter", "MageStarter", "PriestStarter", "ScoutStarter"};

static constexpr size_t SYNC_CHUNK = 2000;   // instances per SendInstances

// ---------------------------------------------------------------------------
// Setup and dispatch
// ---------------------------------------------------------------------------
void Server::attach() {
    net_.on_open = [this](Conn& c) { on_open(c); };
    net_.on_close = [this](Conn& c) { on_close(c); };
    net_.on_message = [this](Conn& c, const Bytes& p) { on_message(c, p); };
    net_.on_raw = [this](Conn& c, const Bytes& d) { on_control(c, d); };
    net_.on_tick = [this] { on_tick(); };
    lobby_ids_.insert(std::begin(LOBBIES), std::end(LOBBIES));
    if (int n = db_.scenario_reward_count())
        log("scenario rewards: " + std::to_string(n) + " scenarios with reward cards");
    else
        log("scenario rewards: table empty, run server/tools/gen_gamedata.py (wins will pay nothing)");
    if (int n = db_.product_count())
        log("products: " + std::to_string(n) + " openable");
    else
        log("products: table empty, run server/tools/gen_gamedata.py (products won't open)");
    handlers_ = {
        {cls::GatewayCommand_GetConnectionServer, &Server::h_get_connection_server},
        {cls::LoginCommand_SendPassword, &Server::h_send_password},
        {cls::LoginCommand_SendSessionID, &Server::h_send_session_id},
        {cls::LoginCommand_GuestLogin, &Server::h_guest_login},
        {cls::NetworkCommand_Ping, &Server::h_ping},
        {cls::LobbyCommand_SendText, &Server::h_send_text},
        {cls::LobbyCommand_ChangeStatus, &Server::h_change_status},
        {cls::LobbyCommand_Join, &Server::h_join},
        {cls::LobbyCommand_Leave, &Server::h_leave},
        {cls::AccountCommand_SetPreferences, &Server::h_set_preferences},
        {cls::AccountCommand_RecordSinglePlayerGame, &Server::h_record_sp_game},
        {cls::AccountCommand_SetCampaignStatus, &Server::h_set_campaign_status},
        {cls::SynchronizationCommand_ProcessBulkFulfillment, &Server::h_process_bulk_fulfillment},
        {cls::DeckCommand_AddOnlineDeck, &Server::h_add_online_deck},
        {cls::DeckCommand_DeleteOnlineDeck, &Server::h_delete_online_deck},
        {cls::SynchronizationCommand_Update, &Server::h_sync_update},
        {cls::SynchronizationCommand_Complete, &Server::h_sync_complete},
        {cls::LobbyCommand_AddGroups, &Server::h_add_groups},
        {cls::MatchCommand_SetReady, &Server::h_set_ready},
        {cls::MatchCommand_SelectDeck, &Server::h_select_deck},
        {cls::GameCommand_ReadyForStartOfGame, &Server::h_ready_for_start},
        {cls::LobbyCommand_Concede, &Server::h_lobby_concede},
    };
    load_tourney_queues();
}

static const char* tag(const Conn& c, const Config& cfg) {
    return c.kind == cfg.gateway_port ? "[gateway]" : c.kind == cfg.control_port ? "[control]" : "[main]";
}

void Server::on_open(Conn& c) {
    if (c.kind != cfg_.control_port) sessions_[c.id].conn = c.id;
    log(std::string(tag(c, cfg_)) + " connection " + std::to_string(c.id) + " from " + c.peer);
}

void Server::on_close(Conn& c) {
    if (c.kind == cfg_.control_port) {
        launchers_.erase(c.id);
        control_buf_.erase(c.id);
        log("[control] launcher gone");
        return;
    }
    auto it = sessions_.find(c.id);
    if (it == sessions_.end()) return;
    log(std::string(tag(c, cfg_)) + " connection " + std::to_string(c.id) + " closed" +
        (it->second.account ? " (" + it->second.user + ")" : ""));
    if (it->second.account) drop_account(it->second);
    sessions_.erase(it);
    remove_empty_matches();
}

void Server::on_message(Conn& c, const Bytes& payload) {
    Session& s = sessions_[c.id];
    // Client -> main server messages carry a 12-byte routing prefix (three
    // big-endian u32s; the third is the game ID for game commands).
    size_t off = (c.kind == cfg_.main_port) ? 12 : 0;
    if (payload.size() < off + 1) {
        log(std::string(tag(c, cfg_)) + " short message, ignored");
        return;
    }
    route_game_ = 0;
    if (off) route_game_ = uint32_t(payload[8]) << 24 | uint32_t(payload[9]) << 16 | uint32_t(payload[10]) << 8 | payload[11];
    Reader r(payload.data() + off, payload.size() - off);
    int cid = peek_class(payload.data() + off, payload.size() - off);
    std::string who = s.account ? s.user : "conn " + std::to_string(c.id);
    log(std::string(tag(c, cfg_)) + " <- " + class_name(cid) + " (" + std::to_string(cid) + "), " +
        std::to_string(payload.size() - off) + " bytes, " + who);
    if (log_hexdumps()) log(hexdump(payload.data() + off, payload.size() - off));
    auto h = handlers_.find(cid);
    if (h == handlers_.end()) {
        // In-game commands the server only passes on (the rules engine runs
        // in every client and in the game server).
        if (s.account && off && class_name(cid).find("GameCommand") != std::string::npos) {
            try {
                relay_game(s, r, route_game_);
            } catch (const WireError& e) {
                log(std::string("    can't decode: ") + e.what());
            }
            return;
        }
        log("    (no handler)");
        return;
    }
    // Only the gateway request and logins are allowed before a login.
    bool pre_login = cid == cls::GatewayCommand_GetConnectionServer || cid == cls::LoginCommand_SendPassword ||
                     cid == cls::LoginCommand_SendSessionID || cid == cls::LoginCommand_GuestLogin ||
                     cid == cls::NetworkCommand_Ping;
    if (!s.account && !pre_login) {
        log("    not logged in, ignored");
        return;
    }
    try {
        (this->*h->second)(s, r);
    } catch (const WireError& e) {
        log(std::string("    can't decode: ") + e.what());
    }
    remove_empty_matches();
}

void Server::send(Session& s, const Bytes& frame) {
    if (Conn* c = net_.find(s.conn)) {
        net_.send(*c, frame);
        if (log_hexdumps()) {
            log("    -> " + class_name(peek_class(frame.data() + 4, frame.size() - 4)) + ", " +
                std::to_string(frame.size() - 4) + " bytes to " + s.user);
            log(hexdump(frame.data() + 4, frame.size() - 4));
        }
    }
}

void Server::broadcast(const std::vector<Bytes>& frames, uint64_t except_conn) {
    int n = 0;
    for (auto& [conn, s] : sessions_) {
        if (!s.account || conn == except_conn) continue;
        for (auto& f : frames) send(s, f);
        ++n;
    }
    std::string names;
    for (auto& f : frames) names += (names.empty() ? "" : ", ") + class_name(peek_class(f.data() + 4, f.size() - 4));
    log("    sent " + names + " to " + std::to_string(n) + " client(s)");
}

Session* Server::session_of(uint32_t account) {
    auto it = online_.find(account);
    if (it == online_.end()) return nullptr;
    auto s = sessions_.find(it->second);
    return s == sessions_.end() ? nullptr : &s->second;
}

void Server::send_to(uint32_t account, const Bytes& frame) {
    if (Session* s = session_of(account)) send(*s, frame);
}

void Server::send_to(const std::vector<uint32_t>& accounts, const Bytes& frame) {
    for (uint32_t a : accounts) send_to(a, frame);
}

std::string Server::name_of(uint32_t account) {
    if (Session* s = session_of(account)) return s->user;
    auto it = known_names_.find(account);   // gone offline (a disconnect forfeit, a tournament drop)
    return it != known_names_.end() ? it->second : std::to_string(account);
}

static double now_s() {
    timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec / 1e9;
}

void Server::after(double seconds, std::function<void()> fn) { timers_.emplace_back(now_s() + seconds, std::move(fn)); }

void Server::on_tick() {
    double t = now_s();
    std::vector<std::function<void()>> due;
    for (auto it = timers_.begin(); it != timers_.end();)
        if (it->first <= t) {
            due.push_back(std::move(it->second));
            it = timers_.erase(it);
        } else {
            ++it;
        }
    for (auto& fn : due) fn();
    sweep_games();
}

// A client's command, re-framed unchanged (minus the routing prefix).
Bytes reframe(const Reader& r) {
    Writer w;
    w.raw(r.data(), r.pos + r.left());
    return w.frame();
}

// ---------------------------------------------------------------------------
// Message builders
// ---------------------------------------------------------------------------
// Lobby (103), written as v1: 5 nullable objects (null), 5 empty lists,
// parentID, groupID (registry key), lobby type.
static void lobby_object(Writer& w, int group, int parent = 0, int type = PLAIN_LOBBY_TYPE) {
    w.header(cls::Lobby, 1);
    for (int k = 0; k < 5; ++k) w.i(1);
    for (int k = 0; k < 5; ++k) w.i(0);
    w.i(parent).i(group).i(type);
}

static void empty_property_set(Writer& w) { w.i(0).header(cls::PropertySet, 1).i(0); }

// LobbyCommand_Join v4: accountID, groupID, role, password, list (v3),
// accountName, PropertySet, gender (v4).
Bytes join_frame(uint32_t account, int group, int role, const std::string& name, int gender) {
    Writer w;
    w.headers(cls::LobbyCommand_Join, 4, 3);
    w.i(account).i(group).i(role).s("").i(0).s(name);
    empty_property_set(w);
    w.i(gender);
    return w.frame();
}

Bytes leave_frame(uint32_t account, int group) {
    Writer w;
    w.headers(cls::LobbyCommand_Leave, 3, 3);
    w.i(account).i(group).s("").i(0).i(0);
    return w.frame();
}

// ChangeLobbyDisplay: the client switches to that group's screen.
Bytes change_lobby_display(uint32_t account, int group) {
    Writer w;
    w.headers(cls::LobbyCommand_ChangeLobbyDisplay, 1, 3);
    w.i(account).i(group);
    return w.frame();
}

// LobbyCommand_GameServiceError (138, 3 headers): accountID, groupID, type,
// explanation (not shown).  The group must exist on the client (assert).
Bytes game_service_error(uint32_t account, int group, int type, const std::string& why) {
    Writer w;
    w.headers(cls::LobbyCommand_GameServiceError, 1, 3);
    w.i(static_cast<int32_t>(account)).i(group).i(type).s(why);
    return w.frame();
}

Bytes Server::account_property_set(uint32_t account) {
    PropEntries e = db_.properties(account);
    std::vector<std::string> flags;
    if (guests_.count(account)) flags.assign(std::begin(GUEST_FLAGS), std::end(GUEST_FLAGS));
    else flags.assign(std::begin(ACCOUNT_FLAGS), std::end(ACCOUNT_FLAGS));
    if (cfg_.events) flags.insert(flags.end(), std::begin(SCENARIO_FLAGS), std::end(SCENARIO_FLAGS));
    Writer v;
    write_value_strs(v, flags);
    e[FEATURE_FLAGS_KEY] = v.buf;
    return build_property_set(e);
}

// AccountCommand_IntroduceAccount (2 headers): accountID, name, PropertySet
// (must not be null: the client asserts), gender.
Bytes Server::introduce_account(uint32_t account, const std::string& name, int gender) {
    Writer w;
    w.headers(cls::AccountCommand_IntroduceAccount, 1, 2);
    w.i(account).s(name).i(0).raw(account_property_set(account)).i(gender);
    return w.frame();
}

// ---------------------------------------------------------------------------
// Gateway: GetConnectionServer (3 headers): sessionID, username, host, port,
// success, error.  We answer with our main server's address.
// ---------------------------------------------------------------------------
void Server::h_get_connection_server(Session& s, Reader& r) {
    r.headers(3);
    std::string session = r.s(), user = r.s();
    r.s();
    log("    GetConnectionServer session=" + session + " user=" + user);
    if (!session.empty() && !user.empty()) gateway_users_[session] = user;
    Writer w;
    w.headers(cls::GatewayCommand_GetConnectionServer, 1, 3);
    w.s(session).s(user).s(cfg_.public_host).i(cfg_.main_port).b(true).i(0);
    send(s, w.frame());
}

// ---------------------------------------------------------------------------
// Login.  SendPassword (v7): username, plaintext password, ...
// SendSessionID: sessionID, ... (no username: the gateway request had it).
// Reply LoginCommand_Results, sent as v5: succeeded, explanation, accountID,
// flag, serverID, sessionID (v6+ adds an account-restrictions blob).
// ---------------------------------------------------------------------------
// LoginCommand_Results explanation = a WAMessageFactory code: 0 "An unknown
// error has occurred.", 1 "Authentication Failure. Please verify the entered
// login information is correct." (both seen live).
static constexpr int LOGIN_UNKNOWN_ERROR = 0;
static constexpr int LOGIN_BAD_CREDENTIALS = 1;

static bool is_guest_name(const std::string& n) {
    std::string l;
    for (unsigned char ch : n) l += static_cast<char>(tolower(ch));
    return l == "guest";
}

static bool valid_name(const std::string& n) {
    if (n.empty() || n.size() > 32) return false;
    for (unsigned char ch : n)
        if (!isalnum(ch) && ch != '_' && ch != '-') return false;
    return true;
}

void Server::h_send_password(Session& s, Reader& r) {
    int version = r.headers(3);
    std::string user = r.s(), password = r.s();
    log("    SendPassword v" + std::to_string(version) + " user=" + user);
    if (is_guest_name(user) && cfg_.guest) return guest_login(s);
    if (!valid_name(user)) return login_fail(s, "bad name");
    auto a = db_.account_by_name(user);
    if (a && a->guest) return login_fail(s, "that's a guest account", LOGIN_BAD_CREDENTIALS);
    if (!a) {
        if (!cfg_.auto_create) return login_fail(s, "no such account", LOGIN_BAD_CREDENTIALS);
        a = db_.create_account(user, &password);
        if (!a) return login_fail(s, "can't create account");
        log("    created account " + std::to_string(a->id) + " for " + user);
    } else if (!a->has_password) {
        db_.set_password(a->id, password);   // first password login sets it
        log("    password set for " + user);
    } else if (!db_.check_password(a->id, password)) {
        return login_fail(s, "wrong password", LOGIN_BAD_CREDENTIALS);
    }
    login_ok(s, *a);
}

void Server::h_send_session_id(Session& s, Reader& r) {
    int version = r.headers(3);
    std::string session = r.s();
    std::string gw_user;   // the name the gateway request carried (display only)
    if (auto it = gateway_users_.find(session); it != gateway_users_.end()) gw_user = it->second;
    std::string user;
    if (cfg_.tickets) {
        // One-time ticket (login_tickets): it names the account; the
        // client's --username= is only what it showed the gateway.
        log("    SendSessionID v" + std::to_string(version) + " ticket " + session.substr(0, 8) + "... user=" + gw_user);
        if (is_guest_name(session) || session == "s-guest") {
            if (cfg_.guest) return guest_login(s);
        }
        auto name = db_.redeem_ticket(session);
        if (!name) return login_fail(s, "unknown, used or expired ticket", LOGIN_BAD_CREDENTIALS);
        user = *name;
        if (!gw_user.empty() && gw_user != user) log("    (ticket is for " + user + ", not " + gw_user + ")");
    } else {
        // LON_TICKETS=0: any session ID is accepted, as in fake_server.py.
        user = !gw_user.empty() ? gw_user : session.rfind("s-", 0) == 0 ? session.substr(2) : session;
        log("    SendSessionID v" + std::to_string(version) + " session=" + session + " -> user=" + user);
    }
    if (is_guest_name(user) && cfg_.guest) return guest_login(s);
    if (!valid_name(user)) return login_fail(s, "bad name");
    auto a = db_.account_by_name(user);
    if (a && a->guest) return login_fail(s, "that's a guest account", LOGIN_BAD_CREDENTIALS);
    if (!a) {
        if (!cfg_.auto_create) return login_fail(s, "no such account", LOGIN_BAD_CREDENTIALS);
        a = db_.create_account(user, nullptr);
        if (!a) return login_fail(s, "can't create account");
        log("    created account " + std::to_string(a->id) + " for " + user);
    }
    login_ok(s, *a);
}

// Guest login: the name "guest" (password dialog, any password, or session ID
// "guest" / "s-guest") gets a fresh temporary account GuestN with the
// ConventionGuest flag; it's deleted when the connection closes.  The client
// has its own LoginCommand_GuestLogin (323: LoginCommand base, a map, v1 a
// string; "Guest Login Challenge") but nothing in it ever sends one; if one
// arrives it's treated the same.
void Server::guest_login(Session& s) {
    if (!cfg_.guest) return login_fail(s, "guest logins are off (LON_GUEST=0)", LOGIN_BAD_CREDENTIALS);
    auto a = db_.create_guest();
    if (!a) return login_fail(s, "can't create a guest account");
    guests_.insert(a->id);
    log("    guest login: temporary account " + std::to_string(a->id) + " " + a->name);
    login_ok(s, *a);
}

void Server::h_guest_login(Session& s, Reader&) {
    log("    LoginCommand_GuestLogin");
    guest_login(s);
}

void Server::login_fail(Session& s, const std::string& why, int explanation) {   // see LOGIN_*
    log("    login failed: " + why + " (explanation " + std::to_string(explanation) + ")");
    Writer w;
    w.headers(cls::LoginCommand_Results, 5, 3);
    w.b(false).i(explanation).i(0).i(0).i(1).s("");
    send(s, w.frame());
}

void Server::login_ok(Session& s, const Account& a) {
    if (Session* old = session_of(a.id); old && old != &s) {
        log("    " + a.name + " was already logged in: dropping the old connection");
        uint64_t conn = old->conn;
        drop_account(*old);
        old->account = 0;
        if (Conn* c = net_.find(conn)) net_.close_after_flush(*c);
    }
    s.account = a.id;
    s.user = a.name;
    known_names_[a.id] = a.name;
    s.gender = a.gender;
    s.sync_pos = -1;
    online_[a.id] = s.conn;
    db_.touch_login(a.id);
    Writer w;
    w.headers(cls::LoginCommand_Results, 5, 3);
    w.b(true).i(0).i(static_cast<int32_t>(a.id)).i(0).i(1).s("session-" + std::to_string(a.id));
    send(s, w.frame());
    log("    logged in: " + a.name + " = account " + std::to_string(a.id));
    send(s, online_decks(s));
    // Collection sync: Start (83, v3): instance count, modID, accountID, 0.
    // The client compares with its cached copy and answers Complete or Update.
    int mod_id = 0;
    size_t n = user_collection(a.id, &mod_id).size();
    Writer st;
    st.headers(cls::SynchronizationCommand_Start, 3, 3);
    st.i(static_cast<int32_t>(n)).i(mod_id).i(static_cast<int32_t>(a.id)).i(0);
    send(s, st.frame());
    enter_lobby(s);
    tourney_reconnect(s);   // back into its tournament (tourney.cpp)
    resume_game(s);         // back into a game it lost the connection to (games.cpp)
}

// ---------------------------------------------------------------------------
// Lobby
// ---------------------------------------------------------------------------
void Server::enter_lobby(Session& s) {
    // Game servers (gameserver*) are hidden from the players: nobody is told
    // they came, they're no lobby member (so no Leave when they go), and they
    // aren't in anyone's user list.  Players never need their account: the
    // game server's moves reach them tagged, through this server.
    bool hidden = is_gameserver_name(s.user);
    // The others see this account appear and join the main lobby.
    if (!hidden)
        broadcast({introduce_account(s.account, s.user, s.gender), join_frame(s.account, MAIN_LOBBY, 0, s.user)}, s.conn);
    // The new client gets itself, the lobbies, everyone online, the members,
    // then its own join + the lobby screen.
    send(s, introduce_account(s.account, s.user, s.gender));
    Writer w;
    w.headers(cls::LobbyCommand_AddGroups, 1, 3);
    w.i(static_cast<int32_t>(s.account)).i(static_cast<int32_t>(std::size(LOBBIES) + tq_.size()));
    for (int g : LOBBIES) lobby_object(w, g);
    tourney_queue_groups(w);   // tournament queues (type 5 under lobby 5)
    send(s, w.frame());
    for (auto& [group, frame] : match_frames_) send(s, frame);   // open matches
    send_match_states(s);
    for (auto& [conn, other] : sessions_)
        if (other.account && other.account != s.account && !is_gameserver_name(other.user))
            send(s, introduce_account(other.account, other.user, other.gender));
    for (auto& [group, members] : members_)
        for (auto& m : members)
            if (Session* o = session_of(m.account)) send(s, join_frame(m.account, group, m.role, o->user));
    if (!hidden) add_member(MAIN_LOBBY, s.account, 0);
    else gameserver_logged_in(s);
    send(s, join_frame(s.account, MAIN_LOBBY, 0, s.user));
    send(s, change_lobby_display(s.account, MAIN_LOBBY));
}

// NetworkCommand_Ping (1 header): a "spoof" int.  Echo it: receiving one
// resets the client's no-traffic timeout.
void Server::h_ping(Session& s, Reader& r) {
    r.header();
    int32_t spoof = r.i();
    Writer w;
    w.header(cls::NetworkCommand_Ping, 1).i(spoof);
    send(s, w.frame());
}

// LobbyCommand_SendText (v4): accountID, groupID, targetUserID, disposition,
// text, ...  The client shows a line only once the server sends it back, so
// it's relayed unchanged; disposition 0 = private, to the target only (the
// match dialog qFatal()s on a private line meant for someone else).
void Server::h_send_text(Session& s, Reader& r) {
    Reader body = r;
    r.headers(3);
    uint32_t account = r.u();
    int32_t group = r.i(), target = r.i(), disposition = r.i();
    std::string text = r.s();
    log("    SendText " + s.user + " group=" + std::to_string(group) + " disposition=" + std::to_string(disposition) +
        " text=" + text);
    if (account != s.account) return log("    sender is account " + std::to_string(account) + ", not " + s.user + ": dropped");
    Bytes frame = reframe(body);
    if (disposition == 0) {
        if (Session* t = session_of(static_cast<uint32_t>(target))) {
            send(*t, frame);
            log("    delivered privately to " + t->user);
        } else {
            log("    private message to unknown account, dropped");
        }
        return;
    }
    broadcast({frame});
}

// LobbyCommand_ChangeStatus: accountID, status (2 on entering/leaving the
// lobby screen).  Others update their user list from it.
void Server::h_change_status(Session& s, Reader& r) {
    Reader body = r;
    r.headers(3);
    uint32_t account = r.u();
    int32_t status = r.i();
    log("    ChangeStatus " + s.user + " status=" + std::to_string(status));
    if (account != s.account) return log("    not the sender's account, dropped");
    broadcast({reframe(body)});
}

// LobbyCommand_Join from the client (e.g. Casual Games on the Home screen):
// v4 accountID, groupID, role, password, list (v3), ...  Answer: our Join
// (name filled in) to everyone + ChangeLobbyDisplay to the joiner.
void Server::h_join(Session& s, Reader& r) {
    int version = r.headers(3);
    uint32_t account = r.u();
    int32_t group = r.i(), role = r.i();
    std::string password = r.s();
    std::vector<int32_t> choice;   // v3: a tournament queue's entry fee pick (archetypes)
    if (version >= 3)
        for (uint32_t n = r.u(); n; --n) choice.push_back(r.i());
    log("    Join v" + std::to_string(version) + " " + s.user + " group=" + std::to_string(group) +
        " role=" + std::to_string(role) + (choice.empty() ? "" : " list=" + std::to_string(choice.size()) + " item(s)"));
    if (account != s.account) return log("    not the sender's account, ignored");
    if (tq_.count(group)) return tourney_join(s, group, role, choice);
    if (group == 5) tourney_back_in_lobby(s.account);   // the Tournaments lobby
    if (!lobby_ids_.count(group)) return log("    unknown group, ignored");
    if (join_refused(s, group, role, password)) return;   // full, password, in a tournament (games.cpp)
    if (role == 3 && observe_game(s, group)) return;   // Observe on a running game (games.cpp)
    if (is_gameserver_name(s.user)) {   // hidden from the players (enter_lobby): only it sees its join
        send(s, join_frame(s.account, group, role, s.user));
        if (!match_frames_.count(group)) send(s, change_lobby_display(s.account, group));
        return;
    }
    bool lobby = !match_frames_.count(group);
    if (lobby && !is_member(group, s.account)) resend_lobby(s, group);   // back from another screen
    add_member(group, s.account, role);
    broadcast({join_frame(s.account, group, role, s.user)});
    if (!lobby) return;   // the Join itself opens the match dialog
    send(s, change_lobby_display(s.account, group));
}

// A client that left a lobby (Home, Tournaments, ...) forgot its members and
// matches: going back showed an empty lobby (no matches, only itself in the
// user list).  At login it gets everything (enter_lobby); a later Join gets
// that lobby's members, and its matches with their members and states.
void Server::resend_lobby(Session& s, int lobby) {
    int n = 0;
    for (auto& m : members_[lobby])
        if (Session* o = session_of(m.account); o && m.account != s.account) {
            send(s, join_frame(m.account, lobby, m.role, o->user));
            ++n;
        }
    int matches = 0;
    for (auto& [group, frame] : match_frames_) {
        auto p = match_parent_.find(group);
        if (p == match_parent_.end() || p->second != lobby) continue;
        send(s, frame);
        ++matches;
        for (auto& m : members_[group])
            if (Session* o = session_of(m.account)) send(s, join_frame(m.account, group, m.role, o->user));
    }
    if (matches) send_match_states(s);
    log("    back in lobby " + std::to_string(lobby) + ": sent " + std::to_string(n) + " member(s), " +
        std::to_string(matches) + " match(es)");
}

// LobbyCommand_Leave: accountID, groupID.
void Server::h_leave(Session& s, Reader& r) {
    Reader body = r;
    r.headers(3);
    uint32_t account = r.u();
    int32_t group = r.i();
    log("    Leave " + s.user + " group=" + std::to_string(group));
    if (account != s.account) return log("    not the sender's account, ignored");
    if (tourney_keeps_member(group, s.account)) return log("    (tournament " + std::to_string(group) + " still running: kept as a member)");
    // The match dialog's close sends Leave twice; the second can come after
    // the match was removed, and the others don't know that group any more.
    if (!is_member(group, s.account)) return log("    not a member, not relayed");
    stop_observing(s.account, group);
    remove_member(group, s.account);
    broadcast({reframe(body)});
}

// A client disconnected (or logged in again elsewhere): out of every group,
// the others are told.
// A running game is lost (conceded for them); a game server's games are aborted.
void Server::drop_account(Session& s) {
    if (gameservers_.count(s.account) || gs_games_.count(s.account)) gameserver_gone(s.account);
    else {
        if (!lose_player(s.account)) forfeit_game(s.account, "disconnect");   // a game-server game keeps the seat for a while
        tourney_disconnect(s.account);   // a tournament keeps the player for a while
    }
    for (auto& [id, g] : games_) g.observers.erase(s.account);   // an observer's connection went
    // only now: the messages above name the account (name_of)
    if (auto it = online_.find(s.account); it != online_.end() && it->second == s.conn) online_.erase(it);
    std::vector<Bytes> frames;
    for (auto& [group, members] : members_)
        if (is_member(group, s.account)) frames.push_back(leave_frame(s.account, group));
    for (auto& [group, members] : std::map<int, std::vector<Member>>(members_)) remove_member(group, s.account);
    if (!frames.empty()) broadcast(frames, s.conn);
    if (guests_.erase(s.account)) {
        db_.delete_account(s.account);   // its decks and collection changes go with it
        log("    guest " + s.user + " gone: account " + std::to_string(s.account) + " deleted");
    }
}

void Server::add_member(int group, uint32_t account, int role) {
    auto& v = members_[group];
    for (auto& m : v)
        if (m.account == account) {
            m.role = role;
            return;
        }
    v.push_back({account, role});
}

bool Server::is_member(int group, uint32_t account) {
    auto it = members_.find(group);
    if (it == members_.end()) return false;
    for (auto& m : it->second)
        if (m.account == account) return true;
    return false;
}

void Server::remove_member(int group, uint32_t account) {
    auto it = members_.find(group);
    if (it == members_.end()) return;
    auto& v = it->second;
    for (auto m = v.begin(); m != v.end(); ++m)
        if (m->account == account) {
            v.erase(m);
            break;
        }
    if (auto r = ready_.find(group); r != ready_.end()) r->second.erase(account);
    // an empty match goes away, but only after this message's own frames
    // (e.g. the Leave) are out: see remove_empty_matches
    if (match_frames_.count(group) && v.empty() && !tourneys_.count(group)) empty_matches_.insert(group);
}

// LobbyCommand_RemoveGroups (95, v1, 3 headers): accountID (0), list of
// groupIDs.  Execute (0x10148040) looks each group up and posts UI event 4,
// which takes the tile off the lobby's match list.  Sent when a match's last
// member leaves (match dialog closed, or both players left the game's end
// screen); running tournaments keep their group.  Called after each
// message / disconnect so the clients never get a Leave for a group they
// already removed.
void Server::remove_empty_matches() {
    std::vector<int32_t> gone;
    for (int group : empty_matches_) {
        auto m = members_.find(group);
        if (m != members_.end() && !m->second.empty()) continue;   // someone joined again
        if (!match_frames_.erase(group)) continue;
        members_.erase(group);
        match_props_.erase(group);
        match_parent_.erase(group);
        match_decks_.erase(group);
        ready_.erase(group);
        lobby_ids_.erase(group);
        gone.push_back(group);
    }
    empty_matches_.clear();
    if (gone.empty()) return;
    Writer w;
    w.headers(cls::LobbyCommand_RemoveGroups, 1, 3);
    w.i(0).i(static_cast<int32_t>(gone.size()));
    for (int32_t g : gone) w.i(g);
    broadcast({w.frame()});
    std::vector<uint32_t> ids(gone.begin(), gone.end());
    log("    match(es) " + list_str(ids) + " empty: RemoveGroups to everyone");
}

// ---------------------------------------------------------------------------
// Account properties.  AccountCommand_SetPreferences (2 headers): accountID,
// nullable PropertySet holding only the keys that changed; merged per key.
// ---------------------------------------------------------------------------
void Server::h_set_preferences(Session& s, Reader& r) {
    r.headers(2);
    r.u();
    if (r.i() != 0) return log("    SetPreferences: null PropertySet, ignored");
    PropEntries update = read_property_entries(r);
    update.erase(FEATURE_FLAGS_KEY);   // the server adds these at login
    db_.set_properties(s.account, update);
    std::string keys;
    for (auto& [k, v] : update) keys += " " + std::to_string(k);
    log("    SetPreferences: " + s.user + " changed" + keys);
}

// AccountCommand_RecordSinglePlayerGame: accountID, activity (1 begin, 2 end),
// type (1 tutorial, 2 scenario, 3 skirmish), result (1 win, 2 loss), turns,
// game id, script.  A scenario win is followed by SetCampaignStatus, which
// grants the reward, so remember the script (before any "-suffix").
void Server::h_record_sp_game(Session& s, Reader& r) {
    r.headers(2);
    r.u();
    int32_t activity = r.i(), type = r.i(), result = r.i(), turns = r.i(), uid = r.i();
    std::string script = r.s();
    log("    single-player game " + std::to_string(uid) + ": " + s.user + (activity == 1 ? " begin " : " end ") +
        (type == 1 ? "tutorial" : type == 2 ? "scenario" : type == 3 ? "skirmish" : std::to_string(type)) + " " +
        script + " result " + std::to_string(result) + " turns " + std::to_string(turns));
    s.won_scenario = (activity == 2 && type == 2 && result == 1) ? script.substr(0, script.find('-')) : "";
}

// AccountCommand_SetCampaignStatus (2 headers; its execute is a no-op):
// accountID, campaign progress key, status (scenarios won), difficulty
// (1 Easy, 2 Medium, 3 Hard), CustomInt (the avatar archetype code, 70001..),
// string ("open"/"standard").  Sent after a scenario win, then SetPreferences
// with the new progress, which is what unlocks the next scenario.  The client
// applies "a Hard win also earns Medium and Easy" itself: it sends this for
// 3, then 2, then 1.  Each one grants that difficulty's reward card.
void Server::h_set_campaign_status(Session& s, Reader& r) {
    r.headers(2);
    r.u();
    int32_t campaign = r.i(), status = r.i(), difficulty = r.i(), custom = r.i();
    std::string fmt = r.s();
    log("    campaign status: " + s.user + " campaign " + std::to_string(campaign) + " status " +
        std::to_string(status) + " difficulty " + std::to_string(difficulty) + " custom " + std::to_string(custom) +
        " '" + fmt + "'");
    if (s.won_scenario.empty()) return;   // kept for the lower-difficulty repeats
    auto added = grant_scenario_reward(s, s.won_scenario, difficulty, custom);
    if (!added.empty()) deliver(s, added, "Scenario Reward");
}

// ---------------------------------------------------------------------------
// Scenario reward cards.  Which card: scenario_rewards (from campaign.dat by
// server/tools/gen_gamedata.py), the option for the avatar's archetype, else
// the first.  One grant per (scenario, archetype, difficulty), key
// "Script/archetype/difficulty" as in fake_server.py; Hard gives the foil
// printing (ID + 300000).  Serials of added instances start above 1000 (the
// base collection uses 1..16).
// ---------------------------------------------------------------------------
std::vector<Instance> Server::grant_scenario_reward(Session& s, const std::string& script, int difficulty,
                                                    int archetype) {
    auto opts = db_.scenario_rewards(script);
    if (opts.empty()) {
        log("    rewards: none for scenario '" + script + "'");
        return {};
    }
    const RewardOption* pick = &opts[0];
    for (auto& o : opts)
        if (std::find(o.archetypes.begin(), o.archetypes.end(), archetype) != o.archetypes.end()) {
            pick = &o;
            break;
        }
    std::string key = script + "/" + std::to_string(archetype) + "/" + std::to_string(difficulty);
    std::string head = "    rewards: " + s.user + " won '" + script + "' (" + pick->title + ") difficulty " +
                       std::to_string(difficulty) + " archetype " + std::to_string(archetype) + ": ";
    if (db_.reward_granted(s.account, key)) {
        log(head + "already granted");
        return {};
    }
    int32_t aid = difficulty >= 3 ? pick->card + FOIL_OFFSET : pick->card;
    Instance inst{aid, 0, REWARD_SERIAL_BASE + db_.count_added(s.account, aid) + 1};
    if (!db_.grant_reward(s.account, key, inst, "scenario " + script)) {
        log(head + "database error, nothing granted");
        return {};
    }
    log(head + "new (" + std::to_string(inst.archetype) + ", " + std::to_string(inst.sub) + ", " +
        std::to_string(inst.serial) + ")");
    return {inst};
}

// Deliver instances already added to the account's collection:
//   SynchronizationCommand_StartDelivery (141, v6, 3 headers): count, the new
//   collection mod ID (the client stores it at Complete; it must match the
//   next login's Start), bool, deliveryID, transactionID, source string,
//   sourceID, sourceID2, list of InstanceID, list of non-tradable ones;
//   then SynchronizationCommand_Complete (deliveryID) saves the collection
//   and closes "Please wait while your product is delivered".  The client
//   shows a Delivery dialog listing the cards.  Needs the collection synced.
void Server::deliver(Session& s, const std::vector<Instance>& instances, const std::string& source) {
    int mod_id = 0;
    user_collection(s.account, &mod_id);
    int32_t d = ++next_delivery_, n = static_cast<int32_t>(instances.size());
    Writer w;
    w.headers(cls::SynchronizationCommand_StartDelivery, 6, 3);
    w.i(n).i(mod_id).b(false).i(d).i(d).s(source).i(0).i(0).i(n);
    for (auto& in : instances) w.header(cls::InstanceID, 1).i(in.archetype).i(in.sub).i(in.serial);
    w.i(0);
    send(s, w.frame());
    Writer c;
    c.headers(cls::SynchronizationCommand_Complete, 2, 3);
    c.i(d);
    send(s, c.frame());
    log("    delivery " + std::to_string(d) + " (" + source + "): " + std::to_string(n) + " instance(s), mod ID " +
        std::to_string(mod_id));
}

// ---------------------------------------------------------------------------
// Decks.  DeckCommand_PopulateOnlineDeckData (3 headers): count, then count x
// (int 0 + serialized EQDeck).  Sent at login: the starters, then the
// account's saved decks (a saved deck with a starter's DeckID replaces it).
// ---------------------------------------------------------------------------
static bool read_file(const std::string& path, Bytes& out) {
    std::ifstream f(path, std::ios::binary);
    if (!f) return false;
    out.assign(std::istreambuf_iterator<char>(f), {});
    return true;
}

// The starter .eqd files leave the four Deck strings empty, and the client's
// DeckDB drops a deck without an ID: fill in DeckID and Name.
static Bytes starter_deck(const std::string& dir, const std::string& name) {
    Bytes data;
    if (!read_file(dir + "/data/decks/" + name + ".eqd", data)) {
        log("can't read starter deck " + name);
        return {};
    }
    Reader r(data);
    r.headers(2);   // EQDeck, Deck
    size_t start = r.pos;
    std::string first = r.s();
    for (int k = 0; k < 3; ++k) r.s();
    if (!first.empty()) return data;
    std::string title;   // FighterStarter -> Fighter Starter
    for (size_t k = 0; k < name.size(); ++k) {
        if (k && isupper(static_cast<unsigned char>(name[k])) && islower(static_cast<unsigned char>(name[k - 1]))) title += ' ';
        title += name[k];
    }
    Writer w;
    w.raw(data.data(), start).s(name).s("").s(title).s("").raw(data.data() + r.pos, data.size() - r.pos);
    return w.buf;
}

Bytes Server::online_decks(Session& s) {
    std::vector<std::pair<std::string, Bytes>> decks;
    for (const char* n : STARTER_DECKS) {
        Bytes d = starter_deck(cfg_.client_dir, n);
        if (!d.empty()) decks.emplace_back(n, std::move(d));
    }
    for (auto& [id, data] : db_.decks(s.account)) {
        bool replaced = false;
        for (auto& d : decks)
            if (d.first == id) d.second = data, replaced = true;
        if (!replaced) decks.emplace_back(id, data);
    }
    Writer w;
    w.headers(cls::DeckCommand_PopulateOnlineDeckData, 1, 3);
    w.i(static_cast<int32_t>(decks.size()));
    std::string names;
    for (auto& [id, data] : decks) {
        w.i(0).raw(data);
        names += (names.empty() ? "" : ", ") + id;
    }
    log("    online decks for " + s.user + ": " + names);
    return w.frame();
}

// DeckCommand_AddOnlineDeck (Deck Builder "Save Deck"): byte count, that
// many bytes = nullable EQDeck (int 0 + deck; DeckID first), then a format
// int (70001 = Standard).  The client updates its own list; no reply.
void Server::h_add_online_deck(Session& s, Reader& r) {
    r.headers(3);
    uint32_t n = r.u();
    Bytes blob = r.take(n);
    std::optional<int32_t> format;
    if (r.left()) format = r.i();
    Reader d(blob);
    if (d.i() != 0) return log("    AddOnlineDeck: null deck, ignored");
    Bytes deck(blob.begin() + d.pos, blob.end());
    d.headers(2);
    std::string deck_id = d.s();
    if (deck_id.empty()) return log("    AddOnlineDeck: empty DeckID, ignored");
    db_.save_deck(s.account, deck_id, deck, format);
    log("    saved deck '" + deck_id + "' for " + s.user + " (" + std::to_string(deck.size()) + " bytes)");
}

// DeckCommand_DeleteOnlineDeck: DeckID.
void Server::h_delete_online_deck(Session& s, Reader& r) {
    r.headers(3);
    std::string deck_id = r.s();
    bool ok = db_.delete_deck(s.account, deck_id);
    log("    DeleteOnlineDeck '" + deck_id + "' for " + s.user + (ok ? ": deleted" : ": not a saved deck"));
}

// ---------------------------------------------------------------------------
// Collection sync (all SynchronizationCommand_* have 3 headers).  The client
// pulls with Update; we answer StartInstances, then SendInstances chunks,
// then Complete.  See NOTES.md "Decks and collection".
// ---------------------------------------------------------------------------
// data/collections/default.cln: CollectionData (51, v3): 3 strings, map
// count, then (key, CollectionItem (52, v7): archetype, int, int, two
// InstanceID lists).  It holds every card x16 (900001 x100); every account
// gets it capped at `copies` per card (lists over 16 keep all).
const std::vector<Instance>& Server::base_collection() {
    if (!base_collection_.empty()) return base_collection_;
    Bytes data;
    if (!read_file(cfg_.client_dir + "/data/collections/default.cln", data)) {
        log("can't read default.cln: empty base collection");
        return base_collection_;
    }
    Reader r(data);
    r.header();
    for (int k = 0; k < 3; ++k) r.s();
    for (uint32_t n = r.u(); n; --n) {
        r.u();
        r.header();
        r.u(), r.u(), r.u();
        for (int list = 0; list < 2; ++list) {
            uint32_t count = r.u();
            for (uint32_t k = 0; k < count; ++k) {
                r.header();
                Instance in{r.i(), r.i(), r.i()};
                if (list == 0 && (count > 16 || k < static_cast<uint32_t>(cfg_.copies))) base_collection_.push_back(in);
            }
        }
    }
    log("base collection: " + std::to_string(base_collection_.size()) + " instances");
    return base_collection_;
}

// Base collection + the account's added instances, minus removed ones.  The
// modification ID (the client resyncs when it differs from its cached one)
// is 1 + the number of changes.
std::vector<Instance> Server::user_collection(uint32_t account, int* mod_id) {
    auto changes = db_.collection_changes(account);
    std::vector<Instance> out = base_collection();
    std::vector<Instance> removed;
    for (auto& c : changes) (c.type == 1 ? out : removed).push_back(c.inst);
    if (!removed.empty()) {
        std::vector<Instance> kept;
        kept.reserve(out.size());
        for (auto& i : out) {
            bool gone = false;
            for (auto& x : removed) gone |= x == i;
            if (!gone) kept.push_back(i);
        }
        out.swap(kept);
    }
    if (mod_id) *mod_id = 1 + static_cast<int>(changes.size());
    return out;
}

// The client answers Start with Complete when its cached collection is
// current: nothing to send.
void Server::h_sync_complete(Session& s, Reader&) {
    s.sync_pos = -2;
    log("    sync: client's collection is current");
}

void Server::h_sync_update(Session& s, Reader&) {
    if (s.sync_pos == -2) return;
    int mod_id = 0;
    auto coll = user_collection(s.account, &mod_id);
    int32_t total = static_cast<int32_t>(coll.size());
    Writer w;
    if (s.sync_pos == -1) {
        // StartInstances (84, v2): accountID, type (1 online), count, modID
        s.sync_pos = 0;
        w.headers(cls::SynchronizationCommand_StartInstances, 2, 3);
        w.i(static_cast<int32_t>(s.account)).i(1).i(total).i(mod_id);
        log("    sync: StartInstances, " + std::to_string(total) + " instances");
    } else if (s.sync_pos < total) {
        // SendInstances (85, v2): base archetype (unused), count, list of
        // InstanceID (350, v1), list of non-tradable ones, deliveryID
        size_t from = static_cast<size_t>(s.sync_pos), to = std::min(coll.size(), from + SYNC_CHUNK);
        int32_t n = static_cast<int32_t>(to - from);
        w.headers(cls::SynchronizationCommand_SendInstances, 2, 3);
        w.i(0).i(n).i(n);
        for (size_t k = from; k < to; ++k)
            w.header(cls::InstanceID, 1).i(coll[k].archetype).i(coll[k].sub).i(coll[k].serial);
        w.i(0).i(1);
        s.sync_pos = static_cast<long>(to);
    } else {
        // Complete (86, v2): deliveryID
        s.sync_pos = -2;
        w.headers(cls::SynchronizationCommand_Complete, 2, 3);
        w.i(1);
        log("    sync: Complete");
    }
    send(s, w.frame());
}

}  // namespace lon
