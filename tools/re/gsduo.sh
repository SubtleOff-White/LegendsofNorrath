#!/bin/bash
# duo.sh with a game server: a third LoNHost (--gameserver, user "gameserver";
# headless via gameserver.sh, GS_SHOW=1: a visible one) runs the game's engine as the server; testuser and bob
# are plain clients (no --authority).  Ends on the game board.
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"
export LON_EVENTS=${LON_EVENTS:-0}
if [ -n "$GS_SHOW" ]; then   # visible game server in the players' Wine (debugging)
  LON_USER=gameserver LON_HOSTARGS="--gameserver --clicks=935,554,4000;626,518,16000" LON_NOCLICK=1 WAIT=16 "$H/logintest.sh"
  LON_ADD=1
fi
LON_USER=testuser LON_ADD=$LON_ADD LON_HOSTARGS= WAIT=8 "$H/logintest.sh"
LON_USER=testuser "$L" click 626 518      # close Player Tips
LON_USER=testuser "$L" click 887 175      # Practice Game: PLAY NOW!
[ -n "$GS_SHOW" ] || "$H/gameserver.sh"   # headless game server
LON_USER=bob LON_ADD=1 WAIT=8 "$H/logintest.sh"
LON_USER=bob "$L" click 626 518           # close Player Tips
LON_USER=bob "$L" click 57 214            # match tile #101: Play!
for _ in 1 2 3; do grep -q "group=101 role=2" $H/work/fake.log && break; sleep 2; LON_USER=bob "$L" click 57 214; done   # a click right after login is sometimes lost
sleep 3
LON_USER=bob "$L" click 416 336           # bob: Ready to go
LON_USER=testuser "$L" click 416 223      # testuser: Ready to go
sleep ${DUO_WAIT:-15}
for u in testuser bob; do LON_USER=$u "$L" shot gs_$u; done
C="$H/../../LegendsOfNorrath Client"
echo "--- clients alive: $(pgrep -c LoNHost)"
echo "--- asserts/exceptions:"; grep -h "wa_assert:\|exception" "$C"/lonhost*.log | sort | uniq -c | head -20
echo "--- game traffic:"; grep -E "game server|SetupGame to|plays|waiting" $H/work/fake.log | head -40
