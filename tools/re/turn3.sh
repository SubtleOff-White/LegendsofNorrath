#!/bin/bash
# turn1.sh, then bob ends turn 2 (DONE, YES, discards down to 7).
# Afterwards it's testuser's turn 3 Main Phase.  testuser is the authority.
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"
"$H/turn1.sh"
LON_USER=bob "$L" click 675 580           # DONE
sleep 3
LON_USER=bob "$L" click 675 580           # YES
sleep 6
LON_USER=bob "$L" click 845 752           # discard the rightmost hand card
sleep 8
echo "--- turn3.sh done"
