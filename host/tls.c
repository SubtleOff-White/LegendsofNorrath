/*
 * tls.c - TLS for the game's server connections (LoNHost --tls / --tls-pin=)
 *
 * The DLL does its own networking (WS2_32, non-blocking sockets + select)
 * and speaks plain TCP.  We hook only its `connect` import: for each server
 * connection the host opens its own TCP connection to the real address, does
 * the TLS handshake there with Schannel (Windows' TLS; Wine implements it
 * with GnuTLS) and checks the server's certificate, and only then lets the
 * DLL's socket connect -- to a loopback socket the host owns.  A relay
 * thread per connection then moves bytes: plaintext from the DLL is
 * encrypted to the server, the server's records are decrypted for the DLL.
 * The DLL's own socket handling (select, ioctlsocket, recv/send) stays
 * untouched.  If the handshake or the certificate check fails, connect
 * fails with WSAECONNREFUSED, as if the server were down.
 *
 * Certificate check: --tls-pin=HEX accepts exactly the certificate whose
 * SHA-256 (of the DER encoding) is HEX -- for a self-signed server
 * certificate (lon_server logs it at startup; server/tools/make_cert.sh
 * prints it).  Plain --tls verifies the chain against the system's trusted
 * roots and the --server= name instead (a CA-signed certificate).
 */
#define _WIN32_WINNT 0x0600
#define SECURITY_WIN32
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <wincrypt.h>
#include <security.h>
#include <schannel.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "tls.h"

static tls_log_fn tlog;
static char g_target[256];          /* server name: SNI + chain name check */
static unsigned char g_pin[32];
static int g_have_pin;
static CredHandle g_cred;
static int g_have_cred;
static CRITICAL_SECTION g_cred_lock;

typedef int (WSAAPI *PFN_connect)(SOCKET, const struct sockaddr *, int);
static PFN_connect real_connect;

#define IN_SIZE (64 * 1024)

typedef struct {
    SOCKET down, up;                /* the DLL's side (loopback), the server */
    CtxtHandle ctx;
    SecPkgContext_StreamSizes sizes;
    char *in;                       /* ciphertext from the server, not yet decrypted */
    int inlen;
    char peer[32];
} relay_t;

static int send_all(SOCKET s, const char *p, int n)
{
    while (n > 0) {
        int r = send(s, p, n, 0);
        if (r <= 0) return 0;
        p += r;
        n -= r;
    }
    return 1;
}

static int hexval(int c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

/* ------------------------------------------------------------------------ */
/* Handshake + certificate check                                             */
/* ------------------------------------------------------------------------ */
static int get_cred(void)
{
    SCHANNEL_CRED sc;
    TimeStamp ts;
    SECURITY_STATUS ss;
    int ok;
    EnterCriticalSection(&g_cred_lock);
    if (!g_have_cred) {
        memset(&sc, 0, sizeof sc);
        sc.dwVersion = SCHANNEL_CRED_VERSION;
        /* we check the certificate ourselves (pin or chain), after the handshake */
        sc.dwFlags = SCH_CRED_NO_DEFAULT_CREDS | SCH_CRED_MANUAL_CRED_VALIDATION;
        ss = AcquireCredentialsHandleA(NULL, (SEC_CHAR *)UNISP_NAME_A, SECPKG_CRED_OUTBOUND, NULL, &sc,
                                       NULL, NULL, &g_cred, &ts);
        if (ss == SEC_E_OK) g_have_cred = 1;
        else tlog("tls: AcquireCredentialsHandle failed 0x%08lx", (unsigned long)ss);
    }
    ok = g_have_cred;
    LeaveCriticalSection(&g_cred_lock);
    return ok;
}

#define ISC_FLAGS (ISC_REQ_SEQUENCE_DETECT | ISC_REQ_REPLAY_DETECT | ISC_REQ_CONFIDENTIALITY | \
                   ISC_REQ_EXTENDED_ERROR | ISC_REQ_ALLOCATE_MEMORY | ISC_REQ_STREAM | \
                   ISC_REQ_MANUAL_CRED_VALIDATION)

/* Runs the client handshake on `s`.  Leftover bytes after the handshake
 * (application data that came early) stay in r->in. */
static int handshake(relay_t *r)
{
    SecBuffer inb[2], outb[1];
    SecBufferDesc ind = { SECBUFFER_VERSION, 2, inb }, outd = { SECBUFFER_VERSION, 1, outb };
    DWORD out_flags;
    TimeStamp ts;
    SECURITY_STATUS ss;
    int need_read = 1;

    outb[0].BufferType = SECBUFFER_TOKEN; outb[0].pvBuffer = NULL; outb[0].cbBuffer = 0;
    ss = InitializeSecurityContextA(&g_cred, NULL, g_target, ISC_FLAGS, 0, 0, NULL, 0,
                                    &r->ctx, &outd, &out_flags, &ts);
    if (ss != SEC_I_CONTINUE_NEEDED) {
        tlog("tls: InitializeSecurityContext (hello) failed 0x%08lx", (unsigned long)ss);
        return 0;
    }
    if (outb[0].cbBuffer && !send_all(r->up, outb[0].pvBuffer, (int)outb[0].cbBuffer)) {
        FreeContextBuffer(outb[0].pvBuffer);
        return 0;
    }
    FreeContextBuffer(outb[0].pvBuffer);
    r->inlen = 0;
    for (;;) {
        if (need_read) {
            int n;
            if (r->inlen >= IN_SIZE) { tlog("tls: handshake message too big"); return 0; }
            n = recv(r->up, r->in + r->inlen, IN_SIZE - r->inlen, 0);
            if (n <= 0) { tlog("tls: server closed the connection during the handshake"); return 0; }
            r->inlen += n;
        }
        inb[0].BufferType = SECBUFFER_TOKEN; inb[0].pvBuffer = r->in; inb[0].cbBuffer = (unsigned long)r->inlen;
        inb[1].BufferType = SECBUFFER_EMPTY; inb[1].pvBuffer = NULL; inb[1].cbBuffer = 0;
        outb[0].BufferType = SECBUFFER_TOKEN; outb[0].pvBuffer = NULL; outb[0].cbBuffer = 0;
        ss = InitializeSecurityContextA(&g_cred, &r->ctx, g_target, ISC_FLAGS, 0, 0, &ind, 0,
                                        NULL, &outd, &out_flags, &ts);
        if (ss == SEC_E_INCOMPLETE_MESSAGE) { need_read = 1; continue; }
        if (outb[0].cbBuffer && outb[0].pvBuffer) {
            int ok = send_all(r->up, outb[0].pvBuffer, (int)outb[0].cbBuffer);
            FreeContextBuffer(outb[0].pvBuffer);
            if (!ok) return 0;
        }
        if (ss != SEC_E_OK && ss != SEC_I_CONTINUE_NEEDED && ss != SEC_I_INCOMPLETE_CREDENTIALS) {
            tlog("tls: handshake failed 0x%08lx", (unsigned long)ss);
            return 0;
        }
        if (inb[1].BufferType == SECBUFFER_EXTRA && inb[1].cbBuffer) {
            memmove(r->in, r->in + r->inlen - inb[1].cbBuffer, inb[1].cbBuffer);
            r->inlen = (int)inb[1].cbBuffer;
            need_read = 0;
        } else {
            r->inlen = 0;
            need_read = 1;
        }
        if (ss == SEC_E_OK) return 1;
        if (ss == SEC_I_INCOMPLETE_CREDENTIALS) need_read = 0;   /* no client cert: go on */
    }
}

static int check_cert(relay_t *r)
{
    PCCERT_CONTEXT cert = NULL;
    SECURITY_STATUS ss = QueryContextAttributesA(&r->ctx, SECPKG_ATTR_REMOTE_CERT_CONTEXT, &cert);
    int ok = 0;
    if (ss != SEC_E_OK || !cert) {
        tlog("tls: no server certificate (0x%08lx)", (unsigned long)ss);
        return 0;
    }
    {
        unsigned char h[32];
        DWORD hl = sizeof h;
        char hex[65];
        int i;
        if (!CryptHashCertificate2(L"SHA256", 0, NULL, cert->pbCertEncoded, cert->cbCertEncoded, h, &hl)) {
            tlog("tls: can't hash the server certificate (%lu)", GetLastError());
            CertFreeCertificateContext(cert);
            return 0;
        }
        for (i = 0; i < 32; i++) sprintf(hex + 2 * i, "%02x", h[i]);
        if (g_have_pin) {
            ok = memcmp(h, g_pin, 32) == 0;
            tlog("tls: %s certificate %s %s", r->peer, hex, ok ? "matches the pin" : "does NOT match --tls-pin");
            CertFreeCertificateContext(cert);
            return ok;
        }
        tlog("tls: %s certificate %s, checking the chain for \"%s\"", r->peer, hex, g_target);
    }
    {
        CERT_CHAIN_PARA para;
        PCCERT_CHAIN_CONTEXT chain = NULL;
        SSL_EXTRA_CERT_CHAIN_POLICY_PARA ssl;
        CERT_CHAIN_POLICY_PARA pp;
        CERT_CHAIN_POLICY_STATUS st;
        WCHAR wname[256];
        memset(&para, 0, sizeof para);
        para.cbSize = sizeof para;
        if (!CertGetCertificateChain(NULL, cert, NULL, cert->hCertStore, &para, 0, NULL, &chain)) {
            tlog("tls: CertGetCertificateChain failed (%lu)", GetLastError());
        } else {
            MultiByteToWideChar(CP_ACP, 0, g_target, -1, wname, 256);
            memset(&ssl, 0, sizeof ssl);
            ssl.cbSize = sizeof ssl;
            ssl.dwAuthType = AUTHTYPE_SERVER;
            ssl.pwszServerName = wname;
            memset(&pp, 0, sizeof pp);
            pp.cbSize = sizeof pp;
            pp.pvExtraPolicyPara = &ssl;
            memset(&st, 0, sizeof st);
            st.cbSize = sizeof st;
            if (!CertVerifyCertificateChainPolicy(CERT_CHAIN_POLICY_SSL, chain, &pp, &st))
                tlog("tls: CertVerifyCertificateChainPolicy failed (%lu)", GetLastError());
            else if (st.dwError)
                tlog("tls: certificate rejected (0x%08lx); a self-signed server needs --tls-pin=", (unsigned long)st.dwError);
            else
                ok = 1;
            CertFreeCertificateChain(chain);
        }
    }
    CertFreeCertificateContext(cert);
    return ok;
}

/* ------------------------------------------------------------------------ */
/* Relay                                                                     */
/* ------------------------------------------------------------------------ */
static int encrypt_send(relay_t *r, const char *p, int n)
{
    SecPkgContext_StreamSizes *z = &r->sizes;
    char *buf = (char *)malloc(z->cbHeader + z->cbMaximumMessage + z->cbTrailer);
    int ok = 1;
    if (!buf) return 0;
    while (n > 0 && ok) {
        int chunk = n < (int)z->cbMaximumMessage ? n : (int)z->cbMaximumMessage;
        SecBuffer b[4];
        SecBufferDesc d = { SECBUFFER_VERSION, 4, b };
        SECURITY_STATUS ss;
        memcpy(buf + z->cbHeader, p, chunk);
        b[0].BufferType = SECBUFFER_STREAM_HEADER;  b[0].pvBuffer = buf;                          b[0].cbBuffer = z->cbHeader;
        b[1].BufferType = SECBUFFER_DATA;           b[1].pvBuffer = buf + z->cbHeader;            b[1].cbBuffer = (unsigned long)chunk;
        b[2].BufferType = SECBUFFER_STREAM_TRAILER; b[2].pvBuffer = buf + z->cbHeader + chunk;    b[2].cbBuffer = z->cbTrailer;
        b[3].BufferType = SECBUFFER_EMPTY;          b[3].pvBuffer = NULL;                         b[3].cbBuffer = 0;
        ss = EncryptMessage(&r->ctx, 0, &d, 0);
        if (ss != SEC_E_OK) {
            tlog("tls: EncryptMessage failed 0x%08lx", (unsigned long)ss);
            ok = 0;
            break;
        }
        ok = send_all(r->up, buf, (int)(b[0].cbBuffer + b[1].cbBuffer + b[2].cbBuffer));
        p += chunk;
        n -= chunk;
    }
    free(buf);
    return ok;
}

/* Decrypts every complete record in r->in and passes the plaintext down.
 * Returns 0 when the connection should close. */
static int decrypt_pass(relay_t *r)
{
    while (r->inlen > 0) {
        SecBuffer b[4];
        SecBufferDesc d = { SECBUFFER_VERSION, 4, b };
        SECURITY_STATUS ss;
        int i, extra = 0;
        b[0].BufferType = SECBUFFER_DATA; b[0].pvBuffer = r->in; b[0].cbBuffer = (unsigned long)r->inlen;
        for (i = 1; i < 4; i++) { b[i].BufferType = SECBUFFER_EMPTY; b[i].pvBuffer = NULL; b[i].cbBuffer = 0; }
        ss = DecryptMessage(&r->ctx, &d, 0, NULL);
        if (ss == SEC_E_INCOMPLETE_MESSAGE) return 1;
        if (ss == SEC_I_CONTEXT_EXPIRED) { tlog("tls: %s closed the TLS session", r->peer); return 0; }
        if (ss != SEC_E_OK) {
            tlog("tls: DecryptMessage failed 0x%08lx (%s)", (unsigned long)ss,
                 ss == SEC_I_RENEGOTIATE ? "renegotiation; the server should offer TLS 1.2" : "bad record");
            return 0;
        }
        for (i = 1; i < 4; i++)
            if (b[i].BufferType == SECBUFFER_DATA && b[i].cbBuffer &&
                !send_all(r->down, b[i].pvBuffer, (int)b[i].cbBuffer))
                return 0;
        for (i = 1; i < 4; i++)
            if (b[i].BufferType == SECBUFFER_EXTRA && b[i].cbBuffer) {
                memmove(r->in, r->in + r->inlen - b[i].cbBuffer, b[i].cbBuffer);
                r->inlen = (int)b[i].cbBuffer;
                extra = 1;
            }
        if (!extra) r->inlen = 0;
    }
    return 1;
}

static DWORD WINAPI relay_thread(LPVOID arg)
{
    relay_t *r = (relay_t *)arg;
    char buf[16384];
    int open = decrypt_pass(r);   /* data that came with the end of the handshake */
    while (open) {
        fd_set rd;
        FD_ZERO(&rd);
        FD_SET(r->down, &rd);
        FD_SET(r->up, &rd);
        if (select(0, &rd, NULL, NULL, NULL) <= 0) break;
        if (FD_ISSET(r->down, &rd)) {
            int n = recv(r->down, buf, sizeof buf, 0);
            if (n <= 0 || !encrypt_send(r, buf, n)) break;
        }
        if (FD_ISSET(r->up, &rd)) {
            int n;
            if (r->inlen >= IN_SIZE) { tlog("tls: record too big"); break; }
            n = recv(r->up, r->in + r->inlen, IN_SIZE - r->inlen, 0);
            if (n <= 0) break;
            r->inlen += n;
            open = decrypt_pass(r);
        }
    }
    tlog("tls: %s connection closed", r->peer);
    shutdown(r->down, SD_BOTH);
    closesocket(r->down);
    closesocket(r->up);
    DeleteSecurityContext(&r->ctx);
    free(r->in);
    free(r);
    return 0;
}

/* ------------------------------------------------------------------------ */
/* The connect hook                                                          */
/* ------------------------------------------------------------------------ */
static int WSAAPI hook_connect(SOCKET s, const struct sockaddr *name, int namelen)
{
    const struct sockaddr_in *sin = (const struct sockaddr_in *)name;
    struct sockaddr_in lo;
    int lolen = sizeof lo, rc, err;
    SOCKET ls = INVALID_SOCKET;
    relay_t *r;
    DWORD tmo = 15000;

    if (!name || namelen < (int)sizeof *sin || sin->sin_family != AF_INET) return real_connect(s, name, namelen);
    r = (relay_t *)calloc(1, sizeof *r);
    r->in = (char *)malloc(IN_SIZE);
    r->down = r->up = INVALID_SOCKET;
    snprintf(r->peer, sizeof r->peer, "%s:%u", inet_ntoa(sin->sin_addr), ntohs(sin->sin_port));
    tlog("tls: connecting to %s", r->peer);

    /* 1. our own connection to the server: TCP, handshake, certificate */
    r->up = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    setsockopt(r->up, SOL_SOCKET, SO_RCVTIMEO, (const char *)&tmo, sizeof tmo);
    if (r->up == INVALID_SOCKET || connect(r->up, name, namelen) != 0) {
        tlog("tls: can't reach %s (%d)", r->peer, WSAGetLastError());
        goto fail;
    }
    {
        int one = 1;
        setsockopt(r->up, IPPROTO_TCP, TCP_NODELAY, (const char *)&one, sizeof one);
    }
    if (!get_cred() || !handshake(r) || !check_cert(r)) goto fail;
    tmo = 0;
    setsockopt(r->up, SOL_SOCKET, SO_RCVTIMEO, (const char *)&tmo, sizeof tmo);
    QueryContextAttributesA(&r->ctx, SECPKG_ATTR_STREAM_SIZES, &r->sizes);
    {
        SecPkgContext_ConnectionInfo ci;
        if (QueryContextAttributesA(&r->ctx, SECPKG_ATTR_CONNECTION_INFO, &ci) == SEC_E_OK)
            tlog("tls: %s secured (protocol 0x%lx, cipher 0x%x)", r->peer, (unsigned long)ci.dwProtocol, ci.aiCipher);
    }

    /* 2. the DLL's socket connects to a loopback socket of ours */
    ls = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    memset(&lo, 0, sizeof lo);
    lo.sin_family = AF_INET;
    lo.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (ls == INVALID_SOCKET || bind(ls, (struct sockaddr *)&lo, sizeof lo) || listen(ls, 1) ||
        getsockname(ls, (struct sockaddr *)&lo, &lolen)) {
        tlog("tls: loopback listener failed (%d)", WSAGetLastError());
        goto fail;
    }
    rc = real_connect(s, (struct sockaddr *)&lo, sizeof lo);
    err = WSAGetLastError();
    if (rc != 0 && err != WSAEWOULDBLOCK) {
        tlog("tls: loopback connect failed (%d)", err);
        goto fail;
    }
    r->down = accept(ls, NULL, NULL);
    closesocket(ls);
    ls = INVALID_SOCKET;
    if (r->down == INVALID_SOCKET) {
        tlog("tls: loopback accept failed (%d)", WSAGetLastError());
        goto fail;
    }
    {
        int one = 1;
        setsockopt(r->down, IPPROTO_TCP, TCP_NODELAY, (const char *)&one, sizeof one);
    }
    CloseHandle(CreateThread(NULL, 0, relay_thread, r, 0, NULL));
    WSASetLastError(err);
    return rc;

fail:
    if (ls != INVALID_SOCKET) closesocket(ls);
    if (r->up != INVALID_SOCKET) closesocket(r->up);
    if (r->ctx.dwLower || r->ctx.dwUpper) DeleteSecurityContext(&r->ctx);
    free(r->in);
    free(r);
    WSASetLastError(WSAECONNREFUSED);
    return SOCKET_ERROR;
}

/* Points the DLL's WS2_32 `connect` (ordinal 4) import at hook_connect. */
static int hook_import(HMODULE mod)
{
    BYTE *base = (BYTE *)mod;
    IMAGE_NT_HEADERS *nt = (IMAGE_NT_HEADERS *)(base + ((IMAGE_DOS_HEADER *)base)->e_lfanew);
    IMAGE_DATA_DIRECTORY dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT];
    IMAGE_IMPORT_DESCRIPTOR *imp = (IMAGE_IMPORT_DESCRIPTOR *)(base + dir.VirtualAddress);
    FARPROC target = GetProcAddress(GetModuleHandleA("ws2_32.dll"), "connect");
    for (; imp->Name; imp++) {
        IMAGE_THUNK_DATA *t;
        if (_stricmp((char *)base + imp->Name, "WS2_32.dll") != 0) continue;
        for (t = (IMAGE_THUNK_DATA *)(base + imp->FirstThunk); t->u1.Function; t++) {
            if ((FARPROC)t->u1.Function == target) {
                DWORD old;
                real_connect = (PFN_connect)target;
                VirtualProtect(&t->u1.Function, sizeof t->u1.Function, PAGE_READWRITE, &old);
                t->u1.Function = (DWORD_PTR)hook_connect;
                VirtualProtect(&t->u1.Function, sizeof t->u1.Function, old, &old);
                return 1;
            }
        }
    }
    return 0;
}

int tls_install(HMODULE game, const char *server_name, const char *pin, tls_log_fn log)
{
    tlog = log;
    InitializeCriticalSection(&g_cred_lock);
    snprintf(g_target, sizeof g_target, "%s", server_name && *server_name ? server_name : "localhost");
    if (pin) {
        int i;
        if (strlen(pin) != 64) { tlog("tls: --tls-pin must be 64 hex digits (a SHA-256)"); return 0; }
        for (i = 0; i < 32; i++) {
            int hi = hexval(pin[2 * i]), lo = hexval(pin[2 * i + 1]);
            if (hi < 0 || lo < 0) { tlog("tls: --tls-pin is not hex"); return 0; }
            g_pin[i] = (unsigned char)(hi << 4 | lo);
        }
        g_have_pin = 1;
    }
    if (!hook_import(game)) {
        tlog("tls: the DLL's WS2_32 connect import not found; TLS NOT active");
        return 0;
    }
    tlog("tls: on for every server connection (%s, name \"%s\")",
         g_have_pin ? "certificate pinned" : "certificate chain checked", g_target);
    return 1;
}
