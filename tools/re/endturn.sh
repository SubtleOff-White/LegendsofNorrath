#!/bin/bash
# One testuser turn of the end-of-game test (testdecks/WolfRush.eqd):
# raid with every ready unit at the left quest (exert one for attack, one
# for damage), play up to 3 cards from the hand to the left quest, DONE;
# then bob's turn (DONE, discards) via duoauto.sh.  TERIN=1: after the first
# raid use Terin's "raid a second time" on the left quest and raid again.
# BOB_PLAY / BOB_DEF are passed to duoauto.sh (see there).  ATT = x of the
# unit exerted for attack (395 = third slot; 205 = first).  Ends at testuser's next
# Main Phase or the game end.
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"
ATT=${ATT:-395}; DMG=${DMG:-335}
LON_USER=testuser "$L" move 200 430; LON_USER=testuser "$L" click 135 363   # raid icon
LON_USER=testuser "$L" move 600 250    # off the icon: its tooltip covers the first unit
sleep 5
ATT_X=$ATT DMG_X=$DMG "$H/duoauto.sh" 30 | tee /dev/stderr | grep -q "^END" && exit 0
if [ -n "$TERIN" ]; then    # Terin: pay 3, exert, second raid from the left quest; raid again
    LON_USER=testuser "$L" dclick 545 705; sleep 3
    LON_USER=testuser "$L" move 85 380; LON_USER=testuser "$L" click 85 380; sleep 3
    LON_USER=testuser "$L" move 200 430; LON_USER=testuser "$L" click 135 363; LON_USER=testuser "$L" move 600 250; sleep 5
    ATT_X=$ATT DMG_X=$DMG "$H/duoauto.sh" 30 | tee /dev/stderr | grep -q "^END" && exit 0
fi
for i in 1 2 3; do LON_USER=testuser "$L" drag 300 765 80 390; sleep 3; done
LON_USER=testuser "$L" move 500 300; LON_USER=testuser "$L" click 675 580    # DONE
sleep 4
BOB_DONE=1 "$H/duoauto.sh" 40
