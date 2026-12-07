#!/bin/bash
# Join checks (session 34, C++ server): testuser creates a practice match,
# bob joins it, then carol clicks Play! on the full match -> "The match is
# full." (GameServiceError 24).  Screens: work/join_*.png.
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"; C="$H/../../LegendsOfNorrath Client"
export LON_SERVER=${LON_SERVER:-cpp} LON_EVENTS=${LON_EVENTS:-0}   # no event tiles: Practice Game stays at the top
LON_USER=testuser WAIT=8 "$H/logintest.sh"
LON_USER=testuser "$L" click 626 518      # close Player Tips
LON_USER=testuser "$L" click 887 175      # Practice Game: PLAY NOW!
LON_USER=bob LON_ADD=1 WAIT=8 "$H/logintest.sh"
LON_USER=bob "$L" click 626 518
LON_USER=bob "$L" click 57 214            # match tile #101: Play!
for _ in 1 2 3; do grep -q "group=101 role=2" $H/work/fake.log && break; sleep 2; LON_USER=bob "$L" click 57 214; done
LON_USER=carol LON_ADD=1 WAIT=8 "$H/logintest.sh"
LON_USER=carol "$L" click 626 518
sleep 2
LON_USER=carol DELAY=4 "$L" click 57 214  # Play! on the full match
LON_USER=carol "$L" shot join_full
echo "--- server:"; grep -E "Join v|join refused" "$H/work/fake.log" | tail -8
echo "--- asserts:"; grep -h "wa_assert:\|exception" "$C"/lonhost*.log | sort | uniq -c | head
