#!/bin/bash
# Reconnect during the lost player's own prompt (session 28, C++ server):
# gsduo.sh, both KEEP, testuser ends turn 1; bob's client is killed in his
# turn-2 Main Phase (DONE prompt), logs in again, ends his turn (DONE, YES);
# testuser must reach turn 3.  Screens: work/ot_*.png.
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"; F=$H/work/fake.log
C="$H/../../LegendsOfNorrath Client"
export LON_SERVER=${LON_SERVER:-cpp}
dlg() { grep -a -o "Setting PhaseDialog for player: 0: .*" "$1" | tail -1; }
DUO_WAIT=20 "$H/gsduo.sh" > "$H/work/ot_gsduo.out" 2>&1
for u in testuser bob; do LON_USER=$u "$L" click 675 599; sleep 3; done   # KEEP
sleep 8
LON_USER=testuser DELAY=3 "$L" click 675 580; LON_USER=testuser DELAY=6 "$L" click 675 580   # DONE, YES
echo "bob before: $(dlg "$C/lonhost-bob.game.log")"
pid=$(pgrep -af "LoNHost.exe" | awk '$2=="LoNHost.exe" && $4=="--username=bob" {print $1}')
kill -9 $pid; sleep 5
LON_USER=bob LON_ADD=1 WAIT=5 "$H/logintest.sh"
timeout 120 bash -c "until grep -q 'bob is back' $F; do sleep 2; done"; sleep 15
echo "bob back:   $(dlg "$C/lonhost-bob.game.log")"
LON_USER=bob "$L" shot ot_bob_back
LON_USER=bob DELAY=3 "$L" click 675 580; LON_USER=bob DELAY=3 "$L" click 675 580   # DONE, YES
sleep 3; for _ in 1 2 3; do LON_USER=bob DELAY=3 "$L" click 845 752; done   # discards, if asked
sleep 8
echo "testuser:   $(dlg "$C/lonhost.game.log")"
grep -a "Beginning turn" "$C/lonhost.game.log" | tail -1
LON_USER=testuser "$L" shot ot_tu; LON_USER=bob "$L" shot ot_bob
echo "--- exceptions:"; grep -h "exception\|returned false" "$C"/lonhost*.log "$C"/lonhost*.game.log | grep -v gameserver2 | head
