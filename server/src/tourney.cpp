// Tournaments: queues, entry fees, Swiss rounds, results, drops, prizes.
// Ported from tools/fake_server.py (sessions 13-15); see NOTES.md
// "Tournaments", "Tournament play", "Dropping from a tournament".
//
// Queues are Lobby groups of type 5 under the Tournaments lobby (5).  Joining
// one (Join Tournament dialog) sends MatchCommand_SelectDeck + LobbyCommand_Join
// (role 2, list = the chosen entry fee's archetypes); the echoed Join opens the
// Tournament Queue window.  When a queue fills, the fees are taken, a
// tournament group (type LON_TOURNEY_GROUP_TYPE) is added and its players
// joined to it (role 3: a constructed event, no deck building screen), and
// rounds start:
//   * each round, players are paired by points (Swiss, no rematches where
//     possible; an odd player out gets a bye = a win); each pairing plays a
//     game with its own game ID, launched on the tournament group;
//   * a game ends by ConcedeGame, the authority's / game server's EndGame or a
//     forfeit (games.cpp calls tourney_result / tourney_void); once every game
//     of the round is done and the players are back on the Tournaments screen
//     (they Join lobby 5), DisplayStats shows the standings and the next
//     round starts;
//   * after the last round: final standings, prizes by place, the guaranteed
//     prize, UpdateTournament round -1 ("Finished").
#include <algorithm>
#include <functional>

#include "log.h"
#include "messages.h"
#include "server.h"

namespace lon {

static constexpr int TOURNAMENT_LOBBY = 5;
static constexpr int QUEUE_GROUP_BASE = 301;
static constexpr int QUEUE_LOBBY_TYPE = 5;
// LobbyCommand_InfoEnumMessage codes (WAMessageFactory text, shown in the
// lobby chat): 15 "%1 has dropped from tournament: %2", 16 "You have dropped
// from tournament: %1", 17 "Tournament begins now.", 19 "Matchups for round:
// %1", 20 "Final Standings.".
enum { INFO_DROPPED_OTHER = 15, INFO_DROPPED_YOU = 16, INFO_TOURNEY_BEGINS = 17, INFO_MATCHUPS = 19, INFO_FINAL = 20 };
// Match properties: 4006 title, 4007 GameType, 4008 NumberPlayers,
// 4009 PlayFormat, 4010 MatchStructure, 4050 rounds, 4053 the number the
// queue window / info dialog show, 4055/4056 the fee's archetypes/counts
// (Entry Fee table), 4057 the Entry Choices dropdown.
enum { P_TITLE = 4006, P_GAME_TYPE = 4007, P_PLAYERS = 4008, P_FORMAT = 4009, P_STRUCTURE = 4010,
       P_ROUNDS = 4050, P_NUMBER = 4053, P_FEE_ARCHS = 4055, P_FEE_COUNTS = 4056, P_FEE_CHOICES = 4057 };

// ---------------------------------------------------------------------------
// Message builders
// ---------------------------------------------------------------------------
Bytes v_int(int32_t v) {
    Writer w;
    write_value_int(w, VT_INT, v);
    return w.buf;
}
Bytes v_str(const std::string& v) {
    Writer w;
    write_value_str(w, v);
    return w.buf;
}
static Bytes v_ints(const std::vector<int32_t>& v) {
    Writer w;
    write_value_ints(w, v);
    return w.buf;
}
// ValueData type 8 (a list of ValueData) holding int lists.
static Bytes v_int_lists(const std::vector<std::vector<int32_t>>& lists) {
    Writer w;
    w.header(cls::ValueData, 4).i(VT_LIST).i(0).i(static_cast<int32_t>(lists.size()));
    for (auto& l : lists) write_value_ints(w, l);
    return w.buf;
}

// A Lobby (v1) whose first nullable object is a PropertySet.
static void lobby_with_props(Writer& w, int group, int parent, int type, const PropEntries& props) {
    w.header(cls::Lobby, 1);
    w.i(0).raw(build_property_set(props));
    for (int k = 0; k < 4; ++k) w.i(1);
    for (int k = 0; k < 5; ++k) w.i(0);
    w.i(parent).i(group).i(type);
}

static void lobby_cmd(Writer& w, int cid, uint32_t account, int version = 1) {
    w.headers(cid, version, 3);
    w.i(static_cast<int32_t>(account));
}

// A notice to one player as a chat line in the Tournaments lobby
// (LobbyCommand_SendText v4, disposition 1, sender account 0).  Not
// NetworkCommand_SystemMessage: the client answers that with a bogus modal
// timeout box that also blocks the next game launch.
static Bytes system_message(const std::string& text, int group = TOURNAMENT_LOBBY) {
    Writer w;
    w.headers(cls::LobbyCommand_SendText, 4, 3);
    w.i(0).i(group).i(0).i(1).s(text).i(0).i(0).i(0);
    return w.frame();
}

// LobbyCommand_InfoEnumMessage (296, 3 headers): accountID, message enum,
// Arg1, Arg2 (nullable ValueData: int 0 + object, or int 1 = null).
Bytes info_enum(int msg, const std::vector<Bytes>& args) {
    Writer w;
    lobby_cmd(w, cls::LobbyCommand_InfoEnumMessage, 0);
    w.i(msg);
    for (size_t k = 0; k < 2; ++k) {
        if (k < args.size()) w.i(0).raw(args[k]);
        else w.i(1);
    }
    return w.frame();
}

// LobbyCommand_StartTournamentMsg (460): accountID, groupID, round -> a
// "Tournament" box that waits for the game to launch.
static Bytes start_tournament_msg(const Tourney& t) {
    Writer w;
    lobby_cmd(w, cls::LobbyCommand_StartTournamentMsg, 0);
    w.i(t.group).i(t.round);
    return w.frame();
}

static Items parse_items(const std::string& txt) {
    Items out;
    for (size_t p = 0; p < txt.size();) {
        size_t c = txt.find(',', p);
        if (c == std::string::npos) c = txt.size();
        std::string part = txt.substr(p, c - p);
        if (!part.empty()) {
            size_t star = part.find('*');
            out.emplace_back(std::stoi(part.substr(0, star)), star == std::string::npos ? 1 : std::stoi(part.substr(star + 1)));
        }
        p = c + 1;
    }
    return out;
}

static std::vector<std::string> split(const std::string& s, char sep) {
    std::vector<std::string> out;
    size_t p = 0;
    for (size_t c; (c = s.find(sep, p)) != std::string::npos; p = c + 1) out.push_back(s.substr(p, c - p));
    out.push_back(s.substr(p));
    return out;
}

// The (int, int, int) list of UpdateTournament / DisplayStats: player, this
// round's opponent (0 = none/bye), points.
static void standings_list(Writer& w, const Tourney& t, const std::vector<std::tuple<uint32_t, int, int>>& st,
                           int win_points) {
    w.i(static_cast<int32_t>(st.size()));
    for (auto& [a, wins, losses] : st) {
        const auto& opp = t.opponents.at(a);
        w.i(static_cast<int32_t>(a)).i(static_cast<int32_t>(opp.empty() ? 0 : opp.back())).i(wins * win_points);
    }
}

// LobbyCommand_UpdateTournament (293, 3 headers): accountID, groupID,
// tournamentID, standings, round (-1 = "Finished"), sub-state.
Bytes Server::update_tournament(const Tourney& t) {
    Writer w;
    lobby_cmd(w, cls::LobbyCommand_UpdateTournament, 0);
    w.i(t.group).i(t.group);
    standings_list(w, t, tourney_standings(t), cfg_.tourney_win_points);
    w.i(t.done ? -1 : t.round).i(cfg_.tourney_substate);
    return w.frame();
}

// LobbyCommand_SetTournament (299, v2: the groupID is read from v2 on):
// accountID, tournamentID, round, duration (s; > 0 starts the round timer), groupID.
Bytes Server::set_tournament(const Tourney& t, int duration) {
    Writer w;
    lobby_cmd(w, cls::LobbyCommand_SetTournament, 0, 2);
    w.i(t.group).i(t.round).i(duration).i(t.group);
    return w.frame();
}

// LobbyCommand_DisplayStats (292, v2: the name map is read from v2 on):
// accountID, groupID, tournamentID, round, standings, message, duration,
// title, map<accountID, name> -> the Tournament Results dialog.
Bytes Server::display_stats(const Tourney& t, int message, int duration) {
    auto st = tourney_standings(t);
    Writer w;
    lobby_cmd(w, cls::LobbyCommand_DisplayStats, 0, 2);
    w.i(t.group).i(t.group).i(t.round);
    standings_list(w, t, st, cfg_.tourney_win_points);
    w.i(message).i(duration).s(t.title);
    w.i(static_cast<int32_t>(st.size()));
    for (auto& [a, wins, losses] : st) w.i(static_cast<int32_t>(a)).s(t.names.at(a));
    return w.frame();
}

// ---------------------------------------------------------------------------
// Queues
// ---------------------------------------------------------------------------
void Server::load_tourney_queues() {
    if (cfg_.tourneys == "0" || cfg_.tourneys.empty()) return;
    int i = 0;
    for (auto& spec : split(cfg_.tourneys, ';')) {
        auto f = split(spec, '|');
        f.resize(8);
        TourneyQueue q;
        q.group = QUEUE_GROUP_BASE + i++;
        q.title = f[0];
        try {
            q.format = std::stoi(f[1]);
            q.players = f[2].empty() ? 2 : std::stoi(f[2]);
            q.rounds = f[3].empty() ? 1 : std::stoi(f[3]);
            q.fee = parse_items(f[4]);
            q.prizes = {parse_items(f[5]), parse_items(f[6])};
            q.guaranteed = parse_items(f[7]);
        } catch (const std::exception&) {
            log("bad LON_TOURNEYS entry '" + spec + "', skipped");
            continue;
        }
        lobby_ids_.insert(q.group);
        log("tournament queue " + std::to_string(q.group) + " '" + q.title + "': format " + std::to_string(q.format) +
            ", " + std::to_string(q.players) + " players, " + std::to_string(q.rounds) + " round(s)");
        tq_[q.group] = std::move(q);
    }
}

void Server::tourney_queue_groups(Writer& w) {
    for (auto& [gid, q] : tq_) {
        PropEntries props = {{P_TITLE, v_str(q.title)}, {P_FORMAT, v_int(q.format)}, {P_PLAYERS, v_int(q.players)},
                             {P_ROUNDS, v_int(q.rounds)}, {P_NUMBER, v_int(gid)}};
        if (!q.fee.empty()) {
            std::vector<int32_t> archs, counts;
            for (auto& [a, n] : q.fee) {
                archs.push_back(a);
                counts.push_back(n);
            }
            props[P_FEE_ARCHS] = v_ints({q.fee[0].first});
            props[P_FEE_COUNTS] = v_ints({q.fee[0].second});
            props[P_FEE_CHOICES] = v_int_lists({archs, counts});
        }
        lobby_with_props(w, gid, TOURNAMENT_LOBBY, QUEUE_LOBBY_TYPE, props);
    }
}

bool Server::owns(uint32_t account, const Items& items) {
    auto coll = user_collection(account, nullptr);
    for (auto& [a, n] : items)
        if (std::count_if(coll.begin(), coll.end(), [a = a](const Instance& i) { return i.archetype == a; }) < n)
            return false;
    return true;
}

std::string Server::items_text(const Items& items) {
    std::string out;
    for (auto& [a, n] : items) {
        auto p = db_.product(a);
        if (!out.empty()) out += " and ";
        out += std::to_string(n) + " " + (p ? p->name : std::to_string(a));
    }
    return out;
}

// A player joins a queue.  Without the entry fee the Join is refused (a chat
// notice); otherwise it's echoed (opens the Tournament Queue window), and
// the tournament starts 3 s after the queue is full.
void Server::tourney_join(Session& s, int group, int role, const std::vector<int32_t>& fee_choice) {
    TourneyQueue& q = tq_[group];
    Items fee;
    for (auto& f : q.fee)
        if (std::find(fee_choice.begin(), fee_choice.end(), f.first) != fee_choice.end()) {
            fee = {f};
            break;
        }
    if (fee.empty() && !q.fee.empty()) fee = {q.fee[0]};
    if (!fee.empty() && !owns(s.account, fee)) {
        log("    tournament queue " + std::to_string(group) + ": " + s.user + " lacks the entry fee, refused");
        send(s, system_message("You need " + items_text(fee) + " to enter the " + q.title + " tournament."));
        if (auto m = match_decks_.find(group); m != match_decks_.end()) m->second.erase(s.account);
        return;
    }
    if (!is_member(group, s.account) && in_tournament(s.account)) {   // a second Join to the same queue is the Entry Choices pick
        log("    tournament queue " + std::to_string(group) + ": " + s.user + " is already in a tournament or queue, refused");
        send(s, game_service_error(s.account, group, GSE_TOURNEY_ALREADY));
        return;
    }
    add_member(group, s.account, role);
    q.chosen_fee[s.account] = fee;
    size_t n = members_[group].size();
    log("    tournament queue " + std::to_string(group) + " '" + q.title + "': " + s.user + " joined with fee " +
        items_text(fee) + ", " + std::to_string(n) + "/" + std::to_string(q.players));
    broadcast({join_frame(s.account, group, role, s.user)});
    if (static_cast<int>(n) >= q.players) after(3.0, [this, group] { tourney_start(group); });
}

// Queued for a tournament or playing one (not dropped, not finished).
bool Server::in_tournament(uint32_t account) {
    for (auto& [gid, q] : tq_)
        if (is_member(gid, account)) return true;
    for (auto& [gid, t] : tourneys_)
        if (!t.done && !t.dropped.count(account) &&
            std::find(t.players.begin(), t.players.end(), account) != t.players.end())
            return true;
    return false;
}

std::optional<std::vector<Instance>> Server::take_fee(uint32_t account, const Items& fee) {
    auto coll = user_collection(account, nullptr);
    std::vector<Instance> taken;
    for (auto& [a, n] : fee) {
        int got = 0;
        for (auto& i : coll)
            if (got < n && i.archetype == a) {
                taken.push_back(i);
                ++got;
            }
        if (got < n) {
            log("    fee: " + name_of(account) + " owns " + std::to_string(got) + " of " + std::to_string(a) + ", needs " +
                std::to_string(n));
            return std::nullopt;
        }
    }
    if (!db_.change_collection(account, taken, {}, "tournament entry fee")) return std::nullopt;
    log("    fee: took " + std::to_string(taken.size()) + " instance(s) (" + items_text(fee) + ") from " + name_of(account));
    return taken;
}

void Server::give_prize(uint32_t account, const Items& prize, const std::string& source) {
    auto counts = db_.added_counts(account);
    std::vector<Instance> added;
    for (auto& [a, n] : prize)
        for (int k = 0; k < n; ++k) added.push_back({a, 0, REWARD_SERIAL_BASE + ++counts[a]});
    if (added.empty()) return;
    if (!db_.change_collection(account, {}, added, source)) return log("    prize for " + name_of(account) + ": database error");
    log("    prize for " + name_of(account) + ": " + items_text(prize));
    if (Session* s = session_of(account)) deliver(*s, added, source);
}

// The queue is full: take the fees, open the tournament group, start round 1.
void Server::tourney_start(int queue) {
    TourneyQueue& q = tq_[queue];
    std::vector<uint32_t> players;
    for (auto& m : members_[queue])
        if (static_cast<int>(players.size()) < q.players) players.push_back(m.account);
    if (static_cast<int>(players.size()) < q.players) return;
    log("    *** tournament queue " + std::to_string(queue) + " full: " + list_str(players) + ", starting");
    std::vector<uint32_t> paid;
    for (uint32_t a : players) {
        Items fee = q.chosen_fee.count(a) ? q.chosen_fee[a] : (q.fee.empty() ? Items{} : Items{q.fee[0]});
        auto taken = fee.empty() ? std::optional<std::vector<Instance>>(std::vector<Instance>{}) : take_fee(a, fee);
        if (!taken) {
            send_to(a, system_message("You no longer have the entry fee; left the queue."));
            continue;
        }
        if (!taken->empty()) {
            // SynchronizationCommand_RemoveInstances (143, v1, 3 headers): list of InstanceID
            Writer w;
            w.headers(cls::SynchronizationCommand_RemoveInstances, 1, 3);
            w.i(static_cast<int32_t>(taken->size()));
            for (auto& i : *taken) w.header(cls::InstanceID, 1).i(i.archetype).i(i.sub).i(i.serial);
            send_to(a, w.frame());
        }
        paid.push_back(a);
    }
    std::vector<Bytes> leaves;
    for (uint32_t a : players) {
        remove_member(queue, a);
        leaves.push_back(leave_frame(a, queue));
        q.chosen_fee.erase(a);
    }
    broadcast(leaves);
    if (paid.size() < 2) {
        log("    tournament queue " + std::to_string(queue) + ": only " + std::to_string(paid.size()) + " paid, not started");
        return;
    }
    int gid = new_id();
    Tourney& t = tourneys_[gid];
    t.group = gid;
    t.queue = queue;
    t.title = q.title;
    t.format = q.format;
    t.rounds = q.rounds;
    t.prizes = q.prizes;
    t.guaranteed = q.guaranteed;
    t.players = paid;
    for (uint32_t a : paid) {
        t.names[a] = name_of(a);
        t.wins[a] = t.losses[a] = 0;
        t.opponents[a] = {};
        // each plays the deck they joined with
        if (auto m = match_decks_.find(queue); m != match_decks_.end())
            if (auto d = m->second.find(a); d != m->second.end()) match_decks_[gid][a] = d->second;
    }
    if (auto m = match_decks_.find(queue); m != match_decks_.end())
        for (uint32_t a : players) m->second.erase(a);
    PropEntries props = {{P_TITLE, v_str(q.title)}, {P_FORMAT, v_int(q.format)},
                         {P_PLAYERS, v_int(static_cast<int>(paid.size()))}, {P_ROUNDS, v_int(q.rounds)},
                         {P_NUMBER, v_int(gid)}};
    Writer w;
    w.headers(cls::LobbyCommand_AddGroups, 1, 3);
    w.i(0).i(1);
    lobby_with_props(w, gid, TOURNAMENT_LOBBY, cfg_.tourney_group_type, props);
    lobby_ids_.insert(gid);
    match_frames_[gid] = w.frame();
    broadcast({match_frames_[gid]});
    // Joining a tournament group switches the client's screen by group type
    // and draft state; members with role 3 skip that (a constructed event).
    std::vector<Bytes> joins;
    for (uint32_t a : paid) {
        add_member(gid, a, cfg_.tourney_role);
        joins.push_back(join_frame(a, gid, cfg_.tourney_role, name_of(a)));
    }
    broadcast(joins);
    // The client makes a group it joins its current lobby, and InfoEnum
    // notices only reach that lobby's chat: point it back at lobby 5.
    if (cfg_.tourney_cld)
        for (uint32_t a : paid) send_to(a, change_lobby_display(a, TOURNAMENT_LOBBY));
    std::string names;
    for (uint32_t a : paid) names += (names.empty() ? "" : ", ") + name_of(a);
    log("    *** tournament " + std::to_string(gid) + " '" + t.title + "': " + names + ", " + std::to_string(t.rounds) +
        " round(s)");
    tourney_next_round(t);
}

// ---------------------------------------------------------------------------
// Rounds
// ---------------------------------------------------------------------------
// [(account, wins, losses)], best first: wins, then fewer losses, then
// opponents' wins.
std::vector<std::tuple<uint32_t, int, int>> Server::tourney_standings(const Tourney& t) {
    auto opp_wins = [&](uint32_t a) {
        int n = 0;
        for (uint32_t o : t.opponents.at(a))
            if (o) n += t.wins.at(o);
        return n;
    };
    std::vector<uint32_t> order = t.players;
    std::stable_sort(order.begin(), order.end(), [&](uint32_t x, uint32_t y) {
        return std::make_tuple(-t.wins.at(x), t.losses.at(x), -opp_wins(x)) <
               std::make_tuple(-t.wins.at(y), t.losses.at(y), -opp_wins(y));
    });
    std::vector<std::tuple<uint32_t, int, int>> out;
    for (uint32_t a : order) out.emplace_back(a, t.wins.at(a), t.losses.at(a));
    return out;
}

// Pair by standing, avoiding rematches when possible; with an odd count the
// lowest player without a bye yet gets the bye.
static std::pair<std::vector<std::pair<uint32_t, uint32_t>>, uint32_t> swiss_pairs(
    const Tourney& t, const std::vector<std::tuple<uint32_t, int, int>>& standings) {
    std::vector<uint32_t> order;
    for (auto& [a, w, l] : standings)
        if (!t.dropped.count(a)) order.push_back(a);
    uint32_t bye = 0;
    if (order.size() % 2) {
        bye = order.back();
        for (auto it = order.rbegin(); it != order.rend(); ++it) {
            const auto& o = t.opponents.at(*it);
            if (std::find(o.begin(), o.end(), 0u) == o.end()) {
                bye = *it;
                break;
            }
        }
        order.erase(std::find(order.begin(), order.end(), bye));
    }
    using Pairs = std::vector<std::pair<uint32_t, uint32_t>>;
    std::function<bool(std::vector<uint32_t>, Pairs&)> pair = [&](std::vector<uint32_t> rest, Pairs& out) {
        if (rest.empty()) return true;
        uint32_t a = rest[0];
        const auto& played = t.opponents.at(a);
        for (size_t k = 1; k < rest.size(); ++k) {
            uint32_t b = rest[k];
            if (std::find(played.begin(), played.end(), b) != played.end()) continue;
            std::vector<uint32_t> sub;
            for (size_t j = 1; j < rest.size(); ++j)
                if (j != k) sub.push_back(rest[j]);
            out.emplace_back(a, b);
            if (pair(sub, out)) return true;
            out.pop_back();
        }
        return false;
    };
    Pairs pairs;
    if (!pair(order, pairs)) {
        pairs.clear();
        for (size_t k = 0; k + 1 < order.size(); k += 2) pairs.emplace_back(order[k], order[k + 1]);
    }
    return {pairs, bye};
}

void Server::tourney_next_round(Tourney& t) {
    for (auto [a, gen] : std::map<uint32_t, int>(t.offline))
        if (!t.dropped.count(a)) {
            log("    tournament " + std::to_string(t.group) + ": " + name_of(a) + " still away at the next round: dropped");
            t.offline.erase(a);
            tourney_drop(t, a);
        }
    ++t.round;
    t.in_round = true;
    auto [pairs, bye] = swiss_pairs(t, tourney_standings(t));
    std::string desc;
    for (auto& [a, b] : pairs) desc += (desc.empty() ? "" : ", ") + name_of(a) + " vs " + name_of(b);
    log("    *** tournament " + std::to_string(t.group) + " round " + std::to_string(t.round) + "/" +
        std::to_string(t.rounds) + ": " + desc + (bye ? ", bye " + name_of(bye) : ""));
    if (bye) {
        ++t.wins[bye];
        t.opponents[bye].push_back(0);
        if (cfg_.tourney_bye_msg)
            send_to(bye, system_message("Round " + std::to_string(t.round) + ": you have a bye (counts as a win)."));
    }
    std::vector<Bytes> frames;
    if (t.round == 1) frames.push_back(info_enum(INFO_TOURNEY_BEGINS));
    frames.push_back(info_enum(INFO_MATCHUPS, {v_str(std::to_string(t.round))}));
    frames.push_back(update_tournament(t));
    frames.push_back(set_tournament(t, cfg_.tourney_round_seconds));
    tourney_send(t, frames);
    // StartTournamentMsg opens a box that waits for the game to launch; a
    // player without a game (bye) would get a timeout box that blocks the
    // next launch, so only players with a game get it.
    for (auto& [a, b] : pairs) {
        send_to(a, start_tournament_msg(t));
        send_to(b, start_tournament_msg(t));
    }
    t.games.clear();
    t.waiting.clear();
    for (auto& [a, b] : pairs) {
        int game = new_id();
        t.games.push_back(game);
        tgames_[game] = {t.group, {a, b}, false};
        tourney_launch(t, game, {a, b});
    }
    if (pairs.empty()) tourney_round_over(t);
}

// One tournament game: its own game ID, launched on the tournament group,
// each player with the deck they joined with (match_decks_[tournament]).
void Server::tourney_launch(Tourney& t, int game, const std::vector<uint32_t>& players) {
    Game& g = games_[game];
    g = Game();
    g.id = game;
    g.group = t.group;
    g.players = players;
    g.props = {{P_GAME_TYPE, v_int(1)}, {P_PLAYERS, v_int(2)}, {P_FORMAT, v_int(t.format)}, {P_STRUCTURE, v_int(1)}};
    for (uint32_t a : players) {
        active_game_[a] = game;
        t.opponents[a].push_back(a == players[0] ? players[1] : players[0]);
    }
    int group = t.group;
    PropEntries props = g.props;
    auto launch_players = [this, players, group, game, props] {
        for (size_t k = 0; k < players.size(); ++k) {
            send_to(players[k], launch_game_frame(players[k], group));
            send_to(players[k], setup_game_frame(static_cast<int>(k + 1), game, players, props));
        }
    };
    // a tournament game waits for a game server as long as it takes (no give-up)
    launch_with_gameserver(g, launch_players, nullptr);
    log("    tournament " + std::to_string(t.group) + ": game " + std::to_string(game) + " launched: " + name_of(players[0]) +
        " " + name_of(players[1]));
}

// A tournament game ended: the other player wins.
void Server::tourney_result(int game, int loser_seat, const std::string& how) {
    auto it = tgames_.find(game);
    if (it == tgames_.end() || it->second.done) return;
    TourneyGame& tg = it->second;
    if (loser_seat < 1 || loser_seat > static_cast<int>(tg.players.size()))
        return log("    tournament game " + std::to_string(game) + ": " + how + " by unknown seat " + std::to_string(loser_seat));
    tg.done = true;
    Tourney& t = tourneys_[tg.tourney];
    uint32_t loser = tg.players[loser_seat - 1];
    uint32_t winner = tg.players[0] == loser ? tg.players[1] : tg.players[0];
    ++t.wins[winner];
    ++t.losses[loser];
    for (uint32_t a : tg.players) {
        if (auto ag = active_game_.find(a); ag != active_game_.end() && ag->second == game) active_game_.erase(ag);
        if (!t.offline.count(a)) t.waiting.insert(a);   // an offline player has no end screen to leave
    }
    log("    *** tournament " + std::to_string(t.group) + " round " + std::to_string(t.round) + ", game " +
        std::to_string(game) + ": " + name_of(winner) + " beats " + name_of(loser) + " (" + how + ")");
    tourney_send(t, {update_tournament(t)});
    tourney_check_round(t);
}

// A tournament game ended without a result (no win or loss for anyone).
void Server::tourney_void(int game, const std::string& how) {
    auto it = tgames_.find(game);
    if (it == tgames_.end() || it->second.done) return;
    TourneyGame& tg = it->second;
    tg.done = true;
    Tourney& t = tourneys_[tg.tourney];
    for (uint32_t a : tg.players) {
        if (auto ag = active_game_.find(a); ag != active_game_.end() && ag->second == game) active_game_.erase(ag);
        if (!t.offline.count(a)) t.waiting.insert(a);   // an offline player has no end screen to leave
    }
    log("    *** tournament " + std::to_string(t.group) + " round " + std::to_string(t.round) + ", game " +
        std::to_string(game) + ": no result (" + how + ")");
    tourney_send(t, {update_tournament(t)});
    tourney_check_round(t);
}

// A player came back to the Tournaments screen (Join lobby 5 after the
// game's Exit): the next round can start once everyone is back.
void Server::tourney_back_in_lobby(uint32_t account) {
    for (auto& [gid, t] : tourneys_)
        if (t.waiting.erase(account)) {
            log("    tournament " + std::to_string(gid) + ": " + name_of(account) + " is back (" +
                std::to_string(t.waiting.size()) + " still in a game screen)");
            tourney_check_round(t);
        }
}

void Server::tourney_check_round(Tourney& t) {
    if (t.done || !t.in_round) return;   // a drop in the break between rounds: nothing to finish
    for (int g : t.games)
        if (!tgames_[g].done) return;
    if (!t.waiting.empty()) {
        // wait for the players to leave the end-of-game screen, but not forever
        if (!t.timer) {
            static int gen = 0;
            t.timer = ++gen;
            int gid = t.group, mine = t.timer;
            after(cfg_.tourney_wait, [this, gid, mine] {
                auto it = tourneys_.find(gid);
                if (it == tourneys_.end() || it->second.timer != mine) return;
                Tourney& t = it->second;
                t.timer = 0;
                if (t.waiting.empty()) return;
                log("    tournament " + std::to_string(gid) + ": gave up waiting for " +
                    list_str(std::vector<uint32_t>(t.waiting.begin(), t.waiting.end())));
                t.waiting.clear();
                tourney_check_round(t);
            });
        }
        return;
    }
    tourney_round_over(t);
}

void Server::tourney_round_over(Tourney& t) {
    t.in_round = false;
    t.timer = 0;   // a pending wait timer sees the generation change and does nothing
    auto st = tourney_standings(t);
    std::string desc;
    for (auto& [a, w, l] : st)
        desc += (desc.empty() ? "" : ", ") + t.names[a] + " " + std::to_string(w) + "-" + std::to_string(l);
    log("    *** tournament " + std::to_string(t.group) + " after round " + std::to_string(t.round) + ": " + desc);
    size_t active = 0;
    for (uint32_t a : t.players) active += !t.dropped.count(a);
    if (t.round < t.rounds && active >= 2) {
        tourney_send(t, {display_stats(t, 0, 10)});
        int gid = t.group;
        after(cfg_.tourney_break, [this, gid] {
            auto it = tourneys_.find(gid);
            if (it != tourneys_.end() && !it->second.done) tourney_next_round(it->second);
        });
        return;
    }
    t.done = true;
    tourney_send(t, {info_enum(INFO_FINAL), display_stats(t), update_tournament(t), set_tournament(t, 0)});
    // placement prizes among the players who didn't drop; the guaranteed
    // prize to everyone still in (dropped players got it when they dropped)
    size_t place = 0;
    for (auto& [a, w, l] : st) {
        if (t.dropped.count(a)) continue;
        if (place < t.prizes.size() && !t.prizes[place].empty())
            give_prize(a, t.prizes[place], t.title + " tournament prize");
        ++place;
    }
    if (!t.guaranteed.empty())
        for (uint32_t a : t.players)
            if (!t.dropped.count(a)) give_prize(a, t.guaranteed, t.title + " tournament entry prize");
    log("    *** tournament " + std::to_string(t.group) + " finished, winner " + t.names[std::get<0>(st[0])]);
}

void Server::tourney_send(Tourney& t, const std::vector<Bytes>& frames) {
    for (uint32_t a : t.players)
        if (!t.dropped.count(a))
            for (auto& f : frames) send_to(a, f);
}

// The client leaves the group its game was launched on when the game ends;
// a player of a running tournament stays a member.
bool Server::tourney_keeps_member(int group, uint32_t account) {
    auto it = tourneys_.find(group);
    if (it == tourneys_.end() || it->second.done) return false;
    auto& p = it->second.players;
    return std::find(p.begin(), p.end(), account) != p.end();
}

// ---------------------------------------------------------------------------
// Dropping.  The Tournaments screen's "Drop from Tournament" button sends
//   LobbyCommand_Concede (298, 3 headers): accountID (sent as 0), int.
// The player is out of later pairings and keeps their standing; a game in
// progress is lost.  A disconnect drops too.
// ---------------------------------------------------------------------------
void Server::h_lobby_concede(Session& s, Reader& r) {
    r.headers(3);
    uint32_t account = r.u();
    if (account && account != s.account) return log("    Concede for another account, ignored");
    Tourney* t = nullptr;
    for (auto& [gid, x] : tourneys_)
        if (!x.done && !x.dropped.count(s.account) &&
            std::find(x.players.begin(), x.players.end(), s.account) != x.players.end())
            t = &x;
    log("    Concede (drop) " + s.user + " -> " + (t ? "tournament " + std::to_string(t->group) : "no running tournament"));
    if (!t) return;
    forfeit_game(s.account, "dropped");
    tourney_drop(*t, s.account);
}

// A disconnect keeps the player in the tournament for LON_RECONNECT_WAIT
// seconds (a running game-server game keeps their seat as well, see
// lose_player); not back by then, or still away when the next round is
// paired: dropped.  LON_RECONNECT_WAIT=0: dropped at once.
void Server::tourney_disconnect(uint32_t account) {
    for (auto& [gid, t] : tourneys_) {
        bool was_waiting = t.waiting.erase(account) > 0;
        if (t.done || t.dropped.count(account) ||
            std::find(t.players.begin(), t.players.end(), account) == t.players.end())
            continue;
        if (cfg_.reconnect_wait <= 0) {
            log("    tournament " + std::to_string(gid) + ": " + name_of(account) + " disconnected: dropped");
            tourney_drop(t, account);
            continue;
        }
        static int gen = 0;
        int mine = ++gen;
        t.offline[account] = mine;
        log("    tournament " + std::to_string(gid) + ": " + name_of(account) + " disconnected; kept for " +
            std::to_string(static_cast<int>(cfg_.reconnect_wait)) + " s");
        int group = gid;
        after(cfg_.reconnect_wait, [this, group, account, mine] {
            auto it = tourneys_.find(group);
            if (it == tourneys_.end()) return;
            Tourney& t = it->second;
            auto o = t.offline.find(account);
            if (o == t.offline.end() || o->second != mine) return;
            t.offline.erase(o);
            if (t.done || t.dropped.count(account)) return;
            log("    tournament " + std::to_string(group) + ": " + name_of(account) + " did not come back: dropped");
            tourney_drop(t, account);
        });
        if (was_waiting) tourney_check_round(t);   // it was the last one on an end screen
    }
}

// Logged in again while its tournament runs: a member of the tournament
// group again, with the tournament's state; resume_game puts it back into
// its game, if that still runs.
void Server::tourney_reconnect(Session& s) {
    for (auto& [gid, t] : tourneys_) {
        if (!t.offline.erase(s.account) || t.done || t.dropped.count(s.account)) continue;
        bool in_game = active_game_.count(s.account) > 0;
        log("    tournament " + std::to_string(gid) + ": " + s.user + " is back" + (in_game ? " (game running)" : ""));
        add_member(gid, s.account, cfg_.tourney_role);
        broadcast({join_frame(s.account, gid, cfg_.tourney_role, s.user)});
        if (cfg_.tourney_cld && !in_game) send(s, change_lobby_display(s.account, TOURNAMENT_LOBBY));
        send(s, update_tournament(t));
        send(s, set_tournament(t, in_game ? cfg_.tourney_round_seconds : 0));
    }
}

void Server::tourney_drop(Tourney& t, uint32_t account) {
    std::string name = t.names[account];
    t.dropped.insert(account);
    t.waiting.erase(account);
    if (!t.guaranteed.empty())   // paid the entry fee: the guaranteed prize is theirs anyway
        give_prize(account, t.guaranteed, t.title + " tournament entry prize");
    send_to(account, info_enum(INFO_DROPPED_YOU, {v_str(t.title)}));
    send_to(account, set_tournament(t, 0));
    tourney_send(t, {info_enum(INFO_DROPPED_OTHER, {v_str(name), v_str(t.title)})});
    remove_member(t.group, account);
    broadcast({leave_frame(account, t.group)});
    tourney_check_round(t);
}

}  // namespace lon
