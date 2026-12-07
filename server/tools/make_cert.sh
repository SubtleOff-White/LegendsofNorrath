#!/bin/bash
# Self-signed certificate + key for lon_server's TLS (LON_TLS_CERT/KEY).
# Usage: make_cert.sh [DIR] [HOSTNAME]   (default: server/tls, the machine's name)
# Prints the SHA-256 fingerprint to give LoNHost as --tls-pin=.
set -e
DIR=${1:-$(dirname "$(readlink -f "$0")")/../tls}; NAME=${2:-$(hostname -f 2>/dev/null || hostname)}
mkdir -p "$DIR"
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 3650 \
  -subj "/CN=$NAME" -addext "subjectAltName=DNS:$NAME,DNS:localhost,IP:127.0.0.1" \
  -keyout "$DIR/server.key" -out "$DIR/server.crt" 2>/dev/null
chmod 600 "$DIR/server.key"
echo "wrote $DIR/server.crt + server.key"
echo "pin: $(openssl x509 -in "$DIR/server.crt" -noout -fingerprint -sha256 | cut -d= -f2 | tr -d : | tr A-F a-f)"
