#!/bin/bash
# A whole two-client game the session-16 way (authority runs the start):
# duo.sh with testuser on testdecks/WolfRush.eqd, both KEEP, then endturn.sh
# loops (raid from turn 1 on) until a client shows the game end.
# Usage: fullgame.sh [max_loops]   (default 25)
# Session 28 hooks (DUO=gsduo.sh): OBSERVE_AT=N carol logs in
# and observes before loop N (OBSERVE2_AT=N: dave too); KILL_AT=N bob's client
# is killed before loop N and logs in again after KILL_GAP seconds (default 5;
# NOBACK=1: never, for the forfeit after LON_RECONNECT_WAIT; KILL_AGAIN=s: killed
# again s seconds into the replay's catch-up and back once more).
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"
C="$H/../../LegendsOfNorrath Client"
export LON_TEST_DECK1=${LON_TEST_DECK1:-$H/testdecks/WolfRush.eqd}
DUO_WAIT=20 "$H/${DUO:-duo.sh}"   # DUO=gsduo.sh: with a game server
sleep 5
LON_USER=testuser "$L" click 675 599      # KEEP
sleep 3
LON_USER=bob "$L" click 675 599           # KEEP
sleep 8
F=$H/work/fake.log
observe() {   # $1 = user: log in, close the tips, click the tile's eye
    LON_USER=$1 LON_ADD=1 WAIT=8 "$H/logintest.sh"
    LON_USER=$1 "$L" click 626 518; sleep 2
    LON_USER=$1 DELAY=8 "$L" click 121 207
    for _ in 1 2; do grep -q "$1 observes game" $F && break; LON_USER=$1 DELAY=8 "$L" click 121 207; done
    LON_USER=$1 "$L" shot full_obs_$1; grep "$1 observes game" $F | tail -1
}
for i in $(seq ${1:-25}); do
    echo "=== loop $i"
    [ "$i" = "$OBSERVE_AT" ] && observe carol
    [ "$i" = "$OBSERVE2_AT" ] && observe dave
    if [ "$i" = "$KILL_AT" ]; then
        pid=$(pgrep -af "LoNHost.exe" | awk '$2=="LoNHost.exe" && $4=="--username=bob" {print $1}')
        echo "=== killing bob ($pid)"; kill -9 $pid; sleep ${KILL_GAP:-5}
        LON_USER=testuser "$L" shot full_lost
        if [ -n "$NOBACK" ]; then
            w=${LON_RECONNECT_WAIT:-180}; echo "=== waiting $((w+10)) s for the forfeit"; sleep $((w+10))
            grep -E "did not come back|forfeit|EndGame" $F | tail -4; break
        fi
        t0=$(date +%s)
        LON_USER=bob LON_ADD=1 WAIT=5 "$H/logintest.sh"
        timeout 300 bash -c "until grep -q 'is back' $F; do sleep 2; done"
        grep "is back" $F | tail -1
        if [ -n "$KILL_AGAIN" ]; then   # killed again KILL_AGAIN s into the catch-up, then back once more
            sleep $KILL_AGAIN
            pid=$(pgrep -af "LoNHost.exe" | awk '$2=="LoNHost.exe" && $4=="--username=bob" {print $1}')
            echo "=== killing bob again during the replay ($pid)"; kill -9 $pid; sleep ${KILL_GAP:-5}
            LON_USER=bob LON_ADD=1 WAIT=5 "$H/logintest.sh"
            timeout 300 bash -c "until [ \$(grep -c 'is back' $F) -ge 2 ]; do sleep 2; done"
            grep "is back" $F | tail -1
        fi
        # wait until bob's queued display is drawn (EndObserverMode) and the wait box is cleared
        sleep 15; echo "=== bob back after $(( $(date +%s) - t0 )) s"
        LON_USER=bob "$L" shot full_back
    fi
    out=$("$H/endturn.sh" 2>&1); echo "$out" | grep -E "^(END|STOP|MAIN)"
    if echo "$out" | grep -q "^END" || grep -aq "GAME LOST BY PLAYER" "$C/lonhost.game.log"; then
        echo "=== game over after $i loops"; break; fi
    echo "$out" | grep -q "^STOP" && { echo "=== stopped"; break; }
    [ "$(pgrep -c LoNHost)" -lt 2 ] && { echo "=== a client died"; break; }
done
sleep 5
for u in testuser bob carol dave; do LON_USER=$u "$L" shot full_$u >/dev/null 2>&1; done
echo "--- asserts/exceptions:"; grep -H "wa_assert:\|exception" "$C"/lonhost*.log | sort | uniq -c
grep -a "GAME LOST BY\|EndGame" "$C"/lonhost*.game.log "$H/work/fake.log" | tail -8
