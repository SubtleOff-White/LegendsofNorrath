#!/bin/bash
# Log in as $LON_USER (default testuser) and start a Skirmish vs the AI with the
# first Online Deck.  Ends when the game board is up (game log has a PhaseDialog).
# F11=1: then make the AI concede (tests the win path).
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"
U=${LON_USER:-testuser}
C="$H/../../LegendsOfNorrath Client"
GLOG="$C/lonhost.game.log"; [ "$U" != testuser ] && GLOG="$C/lonhost-$U.game.log"
rm -f "$GLOG"
"$H/logintest.sh"
$L click 626 518          # close lobby tip
$L move 3 300; $L click 42 120   # sidebar -> Home
$L click 716 652          # close Home tip
$L click 880 70           # Tutorials/Scenarios
$L click 505 510          # Skirmish
$L click 690 598          # Select
$L click 613 440          # deck Select
$L click 535 280          # first deck
$L click 770 633          # Open
$L click 615 489          # Begin
timeout 90 bash -c "until grep -aq 'Setting PhaseDialog' '$GLOG' 2>/dev/null; do sleep 2; done" \
  && echo "board up" || { echo "no board after 90 s"; exit 1; }
if [ -n "$F11" ]; then sleep 5; $L key F11; sleep 8; grep -a "conceded" "$GLOG" | tail -2; fi
