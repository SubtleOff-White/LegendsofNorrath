#!/bin/bash
# Game server load test (candidate G): restart the C++ server (any session ID
# logs in, LON_GS_GAMES games per game server), start GS headless game
# servers (default 1), then run tools/loadtest.py with the given arguments.
# Output: work/loadtest.out (also on stdout); server log work/cpp.log.
#   GS=2 LON_GS_GAMES=8 tools/re/loadtest.sh --pairs 8 --games 0 --duration 300 --turns 30
#   NORESTART=1: keep the running server and game servers.
# Decks (play mode): LON_TEST_DECK1 (default testdecks/Tactics.eqd: units +
# tactics; WolfRush.eqd = units only)
# and LON_TEST_DECK2 (default testdecks/Mixed.eqd: items, abilities, quests;
# session 33), so both an avatar defeat and a four-quest win come up;
# set them empty for the practice starters; LON_HEXDUMP=1 for traces.
H=$(dirname "$(readlink -f "$0")"); ROOT=$(readlink -f "$H/../.."); S=$H/work
if [ -z "$NORESTART" ]; then
  pkill -f "[L]oNHost.exe --server=127.0.0.1 --username=gameserver"; pkill -x lon_server
  WINEPREFIX=$ROOT/.wine-gameserver wineserver -k 2>/dev/null; sleep 2
  rm -f $S/cpp.log; ln -sf cpp.log $S/fake.log
  (LON_TICKETS=0 LON_GS_GAMES=${LON_GS_GAMES:-16} LON_HEXDUMP=${LON_HEXDUMP-} \
   LON_TEST_DECK1=${LON_TEST_DECK1-$H/testdecks/Tactics.eqd} LON_TEST_DECK2=${LON_TEST_DECK2-$H/testdecks/Mixed.eqd} \
   "$ROOT/server/build/lon_server" --log=$S/cpp.log > /dev/null 2>&1 &)
  sleep 1
  for n in $(seq ${GS:-1}); do u=gameserver; [ $n -gt 1 ] && u=gameserver$n; "$H/gameserver.sh" $u | tail -1; done
  sleep 20   # LON_GS_READY_DELAY (18 s): into the pool
fi
python3 -u "$ROOT/tools/loadtest.py" "$@" 2>&1 | tee $S/loadtest.out
C="$ROOT/LegendsOfNorrath Client"
echo "--- game server asserts/exceptions:"; grep -h "wa_assert:\|exception" "$C"/lonhost-gameserver*.log | sort | uniq -c | head
echo "--- engine errors:"; grep -a -h "returned false\|OutOfSync" "$C"/lonhost-gameserver*.game.log | cut -c1-150 | sort | uniq -c | head
