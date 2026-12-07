#!/bin/bash
# Answer routine prompts for both clients (testuser + bob) until one of
# them reaches its Main Phase (DONE), the game ends, or an unknown prompt
# comes up.  For playing a two-client game to its end (endgame.sh).
# Usage: duoauto.sh [max_steps]   (default 40)
#   damage prompts: each player puts incoming damage on its own avatar
#   (545,705 is the local avatar on both boards); testuser's raiders take
#   theirs on the leftmost unit (190,436); bob tries his avatar, then his
#   units at the left quest (205,465 / 325,465: a raid against his units)
#   ATT_X / DMG_X: x of a testuser unit (y 445) to exert (double-click) once
#   for attack in the first response window / for damage when asked
#   BOB_PLAY=1: on bob's Main Phase (with BOB_DONE) drag his hand cards out
#   first (the first card to the ability slot, then cards to the left quest;
#   drags that don't fit do nothing), then DONE
#   BOB_DEF="x:y ...": bob double-clicks these cards of his board (545:705 =
#   his avatar) one per response window, to exert them for defense
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"
C="$H/../../LegendsOfNorrath Client"
dlg() { local log="$C/lonhost.game.log"; [ $1 = bob ] && log="$C/lonhost-bob.game.log"
        local d; d=$(grep -a -o "Setting PhaseDialog for player: 0: .*" "$log" | tail -1); echo "${d#*: 0: }"; }
last=""; same=0; bobdef=($BOB_DEF)
for i in $(seq ${1:-40}); do
    acted=
    for u in testuser bob; do
        d=$(dlg $u); act=
        case "$d" in
            *"won the game"*|*"lost the game"*|*"defeated"*|*"Victory"*|*"Defeat"*) echo "END [$u]: $d"; exit 0;;
            *"Main Phase: Play cards"*", DONE,"*)
                if [ $u = bob ] && [ -n "$BOB_DONE" ]; then
                    if [ -n "$BOB_PLAY" ]; then
                        echo "[bob] plays cards"; BOB_PLAY=
                        for drag in "65 765 685 705" "65 765 80 390" "300 765 80 390" "300 765 80 390"; do
                            LON_USER=bob "$L" drag $drag >/dev/null 2>&1; sleep 3; done
                    fi
                    act="click 675 580"
                else echo "MAIN [$u]: $d"; exit 0; fi;;
            *"Exert one card to add to your damage"*) [ $u = testuser ] && [ -n "$DMG_X" ] && act="dclick $DMG_X 445" && DMG_X= || act="click 675 580";;
            *"Select one of them, or 'Pass'"*)
                if [ $u = testuser ] && [ -n "$ATT_X" ]; then act="dclick $ATT_X 445"; ATT_X=
                elif [ $u = bob ] && [ ${#bobdef[@]} -gt 0 ]; then act="dclick ${bobdef[0]/:/ }"; bobdef=("${bobdef[@]:1}")
                else act="click 675 580"; fi;;
            *", PASS,"*|*"Are you sure"*|*", YES,"*) act="click 675 580";;
            *"take damage"*|*"Select who will take"*)   # bob: avatar, else his units at the quest
                if [ $u = testuser ]; then act="click 190 436"
                else t=("545 705" "205 465" "325 465"); [ "$u:$d" = "$last" ] && k=$(( (same + 1) % 3 )) || k=0; act="click ${t[$k]}"; fi;;
            *"Select a card to discard"*) act="click 845 752";;
            *"Select a quest for your unit"*) act="click 85 380";;   # a dragged unit missed its quest
            *"Waiting for"*|*"Please wait"*|"") ;;
            *) echo "STOP (unknown prompt) [$u]: $d"; exit 1;;
        esac
        if [ -n "$act" ]; then
            if [ "$u:$d" = "$last" ]; then same=$((same+1)); else same=0; fi
            last="$u:$d"
            [ $same -ge 4 ] && { echo "STOP (no progress) [$u]: $d"; exit 1; }
            echo "[$u] $act   <- $d" | cut -c1-170
            LON_USER=$u "$L" $act >/dev/null 2>&1; acted=1; sleep 3; break
        fi
    done
    [ -z "$acted" ] && sleep 3
done
echo "STOP (step limit)"
