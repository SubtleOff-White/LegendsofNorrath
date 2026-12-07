#!/bin/bash
# A tournament game that ends by a real avatar defeat (backlog item 4), not a
# concede: testuser + bob join a 1-round, 2-player tournament (tourney2.sh,
# GS=1 game server), testuser plays testdecks/WolfRush.eqd (LON_TEST_DECK1),
# endturn.sh loops until the game ends, both leave the end screen, and the
# server log must show the EndGame result, the round end and the prizes.
# Usage: tourneyend.sh [max_loops]   (default 30)
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"; F=$H/work/fake.log
C="$H/../../LegendsOfNorrath Client"
export LON_TEST_DECK1=${LON_TEST_DECK1:-$H/testdecks/WolfRush.eqd}
# endturn.sh can take a minute to notice the end: keep the server from giving
# up on the end screens (LON_TOURNEY_WAIT) before the script clicks them away
export LON_TOURNEY_WAIT=${LON_TOURNEY_WAIT:-300}
export LON_TOURNEYS=${LON_TOURNEYS:-"Swiss|70019|2|1|900001*1|1900001*3|1900001*1"}
PLAYERS="testuser bob" DECKS="4 3" GS=${GS:-1} ROUNDS=0 "$H/tourney2.sh" > /dev/null
timeout 120 bash -c "until grep -q 'launched: ' $F; do sleep 2; done"
grep "launched: " $F | tail -1
sleep ${GAME_WAIT:-25}
LON_USER=testuser "$L" click 675 599; sleep 3     # KEEP
LON_USER=bob "$L" click 675 599; sleep 8          # KEEP
for i in $(seq ${1:-30}); do
    echo "=== loop $i"
    out=$("$H/endturn.sh" 2>&1); echo "$out" | grep -E "^(END|STOP|MAIN)"
    if echo "$out" | grep -q "^END" || grep -aq "GAME LOST BY PLAYER" "$C/lonhost.game.log"; then
        echo "=== game over after $i loops"; break; fi
    echo "$out" | grep -q "^STOP" && { echo "=== stopped"; break; }
    [ "$(pgrep -c LoNHost)" -lt 3 ] && { echo "=== a client died"; break; }
done
sleep 5
for u in testuser bob; do LON_USER=$u "$L" shot te_end_$u; done
for u in testuser bob; do
    LON_USER=$u "$L" click 776 575; sleep 2       # Victory/Defeat: OK
    LON_USER=$u "$L" click 675 580; sleep 3       # Exit -> Tournaments
done
sleep ${BREAK_WAIT:-15}
for u in testuser bob; do LON_USER=$u "$L" shot te_$u; done
echo "--- asserts/exceptions:"; grep -h "wa_assert:\|exception" "$C"/lonhost*.log | sort | uniq -c | head
echo "--- tournament:"
grep -E "EndGame from|tournament|prize|no result|game over" $F | grep -v "kept as a member" | tail -20
