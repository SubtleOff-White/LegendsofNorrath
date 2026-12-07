#!/bin/bash
# Prints the session ID to log USER in with (--sessionID=): a fresh one-time
# login ticket when the C++ server (lon_server) is running, else the old
# "s-USER" (fake_server.py, or lon_server with LON_TICKETS=0, accepts any ID).
# Usage: ticket.sh USER
H=$(dirname "$(readlink -f "$0")")
if pgrep -x lon_server > /dev/null && t=$("$H/../../server/build/lon_server" --issue-ticket="$1" 2>/dev/null) && [ -n "$t" ]; then
  echo "$t"
else
  echo "s-$1"
fi
