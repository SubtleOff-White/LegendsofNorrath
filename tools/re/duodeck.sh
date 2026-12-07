#!/bin/bash
# Two real clients in an Open-format match with chosen decks: testuser
# creates it with $DECK1 (row in the Select Deck list: 1 Fighter, 2 Mage,
# 3 Priest, 4 Scout; default 4), bob joins with $DECK2 (default 3), both
# ready.  Ends on the game board.  Screens: work/dd_testuser.png, dd_bob.png.
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"
row() { echo $((265 + 15 * $1)); }
LON_HOSTARGS=--authority WAIT=8 "$H/logintest.sh"
LON_USER=testuser "$L" click 626 518      # close Player Tips
LON_USER=testuser "$L" click 79 48        # Create
sleep 2
# Play Format must be Open (starters fail Standard validation).  The dialog
# remembers the last format; to set it by hand: dropdown (392,370) -> Open,
# which is the 2nd entry when the current one is Standard (325,423).
LON_USER=testuser "$L" click 682 423      # Select Deck
sleep 2
LON_USER=testuser "$L" click 527 $(row ${DECK1:-4})
LON_USER=testuser "$L" click 771 633      # Open (the deck)
sleep 1
LON_USER=testuser "$L" click 699 577      # Create
sleep 2
LON_USER=bob LON_ADD=1 WAIT=8 "$H/logintest.sh"
LON_USER=bob "$L" click 626 518           # close Player Tips
LON_USER=bob "$L" click 57 214            # match tile #101: Play!
sleep 2
LON_USER=bob "$L" click 657 432           # Join Match: Select Deck
sleep 2
LON_USER=bob "$L" click 527 $(row ${DECK2:-3})
LON_USER=bob "$L" click 771 633           # Open (the deck)
sleep 1
LON_USER=bob "$L" click 682 465           # Join
sleep 3
LON_USER=bob "$L" click 416 336           # bob: Ready to go
LON_USER=testuser "$L" click 416 223      # testuser: Ready to go
sleep ${DUO_WAIT:-15}
LON_USER=testuser "$L" shot dd_testuser
LON_USER=bob "$L" shot dd_bob
C="$(readlink -f "$H/../..")/LegendsOfNorrath Client"
echo "--- clients alive: $(pgrep -c LoNHost)"
echo "--- asserts/exceptions:"; grep -h "wa_assert:\|exception" "$C/lonhost.log" "$C/lonhost-bob.log" | sort | uniq -c
echo "--- decks:"; grep -E "deck for|SelectDeck|plays '|creator deck" $H/work/fake.log
