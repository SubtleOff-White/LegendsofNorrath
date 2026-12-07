#!/bin/bash
# End-to-end: game client logs in and creates a practice match, a bot joins it.
# usage: e2e.sh [bot steps: chat,ready | none] [shot name]
H=$(dirname "$(readlink -f "$0")"); S=$H/work; L="$H/lon.sh"
WAIT=8 "$H/logintest.sh"
"$L" click 626 518            # close the Player Tips popup
"$L" click 887 175            # Practice Game: PLAY NOW!
(cd "$H/.." && timeout ${BOT_TIME:-90} python3 lonbot.py --name botty --steps ${1:-chat,ready} > $S/bot.log 2>&1 &)
sleep ${E2E_WAIT:-8}
"$L" shot ${2:-e2e}
echo "--- bot"; cat $S/bot.log
echo "--- client alive: $(pgrep -c LoNHost)"
echo "--- unanswered:"; grep -B3 "no handler" $S/fake.log | grep "<-" | grep -v Ping
echo "--- wine seh:"; grep -v "^$" $S/wine.log | grep -iv "fixme" | tail -5
