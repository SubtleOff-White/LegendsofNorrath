#!/bin/bash
# Game server launcher test (session 18): fake server + tools/gs_launcher.py
# with one headless game server, testuser + bob as plain clients.
#   1. a practice game launched on the launcher's game server
#   2. the game server process is killed mid-game: both players get the forced
#      end + "The game server has crashed.", the launcher restarts it
#   3. both leave the end screen and ready again: game 2 on the restarted one
# Then the launcher is stopped (LAUNCHER_KEEP=1 leaves it running) and, with
# LON_GS_REQUIRED=1 on the fake server, a third ready-up gets "Sorry, all game
# servers are currently down."  Screens: work/lt_*.png.
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"; F=$H/work/fake.log
export LON_GS_REQUIRED=1 LON_EVENTS=${LON_EVENTS:-0}
pidof_user() { pgrep -af "LoNHost.exe" | awk -v u="--username=$1" '$2=="LoNHost.exe" && $4==u {print $1}'; }
wait_log() { timeout ${2:-120} bash -c "until grep -q '$1' $F; do sleep 1; done" || echo "--- timed out waiting for: $1"; }
pool_count() { grep -c "is a game server (" $F; }

LON_USER=testuser LON_HOSTARGS= WAIT=8 "$H/logintest.sh"
python3 "$H/../gs_launcher.py" -n 1 > "$H/work/launcher.out" 2>&1 &
echo $! > "$H/work/launcher.pid"
wait_log "is a game server (" 120; echo "--- game server in the pool"
LON_USER=testuser "$L" click 626 518                 # close Player Tips
LON_USER=testuser "$L" click 887 175                 # Practice Game: PLAY NOW!
LON_USER=bob LON_ADD=1 WAIT=8 "$H/logintest.sh"
LON_USER=bob "$L" click 626 518
LON_USER=bob "$L" click 57 214                       # match tile: Play!
for _ in 1 2 3; do grep -q "group=101 role=2" $H/work/fake.log && break; sleep 2; LON_USER=bob "$L" click 57 214; done   # a click right after login is sometimes lost
sleep 3
LON_USER=bob "$L" click 416 336; LON_USER=testuser "$L" click 416 223   # both ready
wait_log "sent 2 decks to game server" 60; sleep 10
for u in testuser bob; do LON_USER=$u "$L" click 675 599; sleep 2; done  # KEEP
sleep 5
echo "--- 2. killing the game server (pid $(pidof_user gameserver))"
N=$(pool_count); kill $(pidof_user gameserver); sleep 6
for u in testuser bob; do LON_USER=$u "$L" shot lt_crash_$u; done
timeout 120 bash -c "until [ \$(grep -c 'is a game server (' $F) -gt $N ]; do sleep 1; done" \
  && echo "--- restarted game server back in the pool" || echo "--- game server not back"
for u in testuser bob; do   # crashed box (top), forced-end box, then Exit
  LON_USER=$u "$L" click 629 439; sleep 1; LON_USER=$u "$L" click 629 439; sleep 1
  LON_USER=$u "$L" click 675 580; sleep 4
done
echo "--- 3. a second game"
LON_USER=testuser "$L" click 887 175; sleep 3        # Practice Game: PLAY NOW!
LON_USER=bob "$L" click 57 214; sleep 3
LON_USER=bob "$L" click 416 336; LON_USER=testuser "$L" click 416 223
sleep 8; N2=$(grep -c "sent 2 decks to game server" $F)
echo "--- games started on game servers: $N2 (want 2)"
for u in testuser bob; do LON_USER=$u "$L" shot lt_game2_$u; done
if [ -z "$LAUNCHER_KEEP" ]; then
  kill $(cat "$H/work/launcher.pid"); sleep 10
  echo "--- launcher stopped; game servers left: $(pgrep -c -f 'username=gameserver --')"
  for u in testuser bob; do LON_USER=$u "$L" shot lt_stop_$u; done
  echo "--- 4. ready with no game servers at all"
  for u in testuser bob; do
    LON_USER=$u "$L" click 629 439; sleep 1; LON_USER=$u "$L" click 629 439; sleep 1
    LON_USER=$u "$L" click 675 580; sleep 4
  done
  LON_USER=testuser "$L" click 887 175; sleep 3
  LON_USER=bob "$L" click 57 214; sleep 3
  LON_USER=bob "$L" click 416 336; LON_USER=testuser "$L" click 416 223; sleep 4
  for u in testuser bob; do LON_USER=$u "$L" shot lt_down_$u; done
fi
C="$H/../../LegendsOfNorrath Client"
echo "--- asserts/exceptions:"; grep -h "wa_assert:\|exception" "$C"/lonhost.log "$C"/lonhost-bob.log | sort | uniq -c | head
echo "--- server:"; grep -E "\*\*\*|\[control\]|game server|GameServiceError" $F | tail -30
echo "--- launcher:"; tail -15 "$H/work/launcher.log"
