#!/bin/bash
# Click PASS for whichever client's phase dialog currently offers it,
# up to N times (default 6).  Stops when neither client is waiting on PASS.
# Usage: autopass.sh [N]
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"
C="$H/../../LegendsOfNorrath Client"
last_dialog() {   # $1 = game log; last local-player dialog line
    grep -a -o "Setting PhaseDialog for player: 0: .*" "$1" | tail -1
}
for i in $(seq ${1:-6}); do
    acted=
    for u in testuser bob; do
        log="$C/lonhost.game.log"; [ $u = bob ] && log="$C/lonhost-bob.game.log"
        d=$(last_dialog "$log")
        case "$d" in
            *", PASS,"*) echo "[$u] PASS  <- ${d#*: 0: }" | cut -c1-150
                         LON_USER=$u "$L" click 675 580 >/dev/null 2>&1; sleep 5; acted=1; break;;
        esac
    done
    [ -z "$acted" ] && { echo "no PASS pending"; break; }
done
