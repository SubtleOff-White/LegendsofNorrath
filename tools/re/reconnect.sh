#!/bin/bash
# Reconnect test (session 27, C++ server): observe.sh (game on a game server
# + carol observing), both KEEP, then bob's client is killed and logs in
# again (replay of his seat), testuser ends turn 1, bob gets turn 2.
# Screens: work/rc_*.png.
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"; F=$H/work/fake.log
"$H/observe.sh"
for u in testuser bob; do LON_USER=$u "$L" click 675 599; sleep 2; done   # KEEP
sleep 6
pid=$(pgrep -af "LoNHost.exe" | awk '$2=="LoNHost.exe" && $4=="--username=bob" {print $1}')
kill -9 $pid; sleep 5
LON_USER=testuser "$L" shot rc_lost
LON_USER=bob LON_ADD=1 WAIT=15 "$H/logintest.sh"
LON_USER=bob "$L" shot rc_bob
LON_USER=testuser DELAY=3 "$L" click 675 580    # DONE (turn 1)
LON_USER=testuser DELAY=6 "$L" click 675 580    # YES (cards left)
LON_USER=bob "$L" shot rc_bob2; LON_USER=carol "$L" shot rc_carol2; LON_USER=testuser "$L" shot rc_tu
echo "--- server:"; grep -E "lost the connection|is back|observes|did not" $F | tail -5
echo "--- exceptions:"; grep -h "exception" "$H/../../LegendsOfNorrath Client"/lonhost*.log | head
