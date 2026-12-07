// Legends of Norrath wire format (port of tools/lonproto.py; see NOTES.md "Wire protocol").
//
// Frame:   4-byte big-endian payload length, then the payload.
// Payload: one serialized object.  Each class level writes a header
//          (compact classID, compact version; always the most-derived class's
//          values), base classes' fields first.
// Compact int: byte0 = low nibble | neg<<4 | extraBytes<<5, then extraBytes
//          little-endian bytes holding value>>4; neg = stored value is ~real.
// String:  compact length, the bytes, a NUL.
#pragma once

#include <cstdint>
#include <map>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace lon {

using Bytes = std::vector<uint8_t>;

namespace cls {
#define X(id, name, ident) constexpr int ident = id;
#include "class_ids.inc"
#undef X
}  // namespace cls

// Class name for logs ("class#N" when unknown).
std::string class_name(int id);

struct WireError : std::runtime_error {
    using std::runtime_error::runtime_error;
};

class Writer {
public:
    Writer& i(int32_t v) { return u(static_cast<uint32_t>(v)); }
    Writer& u(uint32_t v);
    Writer& b(bool v) { return u(v ? 1 : 0); }
    Writer& s(const std::string& v);
    Writer& header(int class_id, int version = 1) { return i(class_id).i(version); }
    // `count` identical headers (a command with N class levels).
    Writer& headers(int class_id, int version, int count);
    Writer& raw(const Bytes& data) { buf.insert(buf.end(), data.begin(), data.end()); return *this; }
    Writer& raw(const uint8_t* p, size_t n) { buf.insert(buf.end(), p, p + n); return *this; }
    // Length-prefixed frame of what was written.
    Bytes frame() const;

    Bytes buf;
};

class Reader {
public:
    explicit Reader(const Bytes& data, size_t start = 0) : pos(start), p_(data.data()), n_(data.size()) {}
    Reader(const uint8_t* p, size_t n) : p_(p), n_(n) {}

    uint32_t u();
    int32_t i() { return static_cast<int32_t>(u()); }
    bool b() { return u() != 0; }
    std::string s();
    std::pair<int, int> header() { int c = i(); int v = i(); return {c, v}; }
    // Skips `count` headers, returns the version of the last one.
    int headers(int count);
    Bytes take(size_t n);
    size_t left() const { return n_ - pos; }
    const uint8_t* data() const { return p_; }

    size_t pos = 0;

private:
    uint8_t byte();
    const uint8_t* p_;
    size_t n_;
};

// Class ID of a payload (its first header).
int peek_class(const uint8_t* p, size_t n);
inline int peek_class(const Bytes& b) { return peek_class(b.data(), b.size()); }

// ValueData (22, written as v4): type, an ignored int, then the value.
// Types: 1 bool, 2 int, 3 string, 6 int list, 7 string list, 8 ValueData list,
// 13 int->int map, 14 int->ValueData map.
enum ValueType { VT_BOOL = 1, VT_INT = 2, VT_STR = 3, VT_INTS = 6, VT_STRS = 7, VT_LIST = 8,
                 VT_INTMAP = 13, VT_VALMAP = 14 };

void write_value_int(Writer& w, ValueType type, int32_t v);   // VT_BOOL / VT_INT
void write_value_str(Writer& w, const std::string& v);
void write_value_strs(Writer& w, const std::vector<std::string>& v);
void write_value_ints(Writer& w, const std::vector<int32_t>& v);
// Skips one ValueData (any decodable type); throws WireError otherwise.
void skip_value_data(Reader& r);

// PropertySet (23, v1): count, then (int key, ValueData).  Kept as raw
// ValueData bytes per key, so value types we can't decode survive a merge.
using PropEntries = std::map<int32_t, Bytes>;
PropEntries read_property_entries(Reader& r);   // reads the header too
Bytes build_property_set(const PropEntries& e);  // header included, no null flag

std::string hexdump(const uint8_t* p, size_t n, size_t limit = 1024);

}  // namespace lon
