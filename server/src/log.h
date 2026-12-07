// Timestamped log to stdout and an optional file (like fake_server.py's log()).
#pragma once

#include <string>

namespace lon {

void log_open(const std::string& path);   // empty = stdout only
void log(const std::string& msg);
// Hex dumps of every message are only written with LON_HEXDUMP=1.
bool log_hexdumps();

}  // namespace lon
