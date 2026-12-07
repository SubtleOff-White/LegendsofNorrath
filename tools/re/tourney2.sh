#!/bin/bash
# Tournament with several players and rounds (session 14).
#   PLAYERS="testuser bob carol"  (each logs in with --authority; seat 1 of
#   each game becomes the server)   DECKS="4 3 1" (deck list rows)
#   LON_TOURNEYS is passed to the fake server (default: 2 rounds, as many
#   players as PLAYERS).  ROUNDS=n plays n rounds: in each game both KEEP,
#   seat 2 concedes, both leave the end screen.  Screens: work/t2_*.png.
#   TURN2=1: seat 1 first ends turn 1 (DONE/YES clicks), so the authority is
#   the server when seat 2 concedes and reports the end with EndGame.
#   GS=n: n headless game servers (gameserver.sh) run the games instead (one each).
#   DROP=user: that player (best the round-1 bye) clicks "Drop from
#   Tournament" -> Drop once round 1 has launched.
#   KILL=user: in round 1 that player's client is killed mid-game (disconnect)
#   instead of conceding; the server concedes for them and drops them.
#   REJOIN=1 (with KILL, game servers, C++ server): the killed player logs in
#   again, is put back into its game (seat replay) and the tournament, and
#   the round ends as usual (seat 2 concedes).
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"; F=$H/work/fake.log
P=(${PLAYERS:-testuser bob carol}); D=(${DECKS:-4 3 1 2})
export LON_TOURNEYS=${LON_TOURNEYS:-"Swiss|70019|${#P[@]}|2|900001*1|1900001*3|1900001*1"}
row() { echo $((265 + 15 * $1)); }
join() {   # user deckrow
  LON_USER=$1 "$L" click 626 518                     # close lobby tip
  LON_USER=$1 "$L" move 3 300; LON_USER=$1 "$L" click 42 120   # sidebar -> Home
  LON_USER=$1 "$L" click 716 652                     # close Home tip
  LON_USER=$1 "$L" click 895 436                     # Tournaments
  sleep 3
  LON_USER=$1 "$L" dclick 165 170                    # queue row
  sleep 2
  LON_USER=$1 "$L" click 657 522                     # Select Deck
  sleep 2
  LON_USER=$1 "$L" click 527 $(row $2)
  LON_USER=$1 "$L" click 771 633                     # Open (the deck)
  sleep 1
  LON_USER=$1 "$L" click 682 555                     # Join
  sleep 2
}
for i in "${!P[@]}"; do   # with GS players are plain clients, else every one runs --authority
  HA=--authority; [ -n "$GS" ] && HA=
  if [ $i = 0 ]; then LON_USER=${P[0]} LON_HOSTARGS=$HA WAIT=8 "$H/logintest.sh"
  else LON_USER=${P[$i]} LON_ADD=1 LON_HOSTARGS=$HA WAIT=8 "$H/logintest.sh"; fi
done
if [ -n "$GS" ]; then     # GS=n headless game servers: gameserver, gameserver2, ...
  for g in $(seq 1 $GS); do u=gameserver; [ $g = 1 ] || u=gameserver$g; "$H/gameserver.sh" $u; done
fi
for i in "${!P[@]}"; do join ${P[$i]} ${D[$i]}; done
play_round() {   # n: play every game launched for round n
  timeout 120 bash -c "until grep -q 'round $1/' $F; do sleep 2; done"
  sleep ${GAME_WAIT:-25}
  grep "launched: " $F | tail -n +$((GAMES + 1)) | while read -r line; do
    set -- ${line##*launched: }; a=$1; b=$2
    echo "--- round $R game: $a vs $b"
    if [ $R -gt 1 ]; then      # close the previous round's Tournament Results
      LON_USER=$a "$L" click 767 673; LON_USER=$b "$L" click 767 673; sleep 1
    fi
    LON_USER=$a "$L" click 675 599; sleep 2          # KEEP
    LON_USER=$b "$L" click 675 599; sleep 8          # KEEP
    if [ -n "$TURN2" ]; then   # seat 1 ends turn 1 so the authority takes over (EndGame test)
      for k in 1 2 3; do LON_USER=$a "$L" click 675 580; sleep 4; done
      sleep 6
    fi
    LON_USER=$b "$L" shot t2_r${R}_$b
    if [ "$R" = 1 ] && [ -n "$KILL" ] && { [ "$KILL" = $a ] || [ "$KILL" = $b ]; }; then
      # KILL=user: that client's process dies mid-game instead of a concede
      pid=$(pgrep -af "LoNHost.exe" | awk -v u="--username=$KILL" '$2=="LoNHost.exe" && $4==u {print $1}')
      echo "--- killing $KILL (pid $pid)"; kill $pid; sleep 8
      if [ -n "$REJOIN" ]; then
        LON_USER=$KILL LON_ADD=1 WAIT=5 "$H/logintest.sh"
        timeout 120 bash -c "until grep -q '$KILL is back: rejoining' $F; do sleep 2; done"; sleep 15
        grep -E "$KILL is back|tournament .*$KILL" $F | tail -3
        LON_USER=$KILL "$L" shot t2_back_$KILL
      else
      LON_USER=$a "$L" shot t2_r${R}_$a; LON_USER=$b "$L" shot t2_r${R}_$b
      for u in $a $b; do [ $u = "$KILL" ] && continue
        LON_USER=$u "$L" click 776 575; sleep 2; LON_USER=$u "$L" click 675 580; sleep 3; done
      continue
      fi
    fi
    LON_USER=$b "$L" click 37 588; sleep 2           # Game Menu
    LON_USER=$b "$L" click 511 379; sleep 2          # Concede All Games in this Match
    LON_USER=$b "$L" click 627 422; sleep 5          # Yes
    LON_USER=$a "$L" shot t2_r${R}_$a
    for u in $a $b; do
      LON_USER=$u "$L" click 776 575; sleep 2        # Victory/Defeat: OK
      LON_USER=$u "$L" click 675 580; sleep 3        # Exit -> Tournaments
    done
  done
}
if [ -n "$DROP" ]; then
  timeout 120 bash -c "until grep -q 'round 1/' $F; do sleep 2; done"; sleep 3
  LON_USER=$DROP "$L" click 631 539; sleep 3          # Drop from Tournament
  LON_USER=$DROP "$L" click 624 449; sleep 3          # prompt: Drop
  LON_USER=$DROP "$L" shot t2_drop_$DROP
fi
GAMES=0
for R in $(seq 1 ${ROUNDS:-0}); do
  play_round $R
  GAMES=$(grep -c "launched: " $F)
  sleep ${BREAK_WAIT:-15}
done
for u in "${P[@]}"; do LON_USER=$u "$L" shot t2_$u; done
C="$(readlink -f "$H/../..")/LegendsOfNorrath Client"
echo "--- clients alive: $(pgrep -c LoNHost)"
echo "--- asserts/exceptions:"; grep -h "wa_assert:\|exception" "$C"/lonhost*.log | sort | uniq -c | head
echo "--- tournament:"; grep -E "tournament|fee:|deck for|plays '|no handler|game end|EndGame|prize|refused" $F | grep -v "kept as a member" | tail -40
