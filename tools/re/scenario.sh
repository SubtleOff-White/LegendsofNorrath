#!/bin/bash
# Log in as $LON_USER (default testuser) and open the Scenarios dialog
# (Home -> Tutorials/Scenarios -> Scenarios -> Select).  Pick the scenario,
# deck and difficulty by hand (or with lon.sh), then Begin (867,623).
H=$(dirname "$(readlink -f "$0")"); L="$H/lon.sh"
"$H/logintest.sh"
$L click 626 518          # close lobby tip
$L move 3 300; $L click 42 120   # sidebar -> Home
$L click 716 652          # close Home tip
$L click 880 70           # Tutorials/Scenarios
$L click 505 390          # Scenarios
$L click 690 598          # Select
sleep 2
