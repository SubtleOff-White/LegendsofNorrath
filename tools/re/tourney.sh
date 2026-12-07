#!/bin/bash
# Two real clients join the Open tournament queue (#301) with chosen decks
# ($DECK1 for testuser, $DECK2 for bob; rows 1 Fighter .. 4 Scout).  When the
# queue is full the server takes the Event Pass fees and launches the game.
# FINISH=1 then plays it out (bob concedes; prizes delivered).
# Screens: work/tq_testuser.png, work/tq_bob.png.
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"
row() { echo $((265 + 15 * $1)); }
join() {   # user deckrow
  LON_USER=$1 "$L" click 626 518                     # close lobby tip
  LON_USER=$1 "$L" move 3 300; LON_USER=$1 "$L" click 42 120   # sidebar -> Home
  LON_USER=$1 "$L" click 716 652                     # close Home tip
  LON_USER=$1 "$L" click 895 436                     # Tournaments
  sleep 3
  LON_USER=$1 "$L" dclick 165 170                    # queue row #301
  sleep 2
  LON_USER=$1 "$L" click 657 522                     # Select Deck
  sleep 2
  LON_USER=$1 "$L" click 527 $(row $2)
  LON_USER=$1 "$L" click 771 633                     # Open (the deck)
  sleep 1
  LON_USER=$1 "$L" click 682 555                     # Join
  sleep 2
}
LON_HOSTARGS=--authority WAIT=8 "$H/logintest.sh"
join testuser ${DECK1:-4}
LON_USER=bob LON_ADD=1 WAIT=8 "$H/logintest.sh"
join bob ${DECK2:-3}
sleep ${TQ_WAIT:-20}
if [ -n "$FINISH" ]; then   # FINISH=1: both KEEP, bob concedes the match, both Exit
  LON_USER=testuser "$L" click 675 599; sleep 2      # KEEP
  LON_USER=bob "$L" click 675 599; sleep 8           # KEEP
  LON_USER=bob "$L" click 37 588; sleep 2            # Game Menu
  LON_USER=bob "$L" click 511 379; sleep 2           # Concede All Games in this Match
  LON_USER=bob "$L" click 627 422; sleep 5           # Yes
  LON_USER=testuser "$L" click 776 575; sleep 2      # Victory: OK
  LON_USER=testuser "$L" click 675 580; sleep 3      # Exit -> Tournaments lobby
fi
LON_USER=testuser "$L" shot tq_testuser
LON_USER=bob "$L" shot tq_bob
C="$(readlink -f "$H/../..")/LegendsOfNorrath Client"
echo "--- clients alive: $(pgrep -c LoNHost)"
echo "--- asserts/exceptions:"; grep -h "wa_assert:\|exception" "$C/lonhost.log" "$C/lonhost-bob.log" | sort | uniq -c
echo "--- tournament:"; grep -E "tournament|fee:|deck for|plays '|SetupGame to|no handler|game end|prize" -A0 $H/work/fake.log | grep -v "^--" | tail -30
