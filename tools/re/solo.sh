#!/bin/bash
# Drive one client through routine prompts until it reaches its own Main
# Phase (DONE button) or a prompt this script doesn't know.  Made for the
# single-player tutorial/AI games, works for any client.
# Usage: LON_USER=carol solo.sh [max_steps]      (default 40)
#   QUEST_X/QUEST_Y   where to click for "Select a quest to attempt" (left quest)
#   ABIL_X/ABIL_Y     where to click for "Select an ability to apply" (Ability 1)
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"
U=${LON_USER:-testuser}
C="$H/../../LegendsOfNorrath Client"
LOG="$C/lonhost.game.log"; [ "$U" != testuser ] && LOG="$C/lonhost-$U.game.log"
last=""; same=0
for i in $(seq ${1:-40}); do
    d=$(grep -a -o "Setting PhaseDialog for player: 0: .*" "$LOG" | tail -1); d=${d#*: 0: }
    if [ "$d" = "$last" ]; then same=$((same+1)); else same=0; fi
    last=$d
    case "$d" in
        *"Game Over"*|*"wins"*|*"Victory"*|*"Defeat"*) echo "END: $d"; exit 0;;
        *"Main Phase: Play cards"*", DONE,"*) echo "MAIN: $d"; exit 0;;
        *", PASS,"*|*"Are you sure"*|*", YES,"*) act="click 675 580";;
        *"Select who will take damage"*) act="click 545 705";;
        *"Select a card to discard"*) act="click 900 752";;
        *"Select a quest to attempt"*|*": select a quest."*) act="click ${QUEST_X:-80} ${QUEST_Y:-390}";;
        *"Select an ability to apply"*) act="click ${ABIL_X:-675} ${ABIL_Y:-700}";;
        *"Waiting for"*|*"Please wait"*|*"Phase, ,"*|*"no actions to perform"*|", , , "|"") act="";;
        *) echo "STOP (unknown prompt): $d"; exit 1;;
    esac
    if [ -n "$act" ]; then
        [ $same -ge 3 ] && { echo "STOP (no progress): $d"; exit 1; }
        echo "[$U] $act   <- $d" | cut -c1-160
        LON_USER=$U "$L" $act >/dev/null 2>&1
    fi
    sleep 4
done
echo "STOP (step limit): $last"
