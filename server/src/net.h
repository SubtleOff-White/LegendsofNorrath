// Single-threaded epoll loop: listening sockets, framed connections with
// buffered non-blocking writes, and a once-a-second tick.
#pragma once

#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <string>
#include <vector>

#include "wire.h"

struct ssl_st;
struct ssl_ctx_st;

namespace lon {

struct Conn {
    uint64_t id = 0;
    int fd = -1;
    int kind = 0;          // which listener accepted it (the port)
    std::string peer;
    Bytes in, out;
    size_t out_off = 0;
    bool framed = true;    // false: raw bytes to on_raw (the launcher control port)
    bool closing = false;  // close once `out` is flushed
    bool want_write = false;
    bool dead = false;     // a write failed or it closed after a flush: dropped by the event loop
    // TLS (listeners with tls on): decided by the first byte the client sends
    // (0x16 = a TLS handshake record; our plain frames start with a length's
    // high byte, 0).  tls 0 undecided, 1 plain, 2 TLS.
    int tls = 0;
    ssl_st* ssl = nullptr;
};

// TLS settings for Net::enable_tls.
struct TlsConfig {
    std::string cert, key;   // PEM files
    bool required = false;   // refuse plaintext connections
};

class Net {
public:
    std::function<void(Conn&)> on_open, on_close;
    std::function<void(Conn&, const Bytes& payload)> on_message;
    std::function<void(Conn&, const Bytes& data)> on_raw;   // unframed listeners
    std::function<void()> on_tick;   // about once a second

    ~Net();
    bool listen(const std::string& addr, int port, bool framed = true, bool tls = false);
    // Loads the certificate + key; listeners opened with tls=true then take
    // TLS and (unless required) plain connections.  Logs the certificate's
    // SHA-256 fingerprint (what LoNHost --tls-pin= wants).
    bool enable_tls(const TlsConfig& cfg);
    void run();
    void stop() { running_ = false; }
    void send(Conn& c, const Bytes& frame);   // or raw bytes on an unframed connection
    void shutdown(Conn& c) { fail(c); }   // dropped after the current event pass
    void close_after_flush(Conn& c);
    Conn* find(uint64_t id);

private:
    void accept_on(int lfd, int port);
    void read_from(Conn& c);
    void flush(Conn& c);
    void update_events(Conn& c);
    void drop(Conn& c);
    // Writes happen inside the server's handlers (often while it loops over its
    // sessions/groups), so a failed write must not run on_close right there:
    // the connection is marked and dropped by run() after the current pass.
    void fail(Conn& c);
    void drop_failed();
    void tls_input(Conn& c, const uint8_t* p, size_t n);
    void tls_pump(Conn& c);   // move TLS output into c.out

    int ep_ = -1;
    bool running_ = true;
    uint64_t next_id_ = 1;
    std::map<int, int> listeners_;                    // fd -> port
    std::map<int, bool> framed_;                      // port -> framed
    std::map<int, bool> tls_ports_;                   // port -> TLS offered
    ssl_ctx_st* ssl_ctx_ = nullptr;
    bool tls_required_ = false;
    std::map<uint64_t, std::unique_ptr<Conn>> conns_; // id -> conn
    std::map<int, uint64_t> by_fd_;
    std::vector<std::unique_ptr<Conn>> graveyard_;
    std::vector<uint64_t> failed_;                    // fail()ed, waiting for drop_failed()   // dropped, freed after the event pass
};

}  // namespace lon
