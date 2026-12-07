#include "log.h"

#include <cstdio>
#include <cstdlib>
#include <ctime>

namespace lon {

static FILE* g_file = nullptr;

void log_open(const std::string& path) {
    if (!path.empty()) g_file = fopen(path.c_str(), "a");
    if (!path.empty() && !g_file) perror(path.c_str());
}

void log(const std::string& msg) {
    char ts[16];
    time_t t = time(nullptr);
    strftime(ts, sizeof ts, "%H:%M:%S", localtime(&t));
    printf("%s %s\n", ts, msg.c_str());
    fflush(stdout);
    if (g_file) {
        fprintf(g_file, "%s %s\n", ts, msg.c_str());
        fflush(g_file);
    }
}

bool log_hexdumps() {
    static const bool on = [] { const char* v = getenv("LON_HEXDUMP"); return v && *v && *v != '0'; }();
    return on;
}

}  // namespace lon
