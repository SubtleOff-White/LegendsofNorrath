#!/bin/bash
# Start one headless game server (LoNHost --gameserver) against the running
# fake server: no X display (Wine's null graphics driver, own prefix
# .wine-gameserver at the project root, created on first use), host window
# never mapped, the host clicks Log In and closes Player Tips itself.
# Usage: gameserver.sh [user]   (default gameserver; gameserver2, ... for more)
# LON_GS_FRAME_MS=N: --frame-ms=N (frame loop wait, default 15).
# LON_TLS=1: --tls-pin= of server/tls/server.crt (the server must run with it).
# Log: lonhost-USER.log in the client folder.  Stop: WINEPREFIX=... wineserver -k
H=$(dirname "$(readlink -f "$0")"); ROOT=$(readlink -f "$H/../..")
U=${1:-gameserver}
export WINEPREFIX=$ROOT/.wine-gameserver
if [ ! -d "$WINEPREFIX" ]; then
  echo "creating $WINEPREFIX"
  env -u DISPLAY WINEDEBUG=-all wineboot -i > /dev/null 2>&1
  env -u DISPLAY WINEDEBUG=-all wine reg add 'HKCU\Software\Wine\Drivers' /v Graphics /d null /f > /dev/null 2>&1
fi
cd "$ROOT/LegendsOfNorrath Client"; rm -f "lonhost-$U.log"
(env -u DISPLAY WINEDEBUG=-all,+seh wine LoNHost.exe --server=127.0.0.1 --username=$U --sessionID=$("$H/ticket.sh" $U) \
   --log=lonhost-$U.log ${LON_TLS:+--tls-pin=$("$H/tlspin.sh")} --gameserver --hidden "--clicks=935,554,4000;626,518,16000" ${LON_GS_FRAME_MS:+--frame-ms=$LON_GS_FRAME_MS} \
   > "$H/work/wine-$U.log" 2>&1 &)
timeout 90 bash -c "until grep -q '  $U (.*) is a game server (' '$H/work/fake.log'; do sleep 1; done" \
  && echo "--- $U is in the game server pool" || echo "--- $U did not log in (see lonhost-$U.log)"
