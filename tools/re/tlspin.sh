#!/bin/bash
# SHA-256 pin of the server certificate (default server/tls/server.crt), for LoNHost --tls-pin=.
H=$(dirname "$(readlink -f "$0")")
openssl x509 -in "${1:-$H/../../server/tls/server.crt}" -noout -fingerprint -sha256 | cut -d= -f2 | tr -d : | tr A-F a-f
