#!/bin/bash
# Two real clients: testuser creates a practice match, bob joins, both ready.
# Ends on the game board.  Screens: work/duo_testuser.png, work/duo_bob.png.
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"
# With event-scenario flags on, the lobby banner shows event scenarios instead
# of "Practice Game" and PLAY NOW starts one, so turn them off.
export LON_EVENTS=${LON_EVENTS:-0}
LON_HOSTARGS=${LON_HOSTARGS---authority} WAIT=8 "$H/logintest.sh"
LON_USER=testuser "$L" click 626 518      # close Player Tips
LON_USER=testuser "$L" click 887 175      # Practice Game: PLAY NOW!
LON_USER=bob LON_ADD=1 WAIT=8 "$H/logintest.sh"
LON_USER=bob "$L" click 626 518           # close Player Tips
LON_USER=bob "$L" click 57 214            # match tile #101: Play!
for _ in 1 2 3; do grep -q "group=101 role=2" $H/work/fake.log && break; sleep 2; LON_USER=bob "$L" click 57 214; done   # a click right after login is sometimes lost
sleep 3
LON_USER=bob "$L" click 416 336           # bob: Ready to go
LON_USER=testuser "$L" click 416 223      # testuser: Ready to go
sleep ${DUO_WAIT:-15}
LON_USER=testuser "$L" shot duo_testuser
LON_USER=bob "$L" shot duo_bob
C="$(readlink -f "$H/../..")/LegendsOfNorrath Client"
echo "--- clients alive: $(pgrep -c LoNHost)"
echo "--- asserts/exceptions:"; grep -h "wa_assert:\|exception" "$C/lonhost.log" "$C/lonhost-bob.log" | sort | uniq -c
echo "--- game traffic:"; grep -E "<- (EQ)?GameCommand|relayed|SetupGame to|SelectDeck" $H/work/fake.log
