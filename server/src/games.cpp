// Matches and games: match creation and the match dialog, deck choice,
// launch + setup, the in-game command relay (authority client or game
// server), disconnect forfeits, the game server pool and the launcher
// control port.  Ported from tools/fake_server.py; see NOTES.md "Creating a
// match", "Starting a game", "The authority client", "The game server",
// "Several games in one game server", "Game server launcher", "Disconnects".
#include <algorithm>
#include <cstdlib>
#include <ctime>
#include <fstream>
#include <iterator>
#include <map>

#include "json.h"
#include "log.h"
#include "messages.h"
#include "server.h"

namespace lon {

// Seats without a chosen deck (the Practice format: "a randomly chosen
// Fighter or Mage starter deck").
static const char* const SEAT_DECKS[] = {"FighterStarter", "MageStarter"};
static constexpr int MATCH_CREATOR_ROLE = 1;
// The game server's local player: no seat (players are 1..n), and not 0,
// which means "every player" to Game::sendTo.
static constexpr int GAMESERVER_PLAYER = 99;
static constexpr int GAME_VERSION = 0x6D1;   // must equal the client's
// The authority client / game server tag their server-half commands: the
// GameCommand int64 (after playerID, gameID) = target player + this mark.
static constexpr uint32_t AUTHORITY_MARK = 0x4C4F4E;

static Bytes set_match_state_frame(uint32_t account, int group, int state);
static Bytes set_observer_mode_frame(int player, int game, bool mode, uint32_t account);
// Observer player on game servers (the host adds it to every game).
static constexpr int SPECTATOR_PLAYER = 3;
static constexpr int OBSERVER_ROLE = 3;

static double now_s() {
    timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec / 1e9;
}

static bool read_file(const std::string& path, Bytes& out) {
    std::ifstream f(path, std::ios::binary);
    if (!f) return false;
    out.assign(std::istreambuf_iterator<char>(f), {});
    return true;
}

// ---------------------------------------------------------------------------
// Message builders
// ---------------------------------------------------------------------------
// GameCommand-derived messages: one header per level, each with the version
// that level is read at (own level first); GameCommand v2 adds an int64
// (two ints) and an empty map.
static void game_cmd(Writer& w, int cid, int own_version, int player, int game) {
    w.header(cid, own_version).header(cid, 2).header(cid, 1);
    w.i(player).i(game).i(0).i(0).i(0);
}

// GameCommand_ConcedeGame (own level v3: + int, 0 = this game only).
static Bytes concede_frame(int player, int game, int all_games = 0) {
    Writer w;
    game_cmd(w, cls::GameCommand_ConcedeGame, 3, player, game);
    w.i(all_games);
    return w.frame();
}

// GameCommand_EndGame to a client: forceEndGame, "The administrator has
// ended this game!" (skipped if the game is already over).
static Bytes end_game_frame(int game, int player = 0) {
    Writer w;
    game_cmd(w, cls::GameCommand_EndGame, 3, player, game);
    w.i(0);
    return w.frame();
}

// GameCommand_SelectDeckForPlayer (58, v2): playerID (whose deck), gameID,
// DeckID, nullable EQDeck.
static Bytes select_deck_frame(int player, int game, const std::string& deck_id, const Bytes& deck) {
    Writer w;
    w.headers(cls::GameCommand_SelectDeckForPlayer, 2, 3);
    w.i(player).i(game).i(0).i(0).i(0).s(deck_id).i(0).raw(deck);
    return w.frame();
}

// EQMatchCommand_LaunchGame (70008, 5 headers): accountID, groupID.  Makes the
// client create an EQGame (the plain MatchCommand_LaunchGame makes a base
// CTP::Game).
Bytes launch_game_frame(uint32_t account, int group) {
    Writer w;
    w.headers(cls::EQMatchCommand_LaunchGame, 1, 5);
    w.i(static_cast<int32_t>(account)).i(group);
    return w.frame();
}

static int32_t prop_int(const PropEntries& p, int key, int32_t def) {
    auto it = p.find(key);
    if (it == p.end()) return def;
    try {
        Reader r(it->second);
        r.header();
        int type = r.i();
        r.i();
        if (type == VT_BOOL || type == VT_INT) return r.i();
    } catch (const WireError&) {
    }
    return def;
}

static std::string prop_str(const PropEntries& p, int key) {
    auto it = p.find(key);
    if (it == p.end()) return "";
    try {
        Reader r(it->second);
        r.header();
        int type = r.i();
        r.i();
        if (type == VT_STR) return r.s();
    } catch (const WireError&) {
    }
    return "";
}

// EQGameCommand_SetupGame (70007, v12), 4 headers each with the version its
// level is read at: EQSetupGame 12, SetupGame 10, GameCommand 1, Command 1.
//   GameCommand: playerID (the client's local player), gameID.
//   SetupGame: gameID, GameServerID, ServerID, PlayerCount, PlayerOrderData
//     (player IDs), OrderedAccountIDs, GameVersion, MatchID, Duration,
//     GameType (4007), PlayType (4009), ExtraFormatFlag, GameNum, map,
//     MatchStructure (4010), int.
//   EQSetupGame: int (read first), playerID -> position (seat within its
//     team; 1v1 = 1), playerID -> team.
Bytes setup_game_frame(int player, int game, const std::vector<uint32_t>& players, const PropEntries& props) {
    int n = static_cast<int>(players.size());
    Writer w;
    w.header(cls::EQGameCommand_SetupGame, 12).header(cls::EQGameCommand_SetupGame, 10);
    w.header(cls::EQGameCommand_SetupGame, 1).header(cls::EQGameCommand_SetupGame, 1);
    w.i(player).i(game);
    w.i(game).i(1).i(1).i(n);
    w.i(n);
    for (int k = 0; k < n; ++k) w.i(k + 1);
    w.i(n);
    for (uint32_t a : players) w.i(static_cast<int32_t>(a));
    w.i(GAME_VERSION).i(game).i(0);
    w.i(prop_int(props, 4007, 1)).i(prop_int(props, 4009, 0)).i(0).i(1);
    w.i(0).i(prop_int(props, 4010, 1));
    w.i(0);
    w.i(0);
    w.i(n);
    for (int k = 0; k < n; ++k) w.i(k + 1).i(1);
    w.i(n);
    for (int k = 0; k < n; ++k) w.i(k + 1).i(k + 1);
    return w.frame();
}

// Skips one command's headers (as many as it has class levels: they all
// carry the same class ID).
static void skip_headers(Reader& r) {
    int first = r.i();
    r.i();
    for (;;) {
        size_t pos = r.pos;
        if (r.left() == 0 || r.i() != first) {
            r.pos = pos;
            return;
        }
        r.i();
    }
}

// gameID of a GameCommand, or 0.
static int cmd_game_id(const Reader& in) {
    try {
        Reader r = in;
        r.pos = 0;
        skip_headers(r);
        r.i();
        return r.i();
    } catch (const WireError&) {
        return 0;
    }
}

// Target player ID of a tagged GameCommand, or 0.
static int authority_target(const Reader& in) {
    try {
        Reader r = in;
        r.pos = 0;
        skip_headers(r);
        r.i(), r.i();   // playerID, gameID
        uint32_t lo = r.u(), hi = r.u();
        if (hi == AUTHORITY_MARK) return static_cast<int>(lo);
        if (lo == AUTHORITY_MARK) return static_cast<int>(hi);
    } catch (const WireError&) {
    }
    return 0;
}

// Cards in a serialized EQDeck (2 headers, 4 strings, an int, then
// (archetype, instance) pairs), for the log; -1 if it doesn't parse.
static int deck_cards(const Bytes& deck) {
    try {
        Reader r(deck);
        r.headers(2);
        for (int k = 0; k < 4; ++k) r.s();
        r.i();
        return r.i();
    } catch (const WireError&) {
        return -1;
    }
}

std::string list_str(const std::vector<uint32_t>& v) {
    std::string out = "[";
    for (size_t k = 0; k < v.size(); ++k) out += (k ? ", " : "") + std::to_string(v[k]);
    return out + "]";
}

// A fresh group / game ID: not a lobby, queue, match, tournament or game
// (live or still remembered).
int Server::new_id() {
    for (;;) {
        if (++next_id_ <= 100) next_id_ = 101;   // after a wrap
        int id = next_id_;
        if (!lobby_ids_.count(id) && !tq_.count(id) && !tourneys_.count(id) && !tgames_.count(id) &&
            !games_.count(id) && !members_.count(id) && !match_frames_.count(id))
            return id;
    }
}

// ---------------------------------------------------------------------------
// Match creation.  LobbyCommand_AddGroups from the client (e.g. Practice Game
// PLAY NOW!) carries one Match (104, v3: Lobby fields, then a nullable EQDeck
// = the creator's deck, then 3 ints) with group 0.  The server picks the ID,
// patches it into the message and broadcasts it, then puts the creator in
// the match (a Join of the local player into a match opens the match dialog).
// Match properties (first nullable object, a PropertySet): 4006 title, 4007
// GameType, 4008 NumberPlayers, 4009 PlayFormat, 4010 MatchStructure, 4012
// Observers, 4013 password, 4014 BuddiesOnly, 4016 deck, 4017 guild.
// ---------------------------------------------------------------------------
void Server::h_add_groups(Session& s, Reader& r) {
    r.headers(3);
    uint32_t account = r.u();
    uint32_t count = r.u();
    if (account != s.account) return log("    not the sender's account, ignored");
    if (count != 1) return log("    AddGroups with " + std::to_string(count) + " groups, not handled");
    auto [cid, version] = r.header();
    r.header();
    PropEntries props;
    for (int k = 0; k < 5; ++k) {
        if (r.i() == 1) continue;   // null
        int ocid = peek_class(r.data() + r.pos, r.left());
        if (ocid != cls::PropertySet) throw WireError("nullable object of class " + std::to_string(ocid));
        PropEntries e = read_property_entries(r);
        if (k == 0) props = std::move(e);
    }
    for (int k = 0; k < 5; ++k)
        if (r.u() != 0) throw WireError("non-empty Lobby list");
    int32_t parent = r.i();
    size_t group_start = r.pos;
    r.i();
    size_t group_end = r.pos;
    int32_t type = r.i();
    int gid = new_id();
    log("    AddGroups (create) " + s.user + " class=" + std::to_string(cid) + " v" + std::to_string(version) +
        " parent=" + std::to_string(parent) + " type=" + std::to_string(type) + " title=" + prop_str(props, 4006) +
        " -> group " + std::to_string(gid));
    lobby_ids_.insert(gid);
    match_props_[gid] = props;
    match_parent_[gid] = parent;
    size_t total = r.pos + r.left();
    if (version >= 2 && r.left() && r.i() == 0 && r.left() >= 3) {
        Bytes deck(r.data() + r.pos, r.data() + total - 3);
        const uint8_t* tail = r.data() + total - 3;
        if (tail[0] || tail[1] || tail[2]) log("    creator deck: unexpected trailer, kept anyway");
        std::string deck_id = prop_str(props, 4016);
        log("    deck for " + s.user + " in match " + std::to_string(gid) + ": '" + deck_id + "', " +
            std::to_string(deck_cards(deck)) + " cards");
        match_decks_[gid][s.account] = {deck_id, std::move(deck)};
    }
    Writer w;
    w.raw(r.data(), group_start).i(gid).raw(r.data() + group_end, total - group_end);
    match_frames_[gid] = w.frame();
    broadcast({match_frames_[gid]});
    add_member(gid, s.account, MATCH_CREATOR_ROLE);
    broadcast({join_frame(s.account, gid, MATCH_CREATOR_ROLE, s.user)});
}

// MatchCommand_SetReady (99, 4 headers): accountID, groupID, ready.  Relayed;
// when every member (2+) is ready the game starts.
void Server::h_set_ready(Session& s, Reader& r) {
    Reader body = r;
    r.headers(4);
    uint32_t account = r.u();
    int32_t group = r.i(), ready = r.i();
    log("    SetReady " + s.user + " match=" + std::to_string(group) + " ready=" + std::to_string(ready));
    if (account != s.account || !is_member(group, s.account)) return log("    not a member, ignored");
    ready_[group][s.account] = ready != 0;
    broadcast({reframe(body)});
    auto& members = members_[group];
    bool all = members.size() >= 2;
    for (auto& m : members) all = all && ready_[group][m.account];
    if (all) {
        log("    *** match " + std::to_string(group) + ": all " + std::to_string(members.size()) + " players ready, launching");
        start_game(group);
    }
}

// MatchCommand_SelectDeck (101, v2, 4 headers): accountID, groupID, DeckID,
// bool, nullable EQDeck.  A joiner's deck choice (Join Match dialog).
void Server::h_select_deck(Session& s, Reader& r) {
    int version = r.headers(4);
    uint32_t account = r.u();
    int32_t group = r.i();
    std::string deck_id = r.s();
    int32_t flag = version >= 2 ? r.i() : 0;
    if (account != s.account) return log("    not the sender's account, ignored");
    if (r.i() != 0) return log("    SelectDeck " + s.user + " match " + std::to_string(group) + " '" + deck_id + "': null deck");
    Bytes deck(r.data() + r.pos, r.data() + r.pos + r.left());
    log("    SelectDeck " + s.user + " match=" + std::to_string(group) + " deck='" + deck_id + "' flag=" +
        std::to_string(flag) + ", " + std::to_string(deck_cards(deck)) + " cards");
    match_decks_[group][s.account] = {deck_id, std::move(deck)};
}

// ---------------------------------------------------------------------------
// Starting a game (gameID = the match's groupID)
// ---------------------------------------------------------------------------
void Server::start_game(int group) {
    Game& g = games_[group];
    g = Game();
    g.id = g.group = group;
    for (auto& m : members_[group]) g.players.push_back(m.account);
    g.props = match_props_[group];
    std::vector<uint32_t> players = g.players;
    PropEntries props = g.props;
    auto launch_players = [this, group, players, props] {
        broadcast({launch_game_frame(players[0], group)});
        if (cfg_.match_state_ingame) broadcast({set_match_state_frame(players[0], group, cfg_.match_state_ingame)});
        for (size_t k = 0; k < players.size(); ++k) {
            log("    -> EQGameCommand_SetupGame to " + name_of(players[k]) + " (player " + std::to_string(k + 1) +
                "), game " + std::to_string(group) + ", players " + list_str(players));
            send_to(players[k], setup_game_frame(static_cast<int>(k + 1), group, players, props));
        }
    };
    auto give_up = [this, group] {   // no game server came: the match can be readied again
        if (auto it = games_.find(group); it != games_.end()) it->second.over = true;
        ready_.erase(group);
    };
    launch_with_gameserver(g, launch_players, give_up);
}

// Games go to game servers when any are around (logged in, or a launcher
// keeps some running) or LON_GS_REQUIRED is set; otherwise (development)
// seat 1's client is the authority.
bool Server::gameservers_required() { return !gameservers_.empty() || !launchers_.empty() || cfg_.gs_required; }

void Server::launch_with_gameserver(Game& g, std::function<void()> launch_players, std::function<void()> give_up) {
    if (!gameservers_required()) {
        launch_players();
        return;
    }
    auto free = free_gameservers();
    if (!free.empty()) {
        launch_players();
        gameserver_launch(free[0], g);
        return;
    }
    Bytes all_down = game_service_error(g.players.empty() ? 0 : g.players[0], g.group, GSE_ALL_DOWN);
    if (give_up && gameservers_.empty() && launchers_.empty()) {
        log("    *** game " + std::to_string(g.id) + ": no game servers at all");
        send_to(g.players, all_down);
        give_up();
        return;
    }
    log("    *** game " + std::to_string(g.id) + ": no free game server; queued");
    gs_queue_.push_back({g.id, launch_players, give_up, now_s()});
    if (give_up) {
        int game = g.id;
        after(cfg_.gs_queue_wait, [this, game, all_down] {
            if (!gs_queue_drop(game)) return;
            log("    *** game " + std::to_string(game) + ": no game server in time; dropped");
            auto it = games_.find(game);
            if (it != games_.end()) send_to(it->second.players, all_down);
            if (it != games_.end()) {
                it->second.over = true;
                ready_.erase(it->second.group);
            }
        });
    } else if (gameservers_.empty() && launchers_.empty()) {
        send_to(g.players, all_down);
    }
}

// (DeckID, serialized EQDeck) a seat plays: LON_TEST_DECK<seat> (a file, for
// testing), the player's chosen deck, or the practice starter for the seat.
std::pair<std::string, Bytes> Server::seat_deck(Game& g, int seat, uint32_t account) {
    if (const char* test = getenv(("LON_TEST_DECK" + std::to_string(seat)).c_str()); test && *test) {
        Bytes d;
        if (read_file(test, d)) {
            std::string name = test;
            name = name.substr(name.find_last_of('/') + 1);
            return {name.substr(0, name.rfind('.')), d};
        }
        log(std::string("    can't read LON_TEST_DECK file ") + test);
    }
    if (auto m = match_decks_.find(g.group); m != match_decks_.end())
        if (auto d = m->second.find(account); d != m->second.end()) return d->second;
    std::string name = SEAT_DECKS[(seat - 1) % 2];
    Bytes d;
    if (!read_file(cfg_.client_dir + "/data/decks/" + name + ".eqd", d)) log("    can't read starter deck " + name);
    return {name, d};
}

// GameCommand_ReadyForStartOfGame (117, v2, 3 headers): playerID, gameID.
// Once everyone (players, and the game server if there is one) is ready, the
// decks go to whoever runs the server half of the engine: the game server,
// or the authority client (seat LON_AUTHORITY_SEAT).  It passes them on and
// runs the start of the game (quests, shuffle, opening hands, mulligan).
void Server::h_ready_for_start(Session& s, Reader& r) {
    r.headers(3);
    int32_t player = r.i(), game = r.i();
    log("    ReadyForStartOfGame " + s.user + " player=" + std::to_string(player) + " game=" + std::to_string(game));
    auto it = games_.find(game);
    if (it == games_.end()) return log("    unknown game");
    Game& g = it->second;
    if (g.decks_sent) return;
    uint32_t gs = 0;
    for (auto& [srv, set] : gs_games_)
        if (set.count(game)) gs = srv;
    if (gs || (!gameservers_.empty() && !gameservers_.count(s.account))) {
        // with game servers, wait for the game's own (it may still be busy)
        g.ready.insert(s.account == gs ? 0 : player);
        if (g.ready.size() < g.players.size() + 1)
            return log("    waiting for " + std::to_string(g.players.size() + 1 - g.ready.size()) + " more (players + game server)");
        if (!gs) return log("    game " + std::to_string(game) + " has no game server yet");
        g.decks_sent = true;
        for (size_t k = 0; k < g.players.size(); ++k) {
            auto [deck_id, deck] = seat_deck(g, static_cast<int>(k + 1), g.players[k]);
            log("    player " + std::to_string(k + 1) + " (" + name_of(g.players[k]) + ") plays '" + deck_id + "'");
            send_to(gs, select_deck_frame(static_cast<int>(k + 1), game, deck_id, deck));
        }
        return log("    sent " + std::to_string(g.players.size()) + " decks to game server " + name_of(gs));
    }
    if (cfg_.authority_seat > 0 && cfg_.authority_seat <= static_cast<int>(g.players.size())) {
        g.ready.insert(player);
        if (g.ready.size() < g.players.size())
            return log("    waiting for " + std::to_string(g.players.size() - g.ready.size()) + " more player(s)");
        g.decks_sent = true;
        uint32_t authority = g.players[cfg_.authority_seat - 1];
        for (size_t k = 0; k < g.players.size(); ++k) {
            auto [deck_id, deck] = seat_deck(g, static_cast<int>(k + 1), g.players[k]);
            log("    player " + std::to_string(k + 1) + " (" + name_of(g.players[k]) + ") plays '" + deck_id + "'");
            send_to(authority, select_deck_frame(static_cast<int>(k + 1), game, deck_id, deck));
        }
        return log("    sent the decks to the authority (seat " + std::to_string(cfg_.authority_seat) +
                   "); it runs the start of the game");
    }
    log("    no authority client (LON_AUTHORITY_SEAT=0): nobody runs the start of the game");
}

// ---------------------------------------------------------------------------
// The in-game relay.  Every client runs the rules engine, so most game
// commands are moves the server only passes on:
//  - from the game server, tagged with a target player: to that player;
//  - to a game with a game server, untagged: to the game server;
//  - from an authority client, tagged: to that player (copies for the
//    authority itself are dropped);
//  - otherwise: to the game's other players.
// GameCommand_EndGame from an authority / game server is its game-over
// report (playerID = the loser) and is consumed, never relayed.
// ---------------------------------------------------------------------------
// A player's move on its way to a rules engine (game server, or the seat-1
// authority), checked against the layout the DLL reads (session 39).  The
// DLL deserializes game commands straight from the connection's byte
// stream, so a command one field short or long desyncs that stream: on a
// game server one truncated CardSelected froze every game it ran.  Fixed
// layouts from the DLL's readers (tools/re/readfn.py): `ints` always, `more`
// more when the class's own header version is >= `gate`.  Classes not listed
// are the server's commands (or containers we can't check: ValueList 320,
// CanPrevent 158): a player has no business sending them.
struct MoveLayout { int ints, gate, more; };
static const std::map<int, MoveLayout>& move_layouts() {
    static const std::map<int, MoveLayout> m = {
        {cls::GameCommand_ActionPlayed, {13, 2, 1}},
        {cls::GameCommand_CardSelected, {4, 2, 1}},
        {cls::GameCommand_ButtonPressed, {1, 2, 2}},
        {cls::GameCommand_ReadyForStartOfGame, {0, 0, 0}},
        {cls::GameCommand_ConcedeGame, {0, 2, 1}},
        {cls::GameCommand_CardPlayed, {4, 0, 0}},
        {cls::GameCommand_BeginCardPlayed, {1, 0, 0}},
        {cls::GameCommand_CardDeSelected, {1, 0, 0}},
        {cls::GameCommand_DragStopped, {1, 0, 0}},
        {cls::GameCommand_FinishMultiaction, {1, 0, 0}},
        {cls::GameCommand_FinishCustomChoice, {1, 2, 1}},
        {cls::GameCommand_ForceEndGetTarget, {1, 0, 0}},
        {cls::GameCommand_PrePass, {0, 0, 0}},
        {cls::GameCommand_PrePassCancel, {0, 0, 0}},
        {cls::GameCommand_OfferDraw, {0, 0, 0}},
        {cls::GameCommand_AcceptDraw, {1, 0, 0}},
        {cls::GameCommand_AcceptAdjournment, {1, 0, 0}},
        {cls::GameCommand_GameOverReached, {0, 0, 0}},
    };
    return m;
}

// Empty = fine, else why the move is dropped.
static std::string check_move(const Reader& in, int seat, int game) {
    try {
        Reader r = in;
        r.pos = 0;
        auto [cid, version] = r.header();
        auto it = move_layouts().find(cid);
        if (it == move_layouts().end()) return "not a player's command";
        for (int k = 0; k < 2; ++k)
            if (r.header().first != cid) return "bad headers";
        int player = r.i(), gid = r.i();
        if (player != seat) return "sent as player " + std::to_string(player) + " from seat " + std::to_string(seat);
        if (game && gid != game) return "for game " + std::to_string(gid);
        r.u(), r.u();   // int64 (the authority's target tag; 0 from a player)
        uint32_t n = r.u();
        if (n > 8) return "map of " + std::to_string(n);
        for (uint32_t k = 0; k < 2 * n; ++k) r.i();
        const MoveLayout& l = it->second;
        int want = l.ints + (version >= l.gate ? l.more : 0);
        for (int k = 0; k < want; ++k) r.i();
        if (r.left()) return std::to_string(r.left()) + " bytes too long";
        return "";
    } catch (const WireError& e) {
        return std::string("short: ") + e.what();
    }
}

void Server::relay_game(Session& s, Reader& r, uint32_t route_game) {
    uint32_t sender = s.account;
    int game = static_cast<int>(route_game);
    if (gameservers_.count(sender) || gs_games_.count(sender)) {
        // a game server runs several games: each command names its own
        if (int id = cmd_game_id(r)) game = id;
    } else if (auto ag = active_game_.find(sender); ag != active_game_.end()) {
        // tournament games are launched on the tournament group, so the
        // route's ID isn't the game's: use the game the sender is playing
        game = ag->second;
    } else if (!games_.count(game) && !members_.count(game)) {
        game = 0;
        for (auto& [id, g] : games_)
            if (std::find(g.players.begin(), g.players.end(), sender) != g.players.end()) game = id;
    }
    std::vector<uint32_t> members;
    Game* g = nullptr;
    if (auto it = games_.find(game); it != games_.end()) {
        g = &it->second;
        members = g->players;
        g->last_move = now_s();
    } else if (auto m = members_.find(game); m != members_.end()) {
        for (auto& x : m->second) members.push_back(x.account);
    }
    int cid = peek_class(r.data(), r.pos + r.left());
    if (cid == cls::GameCommand_EndGame) {
        Reader q = r;
        q.headers(3);
        int32_t loser = q.i();
        log("    EndGame from " + s.user + " (game " + std::to_string(game) + "): player " + std::to_string(loser) + " lost");
        if (g) g->over = true;
        gameserver_done(sender, game);
        tourney_result(game, loser, "game over");
        return;
    }
    int target = authority_target(r);
    uint32_t gs = 0;
    for (auto& [srv, set] : gs_games_)
        if (set.count(game)) gs = srv;
    std::vector<uint32_t> targets;
    if (g && cfg_.check_moves && !(gs && sender == gs)) {
        auto pit = std::find(g->players.begin(), g->players.end(), sender);
        int seat = pit == g->players.end() ? 0 : static_cast<int>(pit - g->players.begin()) + 1;
        // the seat-1 authority of an authority game is the engine itself:
        // its commands (tagged or not) are trusted like a game server's
        if (seat && (gs || seat != 1)) {
            std::string why = target ? "tagged like an engine's command" : check_move(r, seat, game);
            if (!why.empty()) {
                ++g->bad_moves;
                log("    *** bad move from " + s.user + " (seat " + std::to_string(seat) + ", game " +
                    std::to_string(game) + "): " + class_name(cid) + ", " + why + "; dropped (" +
                    std::to_string(g->bad_moves) + " in this game)");
                if (!log_hexdumps()) log(hexdump(r.data(), r.pos + r.left()));
                return;
            }
        }
    }
    if (gs && sender == gs) {
        Bytes frame = reframe(r);
        if (g && target == SPECTATOR_PLAYER) {
            // the public view (observer player 3 on the game server): kept
            // for later observers, passed on to the current ones
            g->spectator_log.push_back(frame);
            for (auto& [acct, ready] : g->observers) targets.push_back(acct);
        } else if (g && target > 0 && target <= static_cast<int>(members.size())) {
            g->seat_log[target].push_back(frame);
            if (!g->lost.count(members[target - 1])) targets.push_back(members[target - 1]);
        } else if (target > 0 && target <= static_cast<int>(members.size())) {
            targets.push_back(members[target - 1]);
        }
        log("    game server -> player " + std::to_string(target) + ": " + class_name(cid));
        send_to(targets, frame);
        if (g) game_end_check(s, r, *g);
        return;
    } else if (gs && g && std::find(members.begin(), members.end(), sender) == members.end()) {
        log("    " + class_name(cid) + " from " + s.user + " (not a player of game " + std::to_string(game) + "): dropped");
        return;
    } else if (gs && !target) {
        targets.push_back(gs);
        if (g) {   // the seat's own moves, for a replay after a reconnect
            auto it = std::find(g->players.begin(), g->players.end(), sender);
            if (it != g->players.end()) g->seat_log[static_cast<int>(it - g->players.begin()) + 1].push_back(reframe(r));
        }
        if (cfg_.gs_relay)
            for (uint32_t a : members)
                if (a != sender) targets.push_back(a);
    } else if (!gs && g && std::find(members.begin(), members.end(), sender) == members.end()) {
        log("    " + class_name(cid) + " from " + s.user + " (not a player of game " + std::to_string(game) + "): dropped");
        return;
    } else if (target == SPECTATOR_PLAYER && g && target > static_cast<int>(members.size())) {
        // the authority's engine serves observer player 3 too (session 38):
        // the public view, kept for later observers, passed to current ones
        Bytes frame = reframe(r);
        g->spectator_log.push_back(frame);
        for (auto& [acct, ready] : g->observers) targets.push_back(acct);
        send_to(targets, frame);
        return;
    } else if (target) {
        if (target <= static_cast<int>(members.size()) && members[target - 1] != sender) targets.push_back(members[target - 1]);
        log("    authority -> player " + std::to_string(target) + ": " + class_name(cid));
    } else {
        for (uint32_t a : members)
            if (a != sender) targets.push_back(a);
    }
    if (g && !gs) {
        // Authority game (session 35): each seat's log = what it was sent +
        // its own moves, in arrival order, for a replay after a reconnect
        // (resume_game); a seat whose player is away gets nothing live.
        Bytes frame = reframe(r);
        auto seat_of = [&](uint32_t a) {
            auto it = std::find(g->players.begin(), g->players.end(), a);
            return it == g->players.end() ? 0 : static_cast<int>(it - g->players.begin()) + 1;
        };
        if (int own = seat_of(sender)) g->seat_log[own].push_back(frame);
        std::vector<uint32_t> live;
        for (uint32_t a : targets) {
            if (int seat = seat_of(a)) g->seat_log[seat].push_back(frame);
            if (!g->lost.count(a)) live.push_back(a);
        }
        targets = std::move(live);
    }
    send_to(targets, reframe(r));
    log("    relayed " + class_name(cid) + " from " + s.user + " to " + list_str(targets) + " (game " + std::to_string(game) + ")");
    if (g) game_end_check(s, r, *g);
}

// GameCommand_ConcedeGame (160): GameCommand base (playerID = who concedes),
// int.  Relayed (the others get the Victory screen); the game is over.
void Server::game_end_check(Session& s, Reader& r, Game& g) {
    int cid = peek_class(r.data(), r.pos + r.left());
    if (cid != cls::GameCommand_ConcedeGame && cid != cls::GameCommand_GameOverReached) return;
    Reader q = r;
    q.pos = 0;
    q.headers(3);
    int32_t player = q.i(), game = q.i();
    log("    game end? " + class_name(cid) + " player=" + std::to_string(player) + " game=" + std::to_string(game));
    if (cid == cls::GameCommand_ConcedeGame) {
        auto it = std::find(g.players.begin(), g.players.end(), s.account);
        int seat = it != g.players.end() ? static_cast<int>(it - g.players.begin()) + 1 : player;
        g.over = true;
        tourney_result(g.id, seat, "concede");
    }
}

// ---------------------------------------------------------------------------
// Disconnects in a running game.  A player's connection drops: the server
// concedes for them (a forged ConcedeGame goes where their moves would have:
// the game server, or the other players, whose authority ends the game).
// A game that never started (no decks yet) is aborted with EndGame instead.
// ---------------------------------------------------------------------------
Game* Server::live_game_of(uint32_t account) {
    for (auto& [id, g] : games_)
        if (!g.over && std::find(g.players.begin(), g.players.end(), account) != g.players.end()) return &g;
    return nullptr;
}

void Server::forfeit_game(uint32_t account, const std::string& how) {
    Game* g = live_game_of(account);
    if (!g) return;
    int game = g->id;
    int seat = static_cast<int>(std::find(g->players.begin(), g->players.end(), account) - g->players.begin()) + 1;
    uint32_t gs = 0;
    for (auto& [srv, set] : gs_games_)
        if (set.count(game)) gs = srv;
    std::vector<uint32_t> others;
    for (uint32_t a : g->players)
        if (a != account) others.push_back(a);
    g->over = true;
    std::string who = name_of(account);
    if (gs_queue_drop(game)) {
        log("    *** game " + std::to_string(game) + ": " + who + " left while it waited for a game server");
    } else if (!g->decks_sent) {
        log("    *** game " + std::to_string(game) + ": " + who + " left before the start; aborted");
        send_to(others, end_game_frame(game));
        if (gs) gameserver_reset(gs, game);
    } else {
        std::vector<uint32_t> targets = gs ? std::vector<uint32_t>{gs} : others;
        log("    *** game " + std::to_string(game) + ": " + who + " (seat " + std::to_string(seat) + ") " + how +
            "; conceding for them -> " + list_str(targets));
        send_to(targets, concede_frame(seat, game));
        // its EndGame should free the game server soon; if not,
        // release_gs_slots gives up on it after LON_GS_FREE_WAIT
    }
    tourney_result(game, seat, how);
}


// ---------------------------------------------------------------------------
// Observers and reconnects (game-server games), by replay.  Every client
// runs the rules engine, so a client that sees the same commands in the same
// order ends up in the same game, with its board built as it goes.
//  - The game server's host adds observer player 3 to every game at the
//    start; its engine then sends player 3 the public view (moves, cards
//    put into play).  The server keeps that stream (spectator_log).
//    Observe (the match tile's eye: LobbyCommand_Join role 3) =
//    LaunchGame, SetupGame with local player 3, SetObserverMode (adds the
//    observer's Player, which the board's layout needs: access violation at
//    0x1028a159 without), the stream so far, then the live stream.
//    Players see enum 29 "%1 begins observing the game.".
//  - Per seat the server keeps what the game server sent that seat and the
//    seat's own moves, in the order the game server got them (seat_log).
//    A player's disconnect keeps the seat for LON_RECONNECT_WAIT seconds
//    (the others get enum 4 "%1 has lost his connection ... (%2 minute(s)
//    remaining)"; a forged GameCommand_LostPlayer gave them an "unknown
//    error" box, so it isn't sent); logging in
//    again: LobbyCommand_SetFlag 1 ("Please wait while you are reconnected
//    to your game."), LaunchGame + SetupGame for the seat, the seat's log,
//    SetFlag 2; the others get enum 28 "%1 has rejoined the game.".  No
//    login in time: forfeit as before.
// The engine also has GameCommand_SendSerializedGame (a zlib copy of the
// whole game; the game server's host can build one, see lonhost.c), but a
// client rebuilt that way gets no card graphics on its board: see NOTES
// "Observers and reconnects (session 27)".
// ---------------------------------------------------------------------------
enum { INFO_LOST_MINUTES = 4, INFO_REJOINED = 28, INFO_OBSERVING = 29 };
enum { FLAG_RECONNECTING = 1, FLAG_RECONNECTED = 2 };

// GameCommand_SetObserverMode (66, v1): GameCommand base, bool mode, accountID.
static Bytes set_observer_mode_frame(int player, int game, bool mode, uint32_t account) {
    Writer w;
    game_cmd(w, cls::GameCommand_SetObserverMode, 1, player, game);
    w.i(mode ? 1 : 0).i(static_cast<int32_t>(account));
    return w.frame();
}

// GameCommand_EndObserverMode (140, v1): GameCommand base, int.  Its
// execute (EQGame slot 30, "Processing Queued DisplayActions") draws what
// the client queued while in observer (catch-up) mode and sets Game+0x178 = 3.
static Bytes end_observer_mode_frame(int player, int game) {
    Writer w;
    game_cmd(w, cls::GameCommand_EndObserverMode, 1, player, game);
    w.i(0);
    return w.frame();
}

// LobbyCommand_SetFlag (364, 3 headers): accountID, flag (1 = the
// "reconnected to your game" wait message, 2 = done).
static Bytes set_flag_frame(uint32_t account, int flag) {
    Writer w;
    w.headers(cls::LobbyCommand_SetFlag, 1, 3);
    w.i(static_cast<int32_t>(account)).i(flag);
    return w.frame();
}

// MatchCommand_SetMatchState (124, 4 headers): accountID, groupID, state.
static Bytes set_match_state_frame(uint32_t account, int group, int state) {
    Writer w;
    w.headers(cls::MatchCommand_SetMatchState, 1, 4);
    w.i(static_cast<int32_t>(account)).i(group).i(state);
    return w.frame();
}

// Join checks the original server made (its texts are in the client's
// message factory, shown as a GameServiceError box: type = code + 1):
// 23 "You didn't specify the correct match password.", 24 "The match is
// full.", 25 "You are in a tournament and may not join or observe matches."
// (21 "You are already in a tournament or tournament queue." in tourney.cpp).
// Returns true when the Join was refused (the error box was sent).
bool Server::join_refused(Session& s, int group, int role, const std::string& password) {
    auto mp = match_props_.find(group);
    if (mp == match_props_.end()) return false;   // not a match (Casual Games etc.)
    if (is_member(group, s.account)) return false;   // the match dialog's own re-joins
    auto refuse = [&](int type, const std::string& why) {
        log("    join refused: " + s.user + " -> match " + std::to_string(group) + ": " + why);
        send(s, game_service_error(s.account, group, type, why));
        return true;
    };
    if (in_tournament(s.account)) return refuse(GSE_IN_TOURNEY, "in a tournament");
    const PropEntries& props = mp->second;
    std::string want = prop_str(props, 4013);
    if (!want.empty() && password != want) return refuse(GSE_BAD_PASSWORD, "wrong match password");
    if (role != OBSERVER_ROLE && !running_game_on(group)) {
        int seats = 0;
        for (const Member& m : members_[group])
            if (m.role != OBSERVER_ROLE) ++seats;
        if (seats >= prop_int(props, 4008, 2)) return refuse(GSE_MATCH_FULL, "match full");
    }
    return false;
}

// A client only knows the accounts that were online when it logged in;
// a game's player who is offline (lost connection) would show as "Player N"
// / "Unknown Account" to someone resuming or observing.  Introduce them.
void Server::introduce_offline_players(Session& s, const Game& g) {
    for (uint32_t a : g.players)
        if (a != s.account && !session_of(a)) send(s, introduce_account(a, name_of(a), 0));
}

Game* Server::running_game_on(int group) {
    for (auto& [id, g] : games_)
        if (g.group == group && !g.over && g.decks_sent && (g.gs || cfg_.authority_seat > 0)) return &g;
    return nullptr;
}

bool Server::observe_game(Session& s, int group) {
    Game* g = running_game_on(group);
    if (!g) return false;
    if (std::find(g->players.begin(), g->players.end(), s.account) != g->players.end()) return false;
    if (g->observers.count(s.account)) {
        log("    " + s.user + " already observes game " + std::to_string(g->id));
        return true;
    }
    if (!prop_int(g->props, 4012, 1)) {
        log("    game " + std::to_string(g->id) + " allows no observers");
        return true;
    }
    g->observers[s.account] = true;
    add_member(group, s.account, OBSERVER_ROLE);
    broadcast({join_frame(s.account, group, OBSERVER_ROLE, s.user)});
    log("    *** " + s.user + " observes game " + std::to_string(g->id) + ": replaying " +
        std::to_string(g->spectator_log.size()) + " command(s)");
    introduce_offline_players(s, *g);
    send(s, launch_game_frame(g->players[0], group));
    send(s, setup_game_frame(SPECTATOR_PLAYER, g->id, g->players, g->props));
    send(s, set_observer_mode_frame(SPECTATOR_PLAYER, g->id, true, s.account));
    for (const Bytes& f : g->spectator_log) send(s, f);
    send(s, end_observer_mode_frame(SPECTATOR_PLAYER, g->id));
    std::vector<uint32_t> others = g->players;
    for (auto& [a, ready] : g->observers)
        if (a != s.account) others.push_back(a);
    send_to(others, info_enum(INFO_OBSERVING, {v_str(s.user)}));
    return true;
}

void Server::stop_observing(uint32_t account, int group) {
    for (auto& [id, g] : games_)
        if (g.group == group && g.observers.erase(account))
            log("    " + name_of(account) + " stops observing game " + std::to_string(g.id));
}

// A game nobody has sent a command in for LON_GAME_IDLE seconds (a stuck
// engine, players gone quiet) is ended for everyone without a result:
// EndGame ("The administrator has ended this game!"), its game server slot
// written off, a tournament game voided.
void Server::abort_game(Game& g, const std::string& why) {
    int game = g.id;
    g.over = true;
    gs_queue_drop(game);
    std::vector<uint32_t> to = g.players;
    for (auto& [a, ready] : g.observers) to.push_back(a);
    log("    *** game " + std::to_string(game) + ": " + why + "; ended for " + list_str(to));
    send_to(to, end_game_frame(game));
    for (auto& [gs, set] : gs_games_)
        if (set.count(game)) {
            gameserver_reset(gs, game);
            break;
        }
    tourney_void(game, why);
}

// A game server must report EndGame for each game it runs.  A game that is
// over here (forfeit, concede, abort) or already forgotten while its game
// server still holds it for LON_GS_FREE_WAIT seconds is written off, so the
// slot isn't kept forever.
void Server::release_gs_slots() {
    double t = now_s();
    std::vector<std::pair<uint32_t, int>> stale;
    for (auto& [gs, set] : gs_games_)
        for (int game : set) {
            auto it = games_.find(game);
            if (it == games_.end() || (it->second.over && it->second.over_since &&
                                       t - it->second.over_since >= cfg_.gs_free_wait))
                stale.emplace_back(gs, game);
        }
    for (auto& [gs, game] : stale) {
        log("    *** game server " + name_of(gs) + " sent no EndGame for game " + std::to_string(game));
        gameserver_reset(gs, game);
    }
}

// A finished game is kept LON_GAME_KEEP seconds (late EndGame / concede
// messages, observers on the end screen), then dropped with its replay logs,
// which otherwise stay in memory for the server's lifetime.
void Server::sweep_games() {
    double t = now_s();
    std::vector<int> idle;   // aborted after the loop (a voided tournament game can start the next round)
    for (auto it = games_.begin(); it != games_.end();) {
        Game& g = it->second;
        if (!g.over) {
            if (!g.last_move) g.last_move = t;
            if (cfg_.game_idle > 0 && t - g.last_move >= cfg_.game_idle) idle.push_back(g.id);
            ++it;
            continue;
        }
        if (!g.over_since) g.over_since = t;
        if (t - g.over_since < cfg_.game_keep) {
            ++it;
            continue;
        }
        size_t frames = g.spectator_log.size(), bytes = 0;
        for (auto& f : g.spectator_log) bytes += f.size();
        for (auto& [seat, v] : g.seat_log) {
            frames += v.size();
            for (auto& f : v) bytes += f.size();
        }
        log("    game " + std::to_string(g.id) + " forgotten: replay logs " + std::to_string(frames) + " frames, " +
            std::to_string(bytes / 1024) + " KB");
        it = games_.erase(it);
    }
    for (int id : idle)
        if (auto it = games_.find(id); it != games_.end() && !it->second.over)
            abort_game(it->second, "no command for " + std::to_string(static_cast<int>(t - it->second.last_move)) + " s");
    release_gs_slots();
}

bool Server::lose_player(uint32_t account) {
    if (cfg_.reconnect_wait <= 0) return false;
    Game* g = live_game_of(account);
    if (!g || !g->decks_sent || g->lost.count(account)) return false;
    int seat = static_cast<int>(std::find(g->players.begin(), g->players.end(), account) - g->players.begin()) + 1;
    // An authority game's engine lives in the authority's client: when that
    // one goes, the game is gone with it (forfeit).  Other seats can return.
    if (!g->gs && seat == cfg_.authority_seat) return false;
    static int serial = 0;
    int mine = ++serial;
    g->lost[account] = mine;
    int game = g->id;
    std::string who = name_of(account);
    int minutes = static_cast<int>((cfg_.reconnect_wait + 59) / 60);
    log("    *** game " + std::to_string(game) + ": " + who + " (seat " + std::to_string(seat) +
        ") lost the connection; seat kept for " + std::to_string(static_cast<int>(cfg_.reconnect_wait)) + " s");
    std::vector<uint32_t> others;
    for (uint32_t a : g->players)
        if (a != account && !g->lost.count(a)) others.push_back(a);
    for (auto& [a, ready] : g->observers) others.push_back(a);
    send_to(others, info_enum(INFO_LOST_MINUTES, {v_str(who), v_str(std::to_string(minutes))}));
    after(cfg_.reconnect_wait, [this, game, account, mine] {
        auto it = games_.find(game);
        if (it == games_.end() || it->second.over) return;
        auto l = it->second.lost.find(account);
        if (l == it->second.lost.end() || l->second != mine) return;
        it->second.lost.erase(l);
        log("    *** game " + std::to_string(game) + ": " + name_of(account) + " did not come back");
        forfeit_game(account, "did not reconnect");
    });
    return true;
}

void Server::resume_game(Session& s) {
    for (auto& [id, g] : games_) {
        if (g.over || !g.lost.count(s.account)) continue;
        int seat = static_cast<int>(std::find(g.players.begin(), g.players.end(), s.account) - g.players.begin()) + 1;
        g.lost.erase(s.account);
        const auto& log_frames = g.seat_log[seat];
        log("    *** " + s.user + " is back: rejoining game " + std::to_string(g.id) + " as player " +
            std::to_string(seat) + ", replaying " + std::to_string(log_frames.size()) + " command(s)");
        send(s, set_flag_frame(s.account, FLAG_RECONNECTING));
        if (lobby_ids_.count(g.group) && !tourneys_.count(g.group)) {   // a tournament group: tourney_reconnect
            int role = seat == 1 ? MATCH_CREATOR_ROLE : 2;
            add_member(g.group, s.account, role);
            broadcast({join_frame(s.account, g.group, role, s.user)});
        }
        introduce_offline_players(s, g);
        send(s, launch_game_frame(g.players[0], g.group));
        send(s, setup_game_frame(seat, g.id, g.players, g.props));
        send(s, set_observer_mode_frame(seat, g.id, true, s.account));   // catch-up: queue the display
        for (const Bytes& f : log_frames) send(s, f);
        send(s, end_observer_mode_frame(seat, g.id));                    // then draw it
        send(s, set_flag_frame(s.account, FLAG_RECONNECTED));
        std::vector<uint32_t> others;
        for (uint32_t x : g.players)
            if (x != s.account) others.push_back(x);
        for (auto& [a, ready] : g.observers) others.push_back(a);
        send_to(others, info_enum(INFO_REJOINED, {v_str(s.user)}));
        return;
    }
}

void Server::send_match_states(Session& s) {
    if (!cfg_.match_state_ingame) return;
    for (auto& [id, g] : games_)
        if (!g.over && !g.players.empty() && match_frames_.count(g.group))
            send(s, set_match_state_frame(g.players[0], g.group, cfg_.match_state_ingame));
}

// ---------------------------------------------------------------------------
// Game servers: LoNHost --gameserver instances logged in as gameserver*.
// They get SetupGame (local player 99, no LaunchGame) for each game they
// run, up to gs_games at once; players' moves go to them, and what their
// engine sends (tagged) goes to that player.  They report the end with
// EndGame, which frees the slot.
// ---------------------------------------------------------------------------
bool Server::is_gameserver_name(const std::string& user) const {
    return user.rfind(cfg_.gameserver_user, 0) == 0;
}

// It joins the pool once its host has closed the Player Tips box (16 s
// after its window appears), so a queued game doesn't reach it mid-login.
void Server::gameserver_logged_in(Session& s) {
    uint32_t account = s.account;
    log("    " + s.user + " (" + std::to_string(account) + ") is a game server; in the pool in " +
        std::to_string(static_cast<int>(cfg_.gs_ready_delay)) + " s");
    after(cfg_.gs_ready_delay, [this, account] {
        if (!session_of(account)) return;
        gameservers_.insert(account);
        log("  " + name_of(account) + " (" + std::to_string(account) + ") is a game server (" +
            std::to_string(gameservers_.size()) + " in the pool)");   // tools/re/gameserver.sh waits for this line
        gs_queue_run();
    });
}

std::vector<uint32_t> Server::free_gameservers() {
    std::vector<uint32_t> out;
    for (uint32_t gs : gameservers_)
        if (session_of(gs) && gs_load(gs) < cfg_.gs_games) out.push_back(gs);
    std::sort(out.begin(), out.end(), [this](uint32_t a, uint32_t b) {
        return std::make_pair(gs_load(a), a) < std::make_pair(gs_load(b), b);
    });
    return out;
}

void Server::gameserver_launch(uint32_t gs, Game& g) {
    // no LaunchGame: that would make it a client-side game with a game
    // screen; its host creates an EQGame for the new game ID instead
    gs_games_[gs].insert(g.id);
    g.gs = gs;
    send_to(gs, setup_game_frame(GAMESERVER_PLAYER, g.id, g.players, g.props));
    log("    -> SetupGame (local player 99) to game server " + name_of(gs) + ", game " + std::to_string(g.id) + " (" +
        std::to_string(gs_games_[gs].size()) + " on it)");
}

void Server::gameserver_done(uint32_t gs, int game) {
    auto it = gs_games_.find(gs);
    if (it == gs_games_.end() || !it->second.erase(game)) return;
    log("    game server " + name_of(gs) + " done with game " + std::to_string(game) + " (" +
        std::to_string(it->second.size()) + " still running)");
    if (cfg_.gs_slot_hold > 0) {   // its host keeps the finished game a while: the slot frees later
        gs_tail_[gs].insert(game);
        after(cfg_.gs_slot_hold, [this, gs, game] {
            auto t = gs_tail_.find(gs);
            if (t == gs_tail_.end()) return;
            if (auto e = t->second.find(game); e != t->second.end()) t->second.erase(e);
            gs_queue_run();
        });
        return;
    }
    gs_queue_run();
}

void Server::gs_queue_run() {
    while (!gs_queue_.empty()) {
        auto free = free_gameservers();
        if (free.empty()) return;
        Queued q = gs_queue_.front();
        gs_queue_.erase(gs_queue_.begin());
        auto it = games_.find(q.game);
        if (it == games_.end() || it->second.over) continue;
        log("    game " + std::to_string(q.game) + " leaves the queue after " +
            std::to_string(static_cast<int>(now_s() - q.since)) + " s");
        q.launch_players();
        gameserver_launch(free[0], it->second);
    }
}

bool Server::gs_queue_drop(int game) {
    for (auto it = gs_queue_.begin(); it != gs_queue_.end(); ++it)
        if (it->game == game) {
            gs_queue_.erase(it);
            return true;
        }
    return false;
}

// A game server stuck in a game nobody plays any more.  Its engine can't be
// told to drop the game: if it runs others, just forget this one; else it
// leaves the pool and its launcher restarts it (or it is disconnected).
void Server::gameserver_reset(uint32_t gs, int game) {
    auto& set = gs_games_[gs];
    set.erase(game);
    if (!set.empty()) {
        log("    *** game server " + name_of(gs) + ": game " + std::to_string(game) + " written off; " +
            std::to_string(set.size()) + " other(s) still running");
        return;
    }
    gameservers_.erase(gs);
    log("    *** game server " + name_of(gs) + " taken out of the pool (stuck in game " + std::to_string(game) + ")");
    if (launcher_restart(name_of(gs))) return;
    if (Session* s = session_of(gs))
        if (Conn* c = net_.find(s->conn)) net_.shutdown(*c);
}

// A game server disconnected: its games are aborted for their players
// (EndGame = "The administrator has ended this game!", then the "game
// server has crashed" box on the game's lobby group, or "has been stopped"
// when its launcher announced it was stopping it).
void Server::gameserver_gone(uint32_t gs) {
    gameservers_.erase(gs);
    gs_tail_.erase(gs);
    int why = gs_stopping_.erase(name_of(gs)) ? GSE_GS_STOPPED : GSE_GS_CRASHED;
    std::set<int> games;
    if (auto it = gs_games_.find(gs); it != gs_games_.end()) {
        games = it->second;
        gs_games_.erase(it);
    }
    log("    game server " + std::to_string(gs) + " left the pool (" + std::to_string(gameservers_.size()) + " left)");
    for (int game : games) {
        auto it = games_.find(game);
        if (it == games_.end() || it->second.over) continue;
        Game& g = it->second;
        g.over = true;
        log("    *** game " + std::to_string(game) + ": its game server is gone; aborting it for " + list_str(g.players));
        send_to(g.players, end_game_frame(game));
        if (!g.players.empty()) send_to(g.players, game_service_error(g.players[0], g.group, why));
        tourney_void(game, "game server lost");
    }
    gs_queue_run();
}

// ---------------------------------------------------------------------------
// Launcher control port (tools/gs_launcher.py), JSON lines:
//   launcher -> server: {"hello": NAME, "servers": [user, ...]},
//                       {"started": user, "pid": n}, {"exited": user, "code": n}
//                       {"ticket": user} (a login ticket for one of its game servers)
//                       {"stopping": user} (an operator stop is coming: its games get "stopped", not "crashed")
//   server -> launcher: {"restart": user}, {"ticket": user, "id": ticket or ""}
// While a launcher is connected, games always go to game servers.
// ---------------------------------------------------------------------------
void Server::on_control(Conn& c, const Bytes& data) {
    std::string& buf = control_buf_[c.id];
    buf.append(data.begin(), data.end());
    for (size_t nl; (nl = buf.find('\n')) != std::string::npos;) {
        std::string line = buf.substr(0, nl);
        buf.erase(0, nl + 1);
        auto msg = json_parse(line);
        if (!msg || msg->type != Json::Object) {
            log("[control] bad line " + line.substr(0, 80));
            continue;
        }
        if (const Json* hello = msg->get("hello")) {
            if (!secret_ok(msg->str("secret"))) {
                log("[control] launcher " + hello->s + " from " + c.peer + ": wrong or missing secret, disconnected");
                net_.shutdown(c);
                return;
            }
            auto& names = launchers_[c.id];
            names.clear();
            std::string list;
            if (const Json* servers = msg->get("servers"))
                for (auto& v : servers->a) {
                    bool taken = false;   // two launchers must not run the same game server
                    for (auto& [conn, other] : launchers_)
                        if (conn != c.id && other.count(v.s)) taken = true;
                    if (taken || v.s.rfind(cfg_.gameserver_user, 0) != 0) {
                        log("[control] launcher " + hello->s + ": " + v.s + " refused (" +
                            (taken ? "another launcher runs it" : "not a " + cfg_.gameserver_user + "* name") + ")");
                        continue;
                    }
                    names.insert(v.s);
                    list += (list.empty() ? "" : ", ") + v.s;
                }
            log("[control] launcher " + hello->s + " (" + c.peer + ") runs [" + list + "]");
        } else if (!launchers_.count(c.id)) {
            log("[control] message before hello from " + c.peer + " ignored");
        } else if (msg->get("started")) {
            gs_stopping_.erase(msg->str("started"));
            const Json* pid = msg->get("pid");
            log("[control] " + msg->str("started") + " started (pid " + std::to_string(pid ? static_cast<long>(pid->n) : 0) + ")");
        } else if (msg->get("ticket")) {
            // Only for game servers this launcher said it runs (its hello).
            std::string user = msg->str("ticket"), id;
            auto it = launchers_.find(c.id);
            if (it == launchers_.end() || !it->second.count(user) || user.rfind(cfg_.gameserver_user, 0) != 0)
                log("[control] ticket for " + user + " refused (not one of this launcher's game servers)");
            else if (auto t = db_.issue_ticket(user, cfg_.ticket_ttl, "launcher"))
                id = *t, log("[control] ticket issued for " + user);
            std::string line = "{\"ticket\": " + json_quote(user) + ", \"id\": " + json_quote(id) + "}\n";
            net_.send(c, Bytes(line.begin(), line.end()));
        } else if (msg->get("stopping")) {
            std::string user = msg->str("stopping");
            auto it = launchers_.find(c.id);
            if (it == launchers_.end() || !it->second.count(user)) {
                log("[control] stopping " + user + " ignored (not one of this launcher's game servers)");
            } else {
                gs_stopping_.insert(user);
                log("[control] " + user + " is being stopped by its launcher");
            }
        } else if (msg->get("exited")) {
            const Json* code = msg->get("code");
            log("[control] " + msg->str("exited") + " exited (code " + std::to_string(code ? static_cast<long>(code->n) : 0) + ")");
        }
    }
}

// LON_CONTROL_SECRET (if set) against a launcher's, in constant time.
bool Server::secret_ok(const std::string& given) const {
    const std::string& want = cfg_.control_secret;
    if (want.empty()) return true;
    unsigned char diff = given.size() != want.size();
    for (size_t k = 0; k < want.size(); ++k) diff |= static_cast<unsigned char>(want[k] ^ (k < given.size() ? given[k] : 0));
    return diff == 0;
}

bool Server::launcher_restart(const std::string& user) {
    for (auto& [conn, names] : launchers_)
        if (names.count(user))
            if (Conn* c = net_.find(conn)) {
                std::string line = "{\"restart\": " + json_quote(user) + "}\n";
                net_.send(*c, Bytes(line.begin(), line.end()));
                log("    launcher: restart " + user);
                return true;
            }
    return false;
}

// ---------------------------------------------------------------------------
// Tournament hooks (tournaments aren't ported yet; fake_server.py has them)
// ---------------------------------------------------------------------------

}  // namespace lon
