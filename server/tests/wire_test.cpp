// Driven by tests/wire_check.py.  Reads commands from stdin, one per line:
//   enc_int N       -> hex of the compact int
//   enc_str TEXT    -> hex of the string
//   enc_strs A,B,.. -> hex of a ValueData string list
//   dec_int HEX     -> decoded int (signed)
//   props FILE      -> hex of the PropertySet re-built from its parsed entries
#include <cstdio>
#include <fstream>
#include <iostream>
#include <iterator>
#include <sstream>
#include <string>

#include "wire.h"

using namespace lon;

static std::string tohex(const Bytes& b) {
    std::string s;
    char t[3];
    for (auto c : b) snprintf(t, 3, "%02x", c), s += t;
    return s;
}

int main() {
    std::string line;
    while (std::getline(std::cin, line)) {
        auto sp = line.find(' ');
        std::string cmd = line.substr(0, sp), arg = sp == std::string::npos ? "" : line.substr(sp + 1);
        Writer w;
        try {
            if (cmd == "enc_int") {
                w.u(static_cast<uint32_t>(std::stoll(arg)));
            } else if (cmd == "enc_str") {
                w.s(arg);
            } else if (cmd == "enc_strs") {
                std::vector<std::string> v;
                for (size_t a = 0;;) {
                    size_t b = arg.find(',', a);
                    v.push_back(arg.substr(a, b - a));
                    if (b == std::string::npos) break;
                    a = b + 1;
                }
                write_value_strs(w, v);
            } else if (cmd == "dec_int") {
                Bytes b;
                for (size_t k = 0; k + 1 < arg.size(); k += 2) b.push_back(std::stoi(arg.substr(k, 2), nullptr, 16));
                Reader r(b);
                std::cout << r.i() << "\n";
                continue;
            } else if (cmd == "props") {
                std::ifstream f(arg, std::ios::binary);
                Bytes b((std::istreambuf_iterator<char>(f)), {});
                Reader r(b);
                w.buf = build_property_set(read_property_entries(r));
            }
        } catch (const std::exception& e) {
            std::cout << "error " << e.what() << "\n";
            continue;
        }
        std::cout << tohex(w.buf) << "\n";
    }
}
