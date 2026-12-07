#!/bin/bash
# Restart the C++ server (LON_SERVER=fake: the old tools/fake_server.py, reference only) + client, log in as $LON_USER (default testuser), wait.
# LON_TLS=1 (C++ server): server with server/tls/server.crt (make_cert.sh), clients with --tls-pin.
# LON_ADD=1: add another client to the running server/Wine instead (e.g.
#   LON_USER=bob LON_ADD=1 logintest.sh).  Host log: lonhost.log for testuser,
#   lonhost-NAME.log for anyone else; Wine output: work/wine[-NAME].log.
H=$(dirname "$(readlink -f "$0")"); S=$H/work
U=${LON_USER:-testuser}
if [ "$U" = testuser ]; then LOGF=lonhost.log; WLOG=$S/wine.log; else LOGF=lonhost-$U.log; WLOG=$S/wine-$U.log; fi
CLIENT="$(readlink -f "$H/../..")/LegendsOfNorrath Client"
if [ -z "$LON_ADD" ]; then
  pkill -f "^python3 fake_server"; pkill -x lon_server; sleep 0.5; rm -f $S/fake.log $S/cpp.log
  if [ "${LON_SERVER:-cpp}" = cpp ]; then   # the C++ server (default) (server/build/lon_server), log in work/cpp.log
    if [ -n "$LON_TLS" ]; then export LON_TLS_CERT=$H/../../server/tls/server.crt LON_TLS_KEY=$H/../../server/tls/server.key; fi
    ("$(readlink -f "$H/../..")/server/build/lon_server" --log=$S/cpp.log > /dev/null 2>&1 &)
    ln -sf cpp.log $S/fake.log   # the other scripts grep fake.log
  else
    cd "$(readlink -f "$H/../..")/tools" && (python3 fake_server.py $S/fake.log > /dev/null 2>&1 &)
  fi
  sleep 1
  cd "$CLIENT"; wineserver -k
  WINEPREFIX=$H/../../.wine-gameserver wineserver -k 2>/dev/null   # headless game servers (gameserver.sh)
fi
cd "$CLIENT"; rm -f "$LOGF"
TLSARG=; [ -n "$LON_TLS" ] && TLSARG=--tls-pin=$("$H/tlspin.sh")
(WINEDEBUG=-all,+seh wine LoNHost.exe --server=127.0.0.1 --username=$U --sessionID=$("$H/ticket.sh" $U) --log=$LOGF $TLSARG $LON_HOSTARGS > $WLOG 2>&1 &)
timeout 60 bash -c "until grep -q 'main window' '$LOGF' 2>/dev/null; do sleep 1; done"; sleep 3
[ -n "$LON_NOCLICK" ] || LON_USER=$U "$H/lon.sh" click 935 554   # Log In (LON_NOCLICK=1: the host clicks itself, --clicks)
sleep ${WAIT:-10}
