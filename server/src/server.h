// The LoN server: gateway + main server, everything outside the rules engine.
// Ported piece by piece from tools/fake_server.py, which stays the reference
// for what isn't here yet (tournaments, rewards, products).
#pragma once

#include <cstdint>
#include <functional>
#include <map>
#include <optional>
#include <random>
#include <set>
#include <string>
#include <tuple>
#include <vector>

#include "db.h"
#include "net.h"
#include "wire.h"

namespace lon {

// Collection instances: a foil printing is its card's ID + FOIL_OFFSET (no
// record of its own); serials of instances the server adds (rewards, opened
// products) start above SERIAL_BASE (the base collection uses 1..16).
constexpr int32_t FOIL_OFFSET = 300000;
constexpr int32_t REWARD_SERIAL_BASE = 1000;

struct Config {
    std::string listen = "127.0.0.1";
    std::string public_host = "127.0.0.1";   // what the gateway tells clients
    int gateway_port = 15782, main_port = 15783;
    int control_port = 15784;                // game server launchers
    std::string control_listen = "127.0.0.1";   // LON_CONTROL_LISTEN: its address (another machine's launcher: 0.0.0.0)
    std::string control_secret;              // LON_CONTROL_SECRET: launchers must send it in their hello (required off loopback)
    std::string client_dir;                  // the client folder (data/decks, data/collections)
    std::string schema;                      // sql/schema.sql
    std::string log_file;
    bool auto_create = true;                 // unknown names get an account on first login
    bool guest = true;                       // LON_GUEST: the name "guest" logs in as a temporary GuestN
    double reconnect_wait = 180;             // LON_RECONNECT_WAIT: seconds a disconnected player may come back (0 = forfeit at once)
    int match_state_ingame = 4;              // LON_MATCH_STATE_INGAME: MatchCommand_SetMatchState for a running game (0 = none)
    bool tickets = true;                     // LON_TICKETS: session-ID logins need a one-time ticket (0: any ID)
    int ticket_ttl = 300;                    // LON_TICKET_TTL: seconds a ticket stays valid
    bool events = true;                      // event-scenario Show* flags (LON_EVENTS=0 turns off)
    int copies = 4;                          // base collection: copies of each card
    // games (names as in fake_server.py)
    int authority_seat = 1;                  // LON_AUTHORITY_SEAT: whose client runs the game without a game server (0 none)
    std::string gameserver_user = "gameserver";  // name prefix of game server accounts
    bool gs_required = false;                // LON_GS_REQUIRED: games only on game servers
    bool gs_relay = false;                   // LON_GS_RELAY: also pass moves to the other players
    bool check_moves = true;                 // LON_CHECK_MOVES=0: pass players' game commands on unchecked
    int gs_games = 4;                        // games per game server process
    double gs_ready_delay = 18;              // a game server joins the pool this long after login
    double gs_queue_wait = 90;               // a queued game is dropped after this
    double gs_free_wait = 30;                // after a forfeit, the game server must report EndGame within this
    double gs_slot_hold = 20;                // LON_GS_SLOT_HOLD: a finished game still counts against its game server
    double game_keep = 60;                   // LON_GAME_KEEP: seconds a finished game (and its replay logs) is kept
    double game_idle = 1800;                 // LON_GAME_IDLE: a running game with no command for this long is ended (0 = never)
    // products: booster layout (commons, uncommons, rares) and chances per pack
    std::vector<int> pack_layout = {11, 3, 1};   // LON_PACK=C,U,R
    double loot_chance = 0.2;                    // LON_LOOT_CHANCE: a loot card replaces a common
    double foil_chance = 0.2;                    // LON_FOIL_CHANCE: one card made foil
    // tournaments (names as in fake_server.py)
    // LON_TOURNEYS: queues, ";"-separated, each "title|format|players|rounds|fee|prize|
    // runner-up prize|guaranteed", the last four "archetype*count,..."; "0" = none
    std::string tourneys = "Constructed|70019|2|1|900001*1|1900001*3|1900001*1";
    int tourney_group_type = 8;              // LON_TOURNEY_GROUP_TYPE (7 = draft/sealed)
    int tourney_round_seconds = 3000;        // LON_TOURNEY_ROUND_SECONDS: round timer
    int tourney_substate = 5;                // LON_TOURNEY_SUBSTATE
    int tourney_win_points = 1;              // LON_TOURNEY_WIN_POINTS
    int tourney_role = 3;                    // LON_TOURNEY_ROLE: members' role in the tournament group
    double tourney_wait = 60;                // LON_TOURNEY_WAIT: max wait for players to leave the end screen
    double tourney_break = 10;               // LON_TOURNEY_BREAK: between rounds
    bool tourney_bye_msg = true;             // LON_TOURNEY_BYE_MSG
    bool tourney_cld = true;                 // LON_TOURNEY_CLD: point the client back at lobby 5
    DbConfig db;
};

using Items = std::vector<std::pair<int32_t, int>>;   // (archetype, count)

struct TourneyQueue {
    int group = 0;
    std::string title;
    int format = 0, players = 2, rounds = 1;
    Items fee, guaranteed;
    std::vector<Items> prizes;                // by place
    std::map<uint32_t, Items> chosen_fee;     // the Entry Choices pick per joined player
};

struct Tourney {
    int group = 0, queue = 0;
    std::string title;
    int format = 0, rounds = 1, round = 0;
    std::vector<Items> prizes;
    Items guaranteed;
    std::vector<uint32_t> players;
    std::map<uint32_t, std::string> names;   // kept: a dropped player may be offline
    std::map<uint32_t, int> wins, losses;
    std::map<uint32_t, std::vector<uint32_t>> opponents;   // per round, 0 = bye
    std::vector<int> games;                  // this round's
    std::set<uint32_t> waiting, dropped;     // waiting = still on a game's end screen
    std::map<uint32_t, int> offline;         // disconnected, may come back (value: timer generation)
    bool done = false;
    bool in_round = false;                   // between tourney_next_round and tourney_round_over
    int timer = 0;                           // generation of the pending wait timer (0 = none)
};

struct TourneyGame {
    int tourney = 0;
    std::vector<uint32_t> players;
    bool done = false;
};

struct Session {
    uint64_t conn = 0;
    uint32_t account = 0;   // 0 until logged in
    std::string user;
    int gender = 0;
    long sync_pos = -1;     // collection sync: -1 not started, -2 done, else instances sent
    std::string won_scenario;   // set by a scenario-win RecordSinglePlayerGame, used by SetCampaignStatus
};

struct Member {
    uint32_t account;
    int role;
};

struct Game {
    int id = 0;
    int group = 0;                   // the lobby group it was launched on
    std::vector<uint32_t> players;   // accountIDs in seat order (seat = index + 1)
    PropEntries props;               // the match's properties
    bool over = false;
    bool decks_sent = false;
    std::set<int> ready;             // ReadyForStartOfGame senders (player IDs; 0 = game server)
    uint32_t gs = 0;                 // the game server running it (0 = none / authority client)
    // observers and reconnects (games.cpp): replays of what the game
    // server sent observer player 3 / each seat (plus the seat's own moves)
    std::map<uint32_t, bool> observers;            // accounts observing
    std::vector<Bytes> spectator_log;
    std::map<int, std::vector<Bytes>> seat_log;    // seat -> frames
    std::map<uint32_t, int> lost;                  // account -> disconnect serial (its forfeit timer)
    double over_since = 0;                         // when sweep_games first saw it over
    double last_move = 0;                          // last game command from or to it (LON_GAME_IDLE)
    int bad_moves = 0;                             // players' commands dropped by check_move
};

class Server {
public:
    Server(const Config& cfg, Net& net, Db& db) : cfg_(cfg), net_(net), db_(db) {}
    void attach();   // install the Net callbacks

private:
    using Handler = void (Server::*)(Session&, Reader&);

    void on_open(Conn& c);
    void on_close(Conn& c);
    void on_message(Conn& c, const Bytes& payload);
    void on_tick();
    void sweep_games();   // forget finished games (games.cpp)
    bool secret_ok(const std::string& given) const;   // launcher hello vs LON_CONTROL_SECRET

    // sending
    void send(Session& s, const Bytes& frame);
    void send_to(uint32_t account, const Bytes& frame);
    void send_to(const std::vector<uint32_t>& accounts, const Bytes& frame);
    void broadcast(const std::vector<Bytes>& frames, uint64_t except_conn = 0);
    Session* session_of(uint32_t account);
    std::string name_of(uint32_t account);
    // timers (about one-second resolution)
    void after(double seconds, std::function<void()> fn);

    // gateway + login
    void h_get_connection_server(Session&, Reader&);
    void h_send_password(Session&, Reader&);
    void h_send_session_id(Session&, Reader&);
    void login_fail(Session& s, const std::string& why, int explanation = 0);   // 0 = unknown error
    void login_ok(Session& s, const Account& a);
    void guest_login(Session& s);
    void h_guest_login(Session&, Reader&);
    // lobby
    void enter_lobby(Session& s);
    void h_ping(Session&, Reader&);
    void h_send_text(Session&, Reader&);
    void h_change_status(Session&, Reader&);
    void h_join(Session&, Reader&);
    void h_leave(Session&, Reader&);
    void drop_account(Session& s);
    void add_member(int group, uint32_t account, int role);
    void remove_member(int group, uint32_t account);
    void remove_empty_matches();
    bool is_member(int group, uint32_t account);
    // account
    void h_set_preferences(Session&, Reader&);
    void h_record_sp_game(Session&, Reader&);
    void h_set_campaign_status(Session&, Reader&);
    // rewards + deliveries
    std::vector<Instance> grant_scenario_reward(Session& s, const std::string& script, int difficulty, int archetype);
    void deliver(Session& s, const std::vector<Instance>& instances, const std::string& source);
    // products (products.cpp)
    void h_process_bulk_fulfillment(Session&, Reader&);
    std::optional<std::vector<int32_t>> product_contents(const Product& p, uint32_t account);
    std::vector<int32_t> roll_booster(int32_t set_no, uint32_t account);
    const std::vector<int32_t>& pool(int32_t set_no, int32_t rarity);
    int loot_preference(uint32_t account);
    // decks
    void h_add_online_deck(Session&, Reader&);
    void h_delete_online_deck(Session&, Reader&);
    Bytes online_decks(Session& s);
    // collection
    void h_sync_update(Session&, Reader&);
    void h_sync_complete(Session&, Reader&);
    const std::vector<Instance>& base_collection();
    std::vector<Instance> user_collection(uint32_t account, int* mod_id);

    // matches + games (games.cpp)
    void h_add_groups(Session&, Reader&);
    void h_set_ready(Session&, Reader&);
    void h_select_deck(Session&, Reader&);
    void h_ready_for_start(Session&, Reader&);
    void relay_game(Session& s, Reader& r, uint32_t route_game);
    void game_end_check(Session& s, Reader& r, Game& g);
    void start_game(int group);
    void launch_with_gameserver(Game& g, std::function<void()> launch_players, std::function<void()> give_up);
    std::pair<std::string, Bytes> seat_deck(Game& g, int seat, uint32_t account);
    Game* live_game_of(uint32_t account);
    void forfeit_game(uint32_t account, const std::string& how);
    void abort_game(Game& g, const std::string& why);   // end it for everyone, no result (games.cpp)
    void release_gs_slots();                            // free slots whose game server sent no EndGame
    // observers + reconnects (games.cpp)
    Game* running_game_on(int group);
    bool observe_game(Session& s, int group);
    bool join_refused(Session& s, int group, int role, const std::string& password);
    bool in_tournament(uint32_t account);   // queued or playing (tourney.cpp)
    void stop_observing(uint32_t account, int group);
    bool lose_player(uint32_t account);      // disconnect: keep the seat for a while
    void resume_game(Session& s);            // after login: back into a game it lost
    void send_match_states(Session& s);      // running games' match state, at login
    void resend_lobby(Session& s, int lobby);
    void introduce_offline_players(Session& s, const Game& g);   // before a resume / observe   // a lobby's members + matches, on a later Join
    // game servers
    bool is_gameserver_name(const std::string& user) const;
    void gameserver_logged_in(Session& s);
    void gameserver_launch(uint32_t gs, Game& g);
    void gameserver_gone(uint32_t gs);
    void gameserver_reset(uint32_t gs, int game);
    void gameserver_done(uint32_t gs, int game);
    std::vector<uint32_t> free_gameservers();
    bool gameservers_required();
    void gs_queue_run();
    bool gs_queue_drop(int game);
    // launcher control port (JSON lines)
    void on_control(Conn& c, const Bytes& data);
    bool launcher_restart(const std::string& user);
    // tournaments (tourney.cpp)
    void load_tourney_queues();
    void tourney_queue_groups(Writer& w);    // the queue Lobby objects for AddGroups
    void tourney_join(Session& s, int group, int role, const std::vector<int32_t>& fee_choice);
    void tourney_back_in_lobby(uint32_t account);
    bool tourney_keeps_member(int group, uint32_t account);
    void h_lobby_concede(Session&, Reader&);
    void tourney_disconnect(uint32_t account);
    void tourney_reconnect(Session& s);      // after login: back into its tournament
    void tourney_start(int queue);
    void tourney_next_round(Tourney& t);
    void tourney_launch(Tourney& t, int game, const std::vector<uint32_t>& players);
    void tourney_check_round(Tourney& t);
    void tourney_round_over(Tourney& t);
    void tourney_drop(Tourney& t, uint32_t account);
    void tourney_send(Tourney& t, const std::vector<Bytes>& frames);
    std::vector<std::tuple<uint32_t, int, int>> tourney_standings(const Tourney& t);
    std::optional<std::vector<Instance>> take_fee(uint32_t account, const Items& fee);
    void give_prize(uint32_t account, const Items& prize, const std::string& source);
    bool owns(uint32_t account, const Items& items);
    std::string items_text(const Items& items);
    Bytes update_tournament(const Tourney& t);
    Bytes set_tournament(const Tourney& t, int duration);
    Bytes display_stats(const Tourney& t, int message = 0, int duration = 0);
    void tourney_result(int game, int loser_seat, const std::string& how);
    void tourney_void(int game, const std::string& how);

    // message builders
    Bytes introduce_account(uint32_t account, const std::string& name, int gender);
    Bytes account_property_set(uint32_t account);

    Config cfg_;
    Net& net_;
    Db& db_;
    std::map<int, Handler> handlers_;
    std::map<uint64_t, Session> sessions_;              // by connection
    std::map<uint32_t, uint64_t> online_;               // accountID -> connection
    std::map<uint32_t, std::string> known_names_;        // accountID -> name, kept after logout (name_of)
    std::set<uint32_t> guests_;                         // logged-in guest accounts
    std::map<int, std::vector<Member>> members_;        // groupID -> members in join order
    std::set<int> lobby_ids_;                           // groups a client may Join
    std::map<std::string, std::string> gateway_users_;  // sessionID -> username (gateway)
    std::vector<Instance> base_collection_;
    int next_delivery_ = 100;
    std::map<std::pair<int32_t, int32_t>, std::vector<int32_t>> pools_;   // (set, rarity) -> booster_pool cards
    std::mt19937 rng_{std::random_device{}()};                           // deliveryID of the last StartDelivery
    uint32_t route_game_ = 0;                           // third routing value of the message being handled
    std::vector<std::pair<double, std::function<void()>>> timers_;

    // matches + games.  One ID space for matches (group = game ID), tournament
    // groups and tournament games, skipping anything in use (the tournament
    // queues sit at 301+: separate counters ran matches into them).
    int next_id_ = 100;
    int new_id();
    std::map<int, Bytes> match_frames_;                 // groupID -> AddGroups frame announcing it
    std::set<int> empty_matches_;                       // to remove after the current message
    std::map<int, PropEntries> match_props_;
    std::map<int, int> match_parent_;                   // groupID -> the lobby it was created in
    std::map<int, std::map<uint32_t, bool>> ready_;     // groupID -> {account: ready}
    std::map<int, std::map<uint32_t, std::pair<std::string, Bytes>>> match_decks_;  // chosen decks
    std::map<int, Game> games_;                         // by gameID (= the match's groupID)
    // game servers
    std::set<uint32_t> gameservers_;                    // in the pool
    std::map<uint32_t, std::set<int>> gs_games_;        // game server -> games it runs
    // game server -> finished games its host still holds (it deletes a game
    // 15 s after the end); they count against LON_GS_GAMES for gs_slot_hold
    std::map<uint32_t, std::multiset<int>> gs_tail_;
    int gs_load(uint32_t gs) { return static_cast<int>(gs_games_[gs].size() + gs_tail_[gs].size()); }
    struct Queued {
        int game;
        std::function<void()> launch_players, give_up;
        double since;
    };
    std::vector<Queued> gs_queue_;
    std::map<uint64_t, std::set<std::string>> launchers_;   // control conn -> game server names it runs
    std::map<uint64_t, std::string> control_buf_;
    std::set<std::string> gs_stopping_;   // game servers their launcher is stopping on purpose (GameServiceError 27)
    // tournaments
    std::map<int, TourneyQueue> tq_;                    // queue groupID -> queue
    std::map<int, Tourney> tourneys_;                   // tournament groupID -> state
    std::map<int, TourneyGame> tgames_;                 // gameID -> tournament game
    std::map<uint32_t, int> active_game_;               // account -> tournament game being played
};

}  // namespace lon
