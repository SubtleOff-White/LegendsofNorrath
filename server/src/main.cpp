// lon_server: the Legends of Norrath gateway + main server.
//
// Settings come from the environment (LON_*), overridable with --name=value
// on the command line (same names, lower case, without LON_: --db-host=...).
//   LON_LISTEN (127.0.0.1)  LON_PUBLIC_HOST (127.0.0.1)
//   LON_GATEWAY_PORT (15782)  LON_MAIN_PORT (15783)
//   LON_CLIENT_DIR (the client folder)  LON_SCHEMA (sql/schema.sql)
//   LON_DB_HOST/PORT/USER/PASSWORD/NAME (localhost/3306/lon/lon/lon)
//   LON_TICKETS (1: --sessionID= logins need a one-time ticket; 0 = any ID)  LON_TICKET_TTL (300 s)
//   lon_server --issue-ticket=NAME prints a fresh ticket for NAME and exits
//   LON_TLS_CERT / LON_TLS_KEY (PEM files: TLS on the gateway + main ports;
//     tools/make_cert.sh makes a self-signed pair)  LON_TLS_REQUIRED (0: plaintext still accepted)
//   LON_AUTO_CREATE (1)  LON_GUEST (1: name "guest" = temporary account)  LON_EVENTS (1)  LON_COPIES (4)  LON_LOG (file)
//   LON_HEXDUMP (0: 1 dumps every message)
//   LON_RECONNECT_WAIT (180 s a disconnected player may come back; 0 = forfeit)  LON_MATCH_STATE_INGAME (4)
//   games: LON_CONTROL_PORT (15784, launchers)  LON_AUTHORITY_SEAT (1)
//   LON_GAMESERVER_USER (gameserver)  LON_GS_REQUIRED  LON_GS_RELAY
//   LON_GS_GAMES (4)  LON_GS_READY_DELAY (18)  LON_GS_QUEUE_WAIT (90)
//   LON_GS_FREE_WAIT (30)  LON_TEST_DECK<seat> (a deck file, testing)
//   products: LON_PACK (11,3,1: commons,uncommons,rares per booster)
//   LON_LOOT_CHANCE (0.2)  LON_FOIL_CHANCE (0.2)
//   tournaments: LON_TOURNEYS (queues, see server.h; 0 = none)  LON_TOURNEY_GROUP_TYPE (8)
//   LON_TOURNEY_ROUND_SECONDS (3000)  LON_TOURNEY_SUBSTATE (5)  LON_TOURNEY_WIN_POINTS (1)
//   LON_TOURNEY_ROLE (3)  LON_TOURNEY_WAIT (60)  LON_TOURNEY_BREAK (10)
//   LON_TOURNEY_BYE_MSG (1)  LON_TOURNEY_CLD (1)
#include <csignal>
#include <cstdlib>
#include <cstring>
#include <map>
#include <string>

#include "db.h"
#include "log.h"
#include "net.h"
#include "server.h"

#ifndef LON_SOURCE_DIR
#define LON_SOURCE_DIR "."
#endif

static std::map<std::string, std::string> g_args;

static std::string opt(const char* name, const std::string& def) {
    std::string key = name;   // "DB_HOST" -> "db-host"
    std::string arg;
    for (char ch : key) arg += ch == '_' ? '-' : static_cast<char>(tolower(ch));
    if (auto it = g_args.find(arg); it != g_args.end()) return it->second;
    const char* v = getenv(("LON_" + key).c_str());
    return v ? v : def;
}

static lon::Net* g_net = nullptr;

int main(int argc, char** argv) {
    for (int k = 1; k < argc; ++k) {
        std::string a = argv[k];
        if (a == "-h" || a == "--help") {
            printf("usage: lon_server [--name=value ...]   (see the top of src/main.cpp)\n");
            return 0;
        }
        if (a.rfind("--", 0) == 0) {
            auto eq = a.find('=');
            g_args[a.substr(2, eq - 2)] = eq == std::string::npos ? "1" : a.substr(eq + 1);
        }
    }
    lon::Config cfg;
    cfg.listen = opt("LISTEN", cfg.listen);
    cfg.public_host = opt("PUBLIC_HOST", cfg.public_host);
    cfg.gateway_port = std::stoi(opt("GATEWAY_PORT", "15782"));
    cfg.main_port = std::stoi(opt("MAIN_PORT", "15783"));
    cfg.client_dir = opt("CLIENT_DIR", LON_SOURCE_DIR "/../LegendsOfNorrath Client");
    cfg.schema = opt("SCHEMA", LON_SOURCE_DIR "/sql/schema.sql");
    cfg.log_file = opt("LOG", "");
    cfg.auto_create = opt("AUTO_CREATE", "1") != "0";
    cfg.guest = opt("GUEST", "1") != "0";
    cfg.tickets = opt("TICKETS", "1") != "0";
    cfg.reconnect_wait = std::stod(opt("RECONNECT_WAIT", "180"));
    cfg.match_state_ingame = std::stoi(opt("MATCH_STATE_INGAME", "4"));
    cfg.ticket_ttl = std::stoi(opt("TICKET_TTL", "300"));
    cfg.events = opt("EVENTS", "1") != "0";
    cfg.copies = std::stoi(opt("COPIES", "4"));
    cfg.control_port = std::stoi(opt("CONTROL_PORT", "15784"));
    cfg.control_listen = opt("CONTROL_LISTEN", "127.0.0.1");
    cfg.control_secret = opt("CONTROL_SECRET", "");
    cfg.authority_seat = std::stoi(opt("AUTHORITY_SEAT", "1"));
    cfg.gameserver_user = opt("GAMESERVER_USER", cfg.gameserver_user);
    cfg.gs_required = !opt("GS_REQUIRED", "").empty() && opt("GS_REQUIRED", "") != "0";
    cfg.gs_relay = !opt("GS_RELAY", "").empty() && opt("GS_RELAY", "") != "0";
    cfg.check_moves = opt("CHECK_MOVES", "1") != "0";
    cfg.gs_games = std::stoi(opt("GS_GAMES", "4"));
    cfg.gs_ready_delay = std::stod(opt("GS_READY_DELAY", "18"));
    cfg.gs_queue_wait = std::stod(opt("GS_QUEUE_WAIT", "90"));
    cfg.gs_free_wait = std::stod(opt("GS_FREE_WAIT", "30"));
    cfg.game_keep = std::stod(opt("GAME_KEEP", "60"));
    cfg.game_idle = std::stod(opt("GAME_IDLE", "1800"));
    cfg.gs_slot_hold = std::stod(opt("GS_SLOT_HOLD", "20"));
    {
        std::string pack = opt("PACK", "11,3,1");
        cfg.pack_layout.clear();
        for (size_t p = 0; p <= pack.size();) {
            size_t c = pack.find(',', p);
            if (c == std::string::npos) c = pack.size();
            if (c > p) cfg.pack_layout.push_back(std::stoi(pack.substr(p, c - p)));
            p = c + 1;
        }
    }
    cfg.loot_chance = std::stod(opt("LOOT_CHANCE", "0.2"));
    cfg.foil_chance = std::stod(opt("FOIL_CHANCE", "0.2"));
    cfg.tourneys = opt("TOURNEYS", cfg.tourneys);
    cfg.tourney_group_type = std::stoi(opt("TOURNEY_GROUP_TYPE", "8"));
    cfg.tourney_round_seconds = std::stoi(opt("TOURNEY_ROUND_SECONDS", "3000"));
    cfg.tourney_substate = std::stoi(opt("TOURNEY_SUBSTATE", "5"));
    cfg.tourney_win_points = std::stoi(opt("TOURNEY_WIN_POINTS", "1"));
    cfg.tourney_role = std::stoi(opt("TOURNEY_ROLE", "3"));
    cfg.tourney_wait = std::stod(opt("TOURNEY_WAIT", "60"));
    cfg.tourney_break = std::stod(opt("TOURNEY_BREAK", "10"));
    cfg.tourney_bye_msg = opt("TOURNEY_BYE_MSG", "1") != "0";
    cfg.tourney_cld = opt("TOURNEY_CLD", "1") != "0";
    cfg.db.host = opt("DB_HOST", cfg.db.host);
    cfg.db.port = static_cast<unsigned>(std::stoul(opt("DB_PORT", "3306")));
    cfg.db.user = opt("DB_USER", cfg.db.user);
    cfg.db.password = opt("DB_PASSWORD", cfg.db.password);
    cfg.db.name = opt("DB_NAME", cfg.db.name);

    if (auto it = g_args.find("issue-ticket"); it != g_args.end()) {
        // Ticket for a client launched with --sessionID=: print it, exit.
        lon::Db db;
        if (!db.connect(cfg.db) || !db.apply_schema(cfg.schema)) return 1;
        auto t = db.issue_ticket(it->second, cfg.ticket_ttl, "cli");
        if (!t) return 1;
        printf("%s\n", t->c_str());
        return 0;
    }
    lon::log_open(cfg.log_file);
    lon::log("lon_server starting");
    lon::Db db;
    if (!db.connect(cfg.db) || !db.apply_schema(cfg.schema)) return 1;
    if (int n = db.delete_guests()) lon::log("deleted " + std::to_string(n) + " leftover guest account(s)");
    if (int n = db.purge_tickets()) lon::log("purged " + std::to_string(n) + " old login ticket(s)");
    lon::log(std::string("login tickets ") + (cfg.tickets ? "required" : "off (LON_TICKETS=0: any session ID)"));
    lon::log("db: " + cfg.db.user + "@" + cfg.db.host + "/" + cfg.db.name + " ready");

    lon::Net net;
    g_net = &net;
    lon::TlsConfig tls;
    tls.cert = opt("TLS_CERT", "");
    tls.key = opt("TLS_KEY", tls.cert);
    tls.required = opt("TLS_REQUIRED", "0") != "0";
    if (!tls.cert.empty() && !net.enable_tls(tls)) return 1;
    if (tls.cert.empty()) lon::log("tls: off (no LON_TLS_CERT)");
    // The control port issues game server login tickets (and a game server
    // sees every hand): off loopback it needs a shared secret.
    if (cfg.control_listen.rfind("127.", 0) != 0 && cfg.control_listen != "::1" && cfg.control_secret.empty()) {
        lon::log("LON_CONTROL_LISTEN=" + cfg.control_listen + " needs LON_CONTROL_SECRET");
        return 1;
    }
    lon::Server server(cfg, net, db);
    server.attach();
    if (!net.listen(cfg.listen, cfg.gateway_port, true, true) || !net.listen(cfg.listen, cfg.main_port, true, true) ||
        !net.listen(cfg.control_listen, cfg.control_port, false))
        return 1;
    signal(SIGPIPE, SIG_IGN);
    signal(SIGINT, [](int) { g_net->stop(); });
    signal(SIGTERM, [](int) { g_net->stop(); });
    net.run();
    lon::log("lon_server stopped");
    return 0;
}
