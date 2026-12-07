#include "wire.h"

#include <cstdio>
#include <unordered_map>

namespace lon {

std::string class_name(int id) {
    static const std::unordered_map<int, const char*> names = {
#define X(id, name, ident) {id, name},
#include "class_ids.inc"
#undef X
    };
    auto it = names.find(id);
    return it != names.end() ? it->second : "class#" + std::to_string(id);
}

Writer& Writer::u(uint32_t v) {
    uint8_t neg = 0;
    if (~v < v) {
        v = ~v;
        neg = 1;
    }
    uint8_t extra[4];
    int n = 0;
    for (uint32_t rest = v >> 4; rest && n < 4; rest >>= 8) extra[n++] = rest & 0xff;
    buf.push_back(static_cast<uint8_t>((v & 0xf) | neg << 4 | n << 5));
    buf.insert(buf.end(), extra, extra + n);
    return *this;
}

Writer& Writer::s(const std::string& v) {
    u(static_cast<uint32_t>(v.size()));
    buf.insert(buf.end(), v.begin(), v.end());
    buf.push_back(0);
    return *this;
}

Writer& Writer::headers(int class_id, int version, int count) {
    for (int k = 0; k < count; ++k) header(class_id, version);
    return *this;
}

Bytes Writer::frame() const {
    Bytes out;
    out.reserve(buf.size() + 4);
    uint32_t n = static_cast<uint32_t>(buf.size());
    out.push_back(n >> 24);
    out.push_back(n >> 16);
    out.push_back(n >> 8);
    out.push_back(n);
    out.insert(out.end(), buf.begin(), buf.end());
    return out;
}

uint8_t Reader::byte() {
    if (pos >= n_) throw WireError("read past end of message");
    return p_[pos++];
}

uint32_t Reader::u() {
    uint8_t b0 = byte();
    uint64_t v = b0 & 0xf;
    int n = b0 >> 5;
    if (n > 4) throw WireError("bad compact int");
    for (int k = 0; k < n; ++k) v += static_cast<uint64_t>(byte()) << (4 + 8 * k);
    uint32_t r = static_cast<uint32_t>(v);
    return (b0 & 0x10) ? ~r : r;
}

std::string Reader::s() {
    uint32_t n = u();
    if (n + 1 > left()) throw WireError("string past end of message");
    std::string out(reinterpret_cast<const char*>(p_ + pos), n);
    pos += n + 1;   // skip the NUL
    return out;
}

int Reader::headers(int count) {
    int version = 0;
    for (int k = 0; k < count; ++k) version = header().second;
    return version;
}

Bytes Reader::take(size_t n) {
    if (n > left()) throw WireError("blob past end of message");
    Bytes out(p_ + pos, p_ + pos + n);
    pos += n;
    return out;
}

int peek_class(const uint8_t* p, size_t n) {
    Reader r(p, n);
    return r.i();
}

static void value_header(Writer& w, ValueType t) { w.header(cls::ValueData, 4).i(t).i(0); }

void write_value_int(Writer& w, ValueType type, int32_t v) {
    value_header(w, type);
    w.i(v);
}

void write_value_str(Writer& w, const std::string& v) {
    value_header(w, VT_STR);
    w.s(v);
}

void write_value_strs(Writer& w, const std::vector<std::string>& v) {
    value_header(w, VT_STRS);
    w.i(static_cast<int32_t>(v.size()));
    for (auto& s : v) w.s(s);
}

void write_value_ints(Writer& w, const std::vector<int32_t>& v) {
    value_header(w, VT_INTS);
    w.i(static_cast<int32_t>(v.size()));
    for (int32_t x : v) w.i(x);
}

void skip_value_data(Reader& r) {
    r.header();
    int type = r.i();
    r.i();   // flag
    switch (type) {
    case VT_BOOL:
    case VT_INT: r.u(); return;
    case VT_STR: r.s(); return;
    case VT_INTS: for (uint32_t n = r.u(); n; --n) r.u(); return;
    case VT_STRS: for (uint32_t n = r.u(); n; --n) r.s(); return;
    case VT_LIST: for (uint32_t n = r.u(); n; --n) skip_value_data(r); return;
    case VT_INTMAP: for (uint32_t n = r.u(); n; --n) { r.u(); r.u(); } return;
    case VT_VALMAP: for (uint32_t n = r.u(); n; --n) { r.u(); skip_value_data(r); } return;
    }
    throw WireError("ValueData type " + std::to_string(type) + " not decoded");
}

PropEntries read_property_entries(Reader& r) {
    r.header();
    PropEntries out;
    for (uint32_t n = r.u(); n; --n) {
        int32_t key = r.i();
        size_t start = r.pos;
        skip_value_data(r);
        out[key] = Bytes(r.data() + start, r.data() + r.pos);
    }
    return out;
}

Bytes build_property_set(const PropEntries& e) {
    Writer w;
    w.header(cls::PropertySet, 1).i(static_cast<int32_t>(e.size()));
    for (auto& [k, v] : e) w.i(k).raw(v);
    return w.buf;
}

std::string hexdump(const uint8_t* p, size_t n, size_t limit) {
    std::string out;
    char line[128];
    for (size_t i = 0; i < n && i < limit; i += 16) {
        int k = snprintf(line, sizeof line, "      %04zx  ", i);
        for (size_t j = 0; j < 16; ++j)
            k += i + j < n ? snprintf(line + k, sizeof line - k, "%02x ", p[i + j])
                           : snprintf(line + k, sizeof line - k, "   ");
        line[k++] = ' ';
        for (size_t j = 0; j < 16 && i + j < n; ++j) line[k++] = (p[i + j] >= 32 && p[i + j] < 127) ? p[i + j] : '.';
        line[k] = 0;
        out += line;
        out += '\n';
    }
    if (n > limit) out += "      ... (" + std::to_string(n - limit) + " more bytes)\n";
    if (!out.empty()) out.pop_back();
    return out;
}

}  // namespace lon
