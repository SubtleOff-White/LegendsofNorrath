#include "net.h"

#include <arpa/inet.h>
#include <cerrno>
#include <cstring>
#include <fcntl.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <sys/epoll.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#include <openssl/err.h>
#include <openssl/evp.h>
#include <openssl/pem.h>
#include <openssl/ssl.h>
#include <openssl/x509.h>

#include <vector>

#include "log.h"

namespace lon {

static constexpr size_t MAX_FRAME = 16 << 20;

static void nonblock(int fd) { fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK); }

Net::~Net() {
    if (ssl_ctx_) SSL_CTX_free(ssl_ctx_);
}

static std::string ssl_errors() {
    std::string out;
    while (unsigned long e = ERR_get_error()) {
        char buf[256];
        ERR_error_string_n(e, buf, sizeof buf);
        out += (out.empty() ? "" : "; ") + std::string(buf);
    }
    return out.empty() ? "unknown error" : out;
}

bool Net::enable_tls(const TlsConfig& cfg) {
    SSL_CTX* ctx = SSL_CTX_new(TLS_server_method());
    SSL_CTX_set_min_proto_version(ctx, TLS1_2_VERSION);
    // TLS 1.3 sends tickets after the handshake, which older Schannel (the
    // host's TLS on Windows/Wine) reports as renegotiation; 1.2 is plenty.
    SSL_CTX_set_max_proto_version(ctx, TLS1_2_VERSION);
    SSL_CTX_set_options(ctx, SSL_OP_NO_RENEGOTIATION | SSL_OP_CIPHER_SERVER_PREFERENCE);
    if (SSL_CTX_use_certificate_chain_file(ctx, cfg.cert.c_str()) != 1 ||
        SSL_CTX_use_PrivateKey_file(ctx, cfg.key.c_str(), SSL_FILETYPE_PEM) != 1 || SSL_CTX_check_private_key(ctx) != 1) {
        log("tls: can't load " + cfg.cert + " / " + cfg.key + ": " + ssl_errors());
        SSL_CTX_free(ctx);
        return false;
    }
    if (X509* x = SSL_CTX_get0_certificate(ctx)) {
        unsigned char md[EVP_MAX_MD_SIZE];
        unsigned n = 0;
        X509_digest(x, EVP_sha256(), md, &n);
        static const char d[] = "0123456789abcdef";
        std::string fp;
        for (unsigned k = 0; k < n; ++k) fp += {d[md[k] >> 4], d[md[k] & 15]};
        log("tls: certificate " + cfg.cert + ", SHA-256 " + fp + " (LoNHost --tls-pin=" + fp + ")");
    }
    ssl_ctx_ = ctx;
    tls_required_ = cfg.required;
    log(std::string("tls: on") + (cfg.required ? ", plaintext refused" : ", plaintext still accepted"));
    return true;
}

bool Net::listen(const std::string& addr, int port, bool framed, bool tls) {
    framed_[port] = framed;
    tls_ports_[port] = tls && ssl_ctx_;
    if (ep_ < 0) ep_ = epoll_create1(EPOLL_CLOEXEC);
    int fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    sockaddr_in sa{};
    sa.sin_family = AF_INET;
    sa.sin_port = htons(port);
    inet_pton(AF_INET, addr.c_str(), &sa.sin_addr);
    if (bind(fd, reinterpret_cast<sockaddr*>(&sa), sizeof sa) || ::listen(fd, 64)) {
        log("can't listen on " + addr + ":" + std::to_string(port) + ": " + strerror(errno));
        close(fd);
        return false;
    }
    nonblock(fd);
    epoll_event ev{};
    ev.events = EPOLLIN;
    ev.data.fd = fd;
    epoll_ctl(ep_, EPOLL_CTL_ADD, fd, &ev);
    listeners_[fd] = port;
    log("listening on " + addr + ":" + std::to_string(port));
    return true;
}

Conn* Net::find(uint64_t id) {
    auto it = conns_.find(id);
    return it == conns_.end() || it->second->fd < 0 ? nullptr : it->second.get();
}

void Net::accept_on(int lfd, int port) {
    for (;;) {
        sockaddr_in sa{};
        socklen_t len = sizeof sa;
        int fd = accept4(lfd, reinterpret_cast<sockaddr*>(&sa), &len, SOCK_CLOEXEC | SOCK_NONBLOCK);
        if (fd < 0) return;
        int one = 1;
        setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
        auto c = std::make_unique<Conn>();
        c->id = next_id_++;
        c->fd = fd;
        c->kind = port;
        c->framed = framed_[port];
        c->tls = tls_ports_[port] ? 0 : 1;
        char ip[INET_ADDRSTRLEN];
        inet_ntop(AF_INET, &sa.sin_addr, ip, sizeof ip);
        c->peer = std::string(ip) + ":" + std::to_string(ntohs(sa.sin_port));
        epoll_event ev{};
        ev.events = EPOLLIN;
        ev.data.fd = fd;
        epoll_ctl(ep_, EPOLL_CTL_ADD, fd, &ev);
        by_fd_[fd] = c->id;
        Conn& ref = *c;
        conns_[c->id] = std::move(c);
        if (on_open) on_open(ref);
    }
}

void Net::read_from(Conn& c) {
    uint8_t buf[65536];
    for (;;) {
        ssize_t n = recv(c.fd, buf, sizeof buf, 0);
        if (n > 0) {
            if (c.tls == 0) {   // first bytes: TLS handshake or a plain frame?
                if (buf[0] == 0x16) {
                    c.tls = 2;
                    c.ssl = SSL_new(ssl_ctx_);
                    SSL_set_bio(c.ssl, BIO_new(BIO_s_mem()), BIO_new(BIO_s_mem()));
                    SSL_set_accept_state(c.ssl);
                } else if (tls_required_) {
                    log("conn " + std::to_string(c.id) + " " + c.peer + ": plaintext refused (LON_TLS_REQUIRED)");
                    drop(c);
                    return;
                } else {
                    c.tls = 1;
                }
            }
            if (c.tls == 2) {
                tls_input(c, buf, static_cast<size_t>(n));
                if (c.fd < 0) return;
            } else {
                c.in.insert(c.in.end(), buf, buf + n);
            }
            continue;
        }
        if (n == 0 || (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR)) {
            drop(c);
            return;
        }
        break;
    }
    uint64_t id = c.id;
    if (!c.framed) {
        Bytes data;
        data.swap(c.in);
        if (on_raw) on_raw(c, data);
        return;
    }
    size_t pos = 0;
    while (c.in.size() - pos >= 4) {
        const uint8_t* p = c.in.data() + pos;
        size_t len = size_t(p[0]) << 24 | size_t(p[1]) << 16 | size_t(p[2]) << 8 | p[3];
        if (len > MAX_FRAME) {
            log("conn " + std::to_string(c.id) + ": frame of " + std::to_string(len) + " bytes, dropping");
            drop(c);
            return;
        }
        if (c.in.size() - pos < 4 + len) break;
        Bytes payload(p + 4, p + 4 + len);
        pos += 4 + len;
        if (on_message) on_message(c, payload);
        if (!find(id)) return;   // handler dropped it
    }
    c.in.erase(c.in.begin(), c.in.begin() + pos);
}

// Ciphertext in -> plaintext appended to c.in (handshake replies queued).
void Net::tls_input(Conn& c, const uint8_t* p, size_t n) {
    BIO_write(SSL_get_rbio(c.ssl), p, static_cast<int>(n));
    uint8_t buf[16384];
    for (;;) {
        int r = SSL_read(c.ssl, buf, sizeof buf);
        if (r > 0) {
            c.in.insert(c.in.end(), buf, buf + r);
            continue;
        }
        int e = SSL_get_error(c.ssl, r);
        if (e == SSL_ERROR_WANT_READ || e == SSL_ERROR_WANT_WRITE) break;
        if (e != SSL_ERROR_ZERO_RETURN)
            log("conn " + std::to_string(c.id) + " " + c.peer + ": tls error: " + ssl_errors());
        tls_pump(c);   // an alert, if any
        flush(c);
        if (c.fd >= 0) drop(c);
        return;
    }
    tls_pump(c);
    flush(c);
}

void Net::tls_pump(Conn& c) {
    BIO* w = SSL_get_wbio(c.ssl);
    uint8_t buf[16384];
    for (int r; (r = BIO_read(w, buf, sizeof buf)) > 0;) c.out.insert(c.out.end(), buf, buf + r);
}

void Net::send(Conn& c, const Bytes& frame) {
    if (c.fd < 0 || c.dead) return;
    if (c.tls == 2) {
        if (!frame.empty() && SSL_write(c.ssl, frame.data(), static_cast<int>(frame.size())) <= 0) {
            log("conn " + std::to_string(c.id) + ": tls write failed: " + ssl_errors());
            fail(c);
            return;
        }
        tls_pump(c);
    } else {
        c.out.insert(c.out.end(), frame.begin(), frame.end());
    }
    flush(c);
}

void Net::close_after_flush(Conn& c) {
    c.closing = true;
    flush(c);
}

void Net::flush(Conn& c) {
    if (c.fd < 0 || c.dead) return;
    while (c.out_off < c.out.size()) {
        ssize_t n = ::send(c.fd, c.out.data() + c.out_off, c.out.size() - c.out_off, MSG_NOSIGNAL);
        if (n > 0) {
            c.out_off += n;
            continue;
        }
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) break;
        fail(c);
        return;
    }
    if (c.out_off == c.out.size()) {
        c.out.clear();
        c.out_off = 0;
        if (c.closing) {
            fail(c);
            return;
        }
    } else if (c.out_off > (1 << 20)) {
        c.out.erase(c.out.begin(), c.out.begin() + c.out_off);
        c.out_off = 0;
    }
    update_events(c);
}

void Net::update_events(Conn& c) {
    bool want = c.out_off < c.out.size();
    if (want == c.want_write) return;
    c.want_write = want;
    epoll_event ev{};
    ev.events = EPOLLIN | (want ? uint32_t(EPOLLOUT) : 0u);
    ev.data.fd = c.fd;
    epoll_ctl(ep_, EPOLL_CTL_MOD, c.fd, &ev);
}

void Net::drop(Conn& c) {
    if (c.fd < 0) return;
    uint64_t id = c.id;
    epoll_ctl(ep_, EPOLL_CTL_DEL, c.fd, nullptr);
    close(c.fd);
    if (c.ssl) {
        SSL_free(c.ssl);
        c.ssl = nullptr;
    }
    by_fd_.erase(c.fd);
    c.fd = -1;
    if (on_close) on_close(c);
    auto it = conns_.find(id);
    graveyard_.push_back(std::move(it->second));
    conns_.erase(it);
}

void Net::fail(Conn& c) {
    if (c.fd < 0 || c.dead) return;
    c.dead = true;
    failed_.push_back(c.id);
}

void Net::drop_failed() {
    while (!failed_.empty()) {   // a drop's on_close may fail more connections
        std::vector<uint64_t> ids;
        ids.swap(failed_);
        for (uint64_t id : ids)
            if (Conn* c = find(id)) drop(*c);
    }
}

static double now() {
    timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec / 1e9;
}

void Net::run() {
    std::vector<epoll_event> evs(64);
    double next_tick = now() + 1;
    while (running_) {
        int timeout = static_cast<int>((next_tick - now()) * 1000);
        int n = epoll_wait(ep_, evs.data(), static_cast<int>(evs.size()), timeout < 0 ? 0 : timeout);
        for (int k = 0; k < n; ++k) {
            int fd = evs[k].data.fd;
            if (auto l = listeners_.find(fd); l != listeners_.end()) {
                accept_on(fd, l->second);
                continue;
            }
            auto it = by_fd_.find(fd);
            if (it == by_fd_.end()) continue;
            uint64_t id = it->second;
            if (evs[k].events & (EPOLLERR | EPOLLHUP) && !(evs[k].events & EPOLLIN)) {
                if (Conn* c = find(id)) drop(*c);
                continue;
            }
            if (Conn* c = find(id); c && (evs[k].events & EPOLLOUT)) flush(*c);
            if (Conn* c = find(id); c && (evs[k].events & EPOLLIN)) read_from(*c);
            drop_failed();
        }
        drop_failed();
        graveyard_.clear();
        if (now() >= next_tick) {
            next_tick = now() + 1;
            if (on_tick) on_tick();
            drop_failed();
            graveyard_.clear();
        }
    }
}

}  // namespace lon
