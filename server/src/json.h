// Just enough JSON for the launcher control port (tools/gs_launcher.py):
// one object per line, values = strings, numbers, bools, null, arrays.
#pragma once

#include <map>
#include <optional>
#include <string>
#include <vector>

namespace lon {

struct Json {
    enum Type { Null, Bool, Number, String, Array, Object } type = Null;
    bool b = false;
    double n = 0;
    std::string s;
    std::vector<Json> a;
    std::map<std::string, Json> o;

    const Json* get(const std::string& key) const {
        auto it = o.find(key);
        return type == Object && it != o.end() ? &it->second : nullptr;
    }
    std::string str(const std::string& key) const {
        const Json* v = get(key);
        return v && v->type == String ? v->s : "";
    }
};

std::optional<Json> json_parse(const std::string& text);
std::string json_quote(const std::string& s);

}  // namespace lon
