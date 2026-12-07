#!/bin/bash
# A four-quest win (backlog item 4): testuser plays testdecks/QuestWin.eqd
# (50 Forge Ahead: cost 2, level 3, no text; quests Aiding the Storm
# Callers, Clearing the Entryway, Forge the Noble Sword, North Karana, all
# level 2), so one Forge Ahead finishes a quest.  Each round: play one to
# ability slot 1, DONE, bob's turn (duoauto.sh), then the Quest Phase at the
# start of testuser's turn: attempt the own (left) quest, apply the ability.
# Quests finish on turns 3, 5, 7, 9: "You have completed four quests and won
# the game!"; the engine logs "GAME WON BY PLAYER 1" (no GAME LOST line) and
# the game server's host reports EndGame (player 2 lost).
# Usage: questwin.sh   (DUO=duo.sh: authority game instead)
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"; F=$H/work/fake.log
C="$H/../../LegendsOfNorrath Client"
export LON_TEST_DECK1=${LON_TEST_DECK1:-$H/testdecks/QuestWin.eqd}
DUO_WAIT=20 "$H/${DUO:-gsduo.sh}" > /dev/null 2>&1
sleep 5
LON_USER=testuser "$L" click 675 599; sleep 3      # KEEP
LON_USER=bob "$L" click 675 599; sleep 8           # KEEP
over() { grep -aq "GAME WON BY PLAYER\|GAME LOST BY PLAYER" "$C/lonhost.game.log"; }
for i in 1 2 3 4 5; do
  echo "=== round $i"
  LON_USER=testuser "$L" drag 80 765 675 676; sleep 4                     # Forge Ahead -> ability slot 1
  LON_USER=testuser "$L" move 500 300; LON_USER=testuser "$L" click 675 580; sleep 5   # DONE
  BOB_DONE=1 "$H/duoauto.sh" 40 2>&1 | tail -1
  LON_USER=testuser "$L" move 300 250; LON_USER=testuser "$L" click 75 366; sleep 4    # attempt the left quest
  LON_USER=testuser "$L" click 672 676; sleep 6                           # apply Forge Ahead
  grep -a "finish the quest" "$C/lonhost.game.log" | tail -1 | sed 's/.*Sending //'
  over && { echo "=== game over after $i rounds"; break; }
done
sleep 5
for u in testuser bob; do LON_USER=$u "$L" shot qw_end_$u; done
for u in testuser bob; do
  LON_USER=$u "$L" click 776 575; sleep 2         # Victory/Defeat: OK
  LON_USER=$u "$L" click 675 580; sleep 3         # Exit
done
echo "--- asserts/exceptions:"; grep -h "wa_assert:\|exception" "$C"/lonhost*.log | sort | uniq -c | head
grep -a -h "GAME WON BY\|GAME LOST BY" "$C"/lonhost*.game.log | sort | uniq -c
grep -h "authority: player" "$C"/lonhost*.log | tail -3
grep -E "EndGame from|done with game|no command for" $F | tail -4
