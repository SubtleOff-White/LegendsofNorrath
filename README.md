# Legends of Norrath revival

A fan project to make the *Legends of Norrath* trading card game playable again
after its official servers shut down. It has two parts:

- **`host/`**: `LoNHost.exe`, a small Windows program that loads the original
  game client (`LegendsOfNorrath.dll`), gives it a window, and points it at a
  server of your choice. It runs on Windows or on Linux under Wine.
- **`server/`**: `lon_server`, a C++ server backed by MariaDB. It handles
  login, the lobby and chat, decks, collections, products and booster packs,
  matches, tournaments, observers and reconnects. The card rules run inside
  the client's own engine, either on a player's client or on a headless
  "game server" (`LoNHost.exe --gameserver`).

`tools/` holds the Python tools used to work out the protocol and data
formats, a card data dumper, a local web viewer for cards and accounts, and
test scripts. `NOTES.md` is the full working log of what has been found and
how it works.

> **The game itself is not included.** This repository has no files from the
> original client: no DLL, art, card text or data files. You need your own
> copy of the Legends of Norrath client. *Legends of Norrath* and *EverQuest*
> are trademarks of their owners; this project is not affiliated with them.

## What you need

| For | Packages (Debian/Ubuntu names) |
|---|---|
| Building the host | `gcc-mingw-w64-i686` (the client DLL is 32-bit, so the host must be too), `make` |
| Running the client on Linux | `wine` (tested with Wine 10.0) |
| Building the server | `g++` (C++17), `cmake`, `libmariadb-dev`, `libssl-dev` |
| Database | `mariadb-server` |
| Tools | `python3` (standard library only), `openssl` |
| Optional | `binutils` (`objdump`, for `tools/re/setup.sh`), `xdotool` + `scrot` (scripted UI tests) |

```bash
sudo apt install gcc-mingw-w64-i686 make wine g++ cmake libmariadb-dev libssl-dev \
                 mariadb-server python3 openssl
```

## 1. Put the client files in place

Copy your Legends of Norrath client into a folder named exactly
`LegendsOfNorrath Client` at the top of this repository. Everything (the
Makefile, the server, the tools) looks for it there.

```
LegendsofNorrath/
  LegendsOfNorrath Client/
    LegendsOfNorrath.dll
    cards.rcc  effects.rcc  foil.rcc  resources.rcc
    client.de.qm  client.fr.qm
    dbghelp.dll  libogg.dll  libtheora.dll  libvorbis.dll  libvorbisfile.dll
    Microsoft.VC80.CRT/  Microsoft.VC80.CRT.manifest
    locale/
    data/
      archetypes/  collections/  decks/  tutorial/
      campaign.dat  ban.dat  restrict.dat
  host/
  server/
  tools/
```

This folder is listed in `.gitignore`, so it never gets committed.

The server can use a client folder somewhere else with
`LON_CLIENT_DIR=/path/to/client`. The host Makefile takes `make CLIENT=/path/to/client`.

## 2. Build and install the host

```bash
make -C host            # builds host/LoNHost.exe
make -C host install    # copies it into "LegendsOfNorrath Client/"
```

To try the client on its own (the title screen, tutorials and skirmish games
against the built-in AI work with no server):

```bash
make -C host run        # = cd "LegendsOfNorrath Client" && wine LoNHost.exe
```

On Windows, build with MinGW the same way, or copy a built `LoNHost.exe` into the
client folder and run it directly.

## 3. Set up the database

The server uses its own database, so it can share a MariaDB install with
other things (EQEmu, for example):

```bash
sudo mariadb -e "CREATE DATABASE lon; CREATE USER 'lon'@'localhost' IDENTIFIED BY 'lon'; GRANT ALL ON lon.* TO 'lon'@'localhost';"
```

`lon` / `lon` is the default the server expects. To use something else, set
`LON_DB_HOST`, `LON_DB_PORT`, `LON_DB_USER`, `LON_DB_PASSWORD` and `LON_DB_NAME`.
The server creates its tables at startup from `server/sql/schema.sql`.

## 4. Build the server

```bash
cmake -S server -B server/build && cmake --build server/build -j
(cd server/build && ctest --output-on-failure)     # optional: wire format self-test
```

## 5. Load the game data from your client

The server reads products, booster contents and scenario rewards from the
database, not from the client files. Run the server once so the tables exist,
stop it, then fill them from your client:

```bash
server/build/lon_server --log=server.log    # Ctrl-C once it's up
python3 server/tools/gen_gamedata.py | mariadb -ulon -plon lon
```

Do this again if you change client versions.

## 6. Run it

```bash
server/build/lon_server --log=server.log    # gateway port 15782, main server 15783

cd "LegendsOfNorrath Client"
wine LoNHost.exe --server=127.0.0.1
```

Log in with any name and password. With the default settings an unknown name gets an
account on first login, and that first password becomes the account's password.
The name `guest` logs in as a temporary guest.

For two players on one machine, start a second client with its own name and log:

```bash
wine LoNHost.exe --server=127.0.0.1 --username=bob --log=lonhost-bob.log
```

Players on other machines connect with `--server=<this machine's address>`.

### Game servers (optional)

Without a game server, the first player's client runs the rules for each
game. For proper multiplayer, run headless game servers, which need no display:

```bash
tools/re/gameserver.sh                  # one game server (makes a Wine prefix in .wine-gameserver/)
python3 tools/gs_launcher.py --help     # or a launcher that starts and restarts them as needed
```

### TLS (optional)

Without TLS, passwords cross the network in plain text.

```bash
server/tools/make_cert.sh               # makes server/tls/server.crt + .key and prints a pin
LON_TLS_CERT=server/tls/server.crt LON_TLS_KEY=server/tls/server.key server/build/lon_server
wine LoNHost.exe --server=HOST --tls-pin=<pin>
```

`server/README.md` covers every server setting, login tickets, game servers
and load numbers.

## Extracting data from the client

All of these read your client folder and write nothing into the repository
unless you ask them to.

```bash
# Cards: stats, rules text, actions
python3 tools/carddata.py list Wolf             # cards whose name contains "Wolf"
python3 tools/carddata.py show "Card Name"      # one card in full
python3 tools/carddata.py json cards.json       # everything as JSON (~22 MB, a few seconds)

# Card rules as readable sentences
python3 tools/rules_text.py card "Savage Dire Wolf"

# Art, sounds and UI from the .rcc bundles (Qt resource files, lightly obfuscated)
python3 tools/rcc.py "LegendsOfNorrath Client/cards.rcc"                 # list files
python3 tools/rcc.py "LegendsOfNorrath Client/cards.rcc" PATH out.jpg    # extract one

# Browse it all (cards with art, sets, campaigns, accounts) in a browser
python3 tools/admin_viewer.py                   # then open http://127.0.0.1:8088/
```

For reverse engineering, `tools/re/setup.sh` disassembles the DLL into
`tools/re/work/` (about 120 MB; uses `objdump`). The other scripts in
`tools/re/` are analysis helpers and end-to-end tests that drive real clients
with `xdotool`. See `NOTES.md`.

## Repository layout

```
host/          LoNHost.exe: window, input, patches, TLS wrapper (C, mingw, 32-bit)
server/        lon_server: C++ / MariaDB server (see server/README.md)
tools/         protocol + data tools, admin viewer, load test, old Python server
tools/re/      reverse-engineering helpers and end-to-end test scripts
NOTES.md       detailed project notes and findings
```
