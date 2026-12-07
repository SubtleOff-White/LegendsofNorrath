/* tls.h - TLS for the game's server connections (see tls.c). */
#ifndef LON_TLS_H
#define LON_TLS_H
#include <windows.h>

typedef void (*tls_log_fn)(const char *fmt, ...);

/* Hooks the DLL's connect import so every server connection goes through
 * TLS.  server_name: the --server= name (SNI + certificate name check);
 * pin: 64 hex digits of the certificate's SHA-256, or NULL to verify the
 * chain instead.  Returns 0 if TLS could not be set up. */
int tls_install(HMODULE game, const char *server_name, const char *pin, tls_log_fn log);

#endif
