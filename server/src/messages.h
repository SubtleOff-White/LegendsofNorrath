// Message builders shared by server.cpp, games.cpp and tourney.cpp.
#pragma once

#include <cstdint>
#include <string>
#include <vector>

#include "wire.h"

namespace lon {

Bytes join_frame(uint32_t account, int group, int role, const std::string& name, int gender = 0);
Bytes leave_frame(uint32_t account, int group);
Bytes change_lobby_display(uint32_t account, int group);
// A client's command (minus the routing prefix) framed unchanged.
Bytes reframe(const Reader& r);
// EQMatchCommand_LaunchGame / EQGameCommand_SetupGame (games.cpp).
Bytes launch_game_frame(uint32_t account, int group);
Bytes setup_game_frame(int player, int game, const std::vector<uint32_t>& players, const PropEntries& props);
// "[a, b, c]" of account IDs, for log lines (games.cpp).
std::string list_str(const std::vector<uint32_t>& v);
// LobbyCommand_GameServiceError: a modal error box with message `type - 1`.
enum { GSE_CONNECTION = 2, GSE_LOGIN = 3, GSE_LOST_SERVICE = 4, GSE_TOURNEY_ALREADY = 21, GSE_NO_FEE = 22, GSE_BAD_PASSWORD = 23,
       GSE_MATCH_FULL = 24, GSE_IN_TOURNEY = 25, GSE_GS_CRASHED = 26, GSE_GS_STOPPED = 27,
       GSE_ALL_DOWN = 28 };
Bytes game_service_error(uint32_t account, int group, int type, const std::string& why = "");
// ValueData objects (tourney.cpp)
Bytes v_int(int32_t v);
Bytes v_str(const std::string& v);
// LobbyCommand_InfoEnumMessage: one of the client's own texts (WAMessageFactory
// enum, shown in the current lobby's chat), up to two ValueData args.
Bytes info_enum(int msg, const std::vector<Bytes>& args = {});

}  // namespace lon
