#!/bin/bash
# Live rules test (session 23): like fullgame.sh, but bob plays cards every
# turn (BOB_PLAY) and testuser alternates:
#   odd loops:  one raid; bob exerts his avatar and units for defense
#               (BOB_DEF) -> defender wins / ties
#   even loops: raid, Terin's "raid a second time" (TERIN), raid again; bob
#               doesn't defend -> attacker wins
# Decks: LON_TEST_DECK1 (default testdecks/RaidTest.eqd: Terin, Twiddy
# Bobick, Gray Wolf), LON_TEST_DECK2 (default testdecks/GuardTest.eqd:
# Karlemayn, Guardians, Divine Aura).  Run with LON_CMDLOG=1 to trace rules.
# Usage: [NOSTART=1] livetest.sh [max_loops]   (NOSTART: continue the
# running game, which must be at testuser's Main Phase)
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"
C="$H/../../LegendsOfNorrath Client"
export LON_TEST_DECK1=${LON_TEST_DECK1:-$H/testdecks/RaidTest.eqd}
export LON_TEST_DECK2=${LON_TEST_DECK2:-$H/testdecks/GuardTest.eqd}
if [ -z "$NOSTART" ]; then
    DUO_WAIT=20 "$H/${DUO:-duo.sh}"; sleep 5   # DUO=gsduo.sh: with a game server
    LON_USER=testuser "$L" click 675 599; sleep 3      # KEEP
    LON_USER=bob "$L" click 675 599; sleep 8           # KEEP
fi
for i in $(seq ${1:-16}); do
    if [ $((i % 2)) = 1 ]; then mode="defend"; env=(BOB_PLAY=1 BOB_DEF="545:705 205:465 325:465")
    else mode="terin"; env=(BOB_PLAY=1 TERIN=1); fi
    echo "=== loop $i ($mode)"
    out=$(env "${env[@]}" "$H/endturn.sh" 2>&1); echo "$out" | grep -E "^(END|STOP|MAIN)"
    if echo "$out" | grep -q "^END" || grep -aq "GAME LOST BY PLAYER" "$C/lonhost.game.log"; then
        echo "=== game over after $i loops"; break; fi
    echo "$out" | grep -q "^STOP" && { echo "=== stopped"; echo "$out" | tail -5; break; }
    [ "$(pgrep -c LoNHost)" -lt 2 ] && { echo "=== a client died"; break; }
done
for u in testuser bob; do LON_USER=$u "$L" shot live_$u >/dev/null 2>&1; done
echo "--- asserts/exceptions:"; grep -h "wa_assert:\|exception" "$C/lonhost.log" "$C/lonhost-bob.log" | sort | uniq -c
