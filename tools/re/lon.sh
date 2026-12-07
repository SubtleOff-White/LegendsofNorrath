#!/bin/bash
# usage: [LON_USER=name] lon.sh click X Y [button] | dclick X Y | drag X1 Y1 X2 Y2 | move X Y | shot NAME | key KEYS | type TEXT  (coords = game client coords)
S=$(dirname "$(readlink -f "$0")")/work
# Target the client of $LON_USER (default testuser): the host titles its window
# "Legends of Norrath - NAME".  --onlyvisible skips a hidden same-named helper.
WID=$(xdotool search --onlyvisible --name "^Legends of Norrath - ${LON_USER:-testuser}$" | head -1)
[ -z "$WID" ] && { echo "lon.sh: no window for ${LON_USER:-testuser}" >&2; exit 1; }
up() { xdotool windowactivate --sync $WID 2>/dev/null; sleep 0.3; }
case "$1" in
  click) up; xdotool mousemove --window $WID $2 $3; sleep 0.2; xdotool click ${4:-1}; sleep ${DELAY:-1.5};;
  dclick) up; xdotool mousemove --window $WID $2 $3; sleep 0.2; xdotool click --repeat 2 --delay 120 1; sleep ${DELAY:-1.5};;
  drag)  up; xdotool mousemove --window $WID $2 $3; sleep 0.2; xdotool mousedown 1; sleep 0.3
         for i in 1 2 3 4 5 6 7 8; do xdotool mousemove --window $WID $(( $2 + ($4-$2)*i/8 )) $(( $3 + ($5-$3)*i/8 )); sleep 0.08; done
         sleep 0.3; xdotool mouseup 1; sleep ${DELAY:-1.5};;
  move)  up; xdotool mousemove --window $WID $2 $3; sleep ${DELAY:-1};;
  key)   xdotool windowactivate --sync $WID 2>/dev/null; xdotool key $2; sleep 1;;
  type)  xdotool windowactivate --sync $WID 2>/dev/null; xdotool type --delay 80 "$2"; sleep 1;;
  shot)  up; scrot -o $S/full.png; cp $S/full.png $S/$2.png;;
esac
