#!/bin/bash
# duo.sh, then both players KEEP their opening hand and testuser ends turn 1
# (DONE, then YES on "Are you sure?").  Afterwards it's bob's turn 2.
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"
"$H/duo.sh"
sleep 5
LON_USER=testuser "$L" click 675 599      # KEEP
sleep 3
LON_USER=bob "$L" click 675 599           # KEEP
sleep 8
LON_USER=testuser "$L" click 675 580      # DONE
sleep 3
LON_USER=testuser "$L" click 675 580      # YES (Are you sure?)
sleep 8
echo "--- turn1.sh done"
