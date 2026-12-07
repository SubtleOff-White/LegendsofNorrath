#!/bin/bash
# Observer test (session 27, C++ server): gsduo.sh (testuser + bob in a game
# on a headless game server), then carol logs in and clicks the match tile's
# eye (Observe).  NOGAME=1: skip gsduo.sh (a game is already running).
# Screens: work/obs_*.png.  Logs: lonhost-carol.log / .game.log.
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"; C="$H/../../LegendsOfNorrath Client"
export LON_SERVER=${LON_SERVER:-cpp}
[ -n "$NOGAME" ] || "$H/gsduo.sh" > "$H/work/obs_gsduo.out" 2>&1
LON_USER=carol LON_ADD=1 WAIT=8 "$H/logintest.sh"
LON_USER=carol "$L" click 626 518                  # close Player Tips
sleep 2
LON_USER=carol DELAY=8 "$L" click 121 207          # the tile's eye: Observe
LON_USER=carol "$L" shot obs_carol
echo "--- server:"; grep -E "observ|snapshot|SerializedGame" "$H/work/fake.log" | tail -8
echo "--- carol:"; grep -h "exception\|Reconstruct\|wa_assert:" "$C/lonhost-carol.log" "$C/lonhost-carol.game.log" | head
