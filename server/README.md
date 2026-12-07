# lon_server

The C++ Legends of Norrath server: gateway + main server on MariaDB, for
everything outside the rules engine (the engine runs in `LoNHost --gameserver`).
It is being ported piece by piece from `tools/fake_server.py`, which stays the
reference (and the full-featured server) for everything not listed below.

## Build

```bash
cmake -S server -B server/build && cmake --build server/build -j
(cd server/build && ctest --output-on-failure)   # wire format vs tools/lonproto.py
```

Needs a C++17 compiler, CMake, MariaDB Connector/C (`libmariadb-dev`) and OpenSSL (`libssl-dev`).

## Database

Its own database, so it can share a MariaDB with EQEmu:

```bash
sudo mariadb -e "CREATE DATABASE lon; CREATE USER 'lon'@'localhost' IDENTIFIED BY 'lon'; GRANT ALL ON lon.* TO 'lon'@'localhost';"
```

The server applies `sql/schema.sql` at startup (every statement re-runnable).
Tables: `accounts`, `account_properties` (raw ValueData per key),
`decks` (serialized EQDeck per DeckID), `collection_changes` (instances
added/removed on top of `default.cln`), `rewards_granted`, `login_tickets`, and the game data
tables `scenario_rewards` (reward cards per scenario, from `campaign.dat`),
`products` (openable products: name, set, deck/booster/unknown) and
`booster_pool` (base printings per set and rarity), so the server never
parses card data itself.

Fill the game data tables once (and again if the client data changes); the
server logs a warning at startup while they're empty:

```bash
python3 server/tools/gen_gamedata.py | mariadb -ulon -plon lon
```

To copy the fake server's stored data (`tools/accounts`, `tools/decks`) in:

```bash
python3 server/tools/import_python_store.py | mariadb -ulon -plon lon
```

## Run

```bash
server/build/lon_server --log=server.log      # ports 15782 (gateway) + 15783 (main)
# client side, as with the fake server:
tools/re/logintest.sh                          # the test scripts start this server (LON_SERVER=fake: the old Python one)
```

## Login tickets

`--sessionID=` logins (`LoginCommand_SendSessionID`) need a one-time ticket
from the `login_tickets` table (`LON_TICKETS=0` accepts any session ID, as
the Python server does).  A ticket names the account, works once, and expires
after `LON_TICKET_TTL` seconds (300).  Ways to get one:

- `server/build/lon_server --issue-ticket=NAME` prints a fresh ticket (same DB settings as the server);
  `tools/re/ticket.sh NAME` wraps it for the test scripts (falls back to `s-NAME` without `lon_server`).
- A launcher on the control port sends `{"ticket": user}` for one of its own game servers
  (`gameserver*`, named in its hello) and gets `{"ticket": user, "id": ...}`; `tools/gs_launcher.py` does this before every start.
- Anything with access to the database (an EQEmu hand-over later):
  `INSERT INTO login_tickets (ticket, account_name, issuer, expires_at) VALUES (<random>, 'name', 'eqemu', NOW() + INTERVAL 5 MINUTE)`.

Password logins (`SendPassword`) and the guest name are unchanged.

## TLS

```bash
server/tools/make_cert.sh          # self-signed server/tls/server.crt + .key, prints the pin
LON_TLS_CERT=server/tls/server.crt LON_TLS_KEY=server/tls/server.key server/build/lon_server
wine LoNHost.exe --server=HOST --tls-pin=<pin> ...
```

With a certificate the gateway and main ports take TLS (1.2; OpenSSL) and,
unless `LON_TLS_REQUIRED=1`, still plain connections: the first byte decides
(0x16 = a TLS handshake, our frames start with 0).  The server logs the
certificate's SHA-256 at startup.  The host side (`host/tls.c`) hooks the
DLL's `connect`, does the handshake with Schannel and checks the certificate
(`--tls-pin=` for a self-signed one, `--tls` for a CA-signed one checked
against the `--server=` name), then relays the DLL's plain bytes through a
loopback socket; a failed check shows the client's own "Login Failure".
Test scripts: `LON_TLS=1 [LON_TLS_REQUIRED=1] tools/re/logintest.sh`
(also `gameserver.sh`, `fullgame.sh`, ...); `gs_launcher.py --tls-pin=`.
`tests/login_probe.py` talks TLS with `LON_TLS=1`.

Settings: environment `LON_*` or `--name=value` (see the top of `src/main.cpp`):
listen/public address, ports, client folder, DB connection, `LON_AUTO_CREATE`
(unknown names get an account on first login, default on), `LON_GUEST`, `LON_EVENTS`,
`LON_COPIES`, `LON_HEXDUMP=1` (dump every message).

## What's ported

| Area | Messages |
|---|---|
| Gateway | `GatewayCommand_GetConnectionServer` |
| Guests | the name "guest" (password or session ID) → temporary `GuestN` with flag `ConventionGuest` (client: no trades, no tournaments), deleted on disconnect; `LON_GUEST=0` off |
| Login | `SendPassword` (salted SHA-256 in the DB; the first password login sets it; wrong password → explanation 1 "Authentication Failure"), `SendSessionID` (one-time login ticket, see "Login tickets"), `Results` v5; a second login of the same account drops the first connection |
| Lobby | `IntroduceAccount` (stored properties + feature flags), `AddGroups` (lobbies 2, 3, 5, 9, 10), `Join`, `ChangeLobbyDisplay`, `ChangeStatus`, `Leave`, `SendText` (public + private), `Ping`, disconnect → `Leave` to the others |
| Account | `SetPreferences` (merged per key), `RecordSinglePlayerGame` (a scenario win is remembered), `SetCampaignStatus` → scenario reward card (per scenario/archetype/difficulty, Hard = foil) → `SynchronizationCommand_StartDelivery` + `Complete` |
| Decks | `PopulateOnlineDeckData` (starters + saved), `AddOnlineDeck`, `DeleteOnlineDeck` |
| Collection | `SynchronizationCommand_Start/Update/StartInstances/SendInstances/Complete` |
| Products | `ProcessBulkFulfillment` → `RemoveInstances` + `StartDelivery` + `Complete` per product: starter/tournament decks from `data/decks/<id>.eqd`, boosters rolled (`LON_PACK` 11,3,1, `LON_LOOT_CHANCE` / `LON_FOIL_CHANCE` 0.2, loot game = account property 1220) |
| Matches | empty matches removed (`LobbyCommand_RemoveGroups` when the last member leaves; the Python server never did), client `AddGroups` (create: the server picks the ID from 101, patches it in and broadcasts; creator's deck; matches, tournament groups and tournament games share one ID space that skips IDs in use), `Join`/`Leave` of match groups (the Join opens the match dialog), `MatchCommand_SetReady` (all ready → launch), `MatchCommand_SelectDeck` (joiner's deck) |
| Games | `EQMatchCommand_LaunchGame`, `EQGameCommand_SetupGame`, `ReadyForStartOfGame` → `SelectDeckForPlayer` (chosen deck, practice starter, or `LON_TEST_DECK<seat>`), the game-command relay (authority client or game server, tagged targets), `EndGame` reports, `ConcedeGame`; disconnect → forfeit (forged concede) or abort |
| Tournaments | queues from `LON_TOURNEYS` (type-5 groups under lobby 5, sent at login), queue `Join` with the Entry Choices pick + `SelectDeck`, fee check / `RemoveInstances`, tournament group (type 8, role 3), Swiss rounds with byes, one game per pairing on the tournament group (authority or game server), `UpdateTournament` / `SetTournament` v2 / `DisplayStats` v2 / `StartTournamentMsg` / `InfoEnumMessage`, back-in-lobby wait, `LobbyCommand_Concede` drop, disconnect = kept `LON_RECONNECT_WAIT` s (back: tournament state + its game resumed; else forfeit + drop; still away at the next pairing: drop), prizes by place + guaranteed prize |
| Observers | running game-server games show as in progress (`MatchCommand_SetMatchState` 4, also at login); the tile's eye = `LobbyCommand_Join` role 3 → LaunchGame, SetupGame (local player 3), `SetObserverMode`, a replay of the public stream (the game server's observer player 3), `EndObserverMode` (draws the queued board), then live; players get enum 29 "begins observing" |
| Reconnect | a player's disconnect in a game-server game (tournament games too, since session 28) keeps the seat `LON_RECONNECT_WAIT` s (180; 0 = forfeit at once, the old behaviour): enum 4 to the others; logging in again → `SetFlag` 1, LaunchGame + SetupGame, `SetObserverMode`, a replay of the seat's log (what the game server sent it + its own moves), `EndObserverMode`, `SetFlag` 2, enum 28 "rejoined"; no return in time → forfeit.  The client side of the replay needs the session-28 host (replayed DONE confirmed, stale re-sends dropped, observer flag off for a seat) |
| Game servers | `gameserver*` accounts join the pool after `LON_GS_READY_DELAY`; hidden from the players (never introduced, no lobby member); several games per process (`LON_GS_GAMES`), launch queue, `GameServiceError` (all down / crashed / stopped: a launcher sends `{"stopping": user}` before an operator stop, its games then get type 27), stuck game server reset; launcher control port 15784 (JSON lines, `tools/gs_launcher.py`; several launchers, see "Game servers and load") |

Client-sent account IDs are checked against the logged-in account (the
Python server trusted them).

## Game servers and load

Measured in session 30 with `tools/loadtest.py` (protocol bots, no Wine
clients; `tools/re/loadtest.sh` restarts everything and runs it):

- One game server process: ~270 MB at rest, about +8 MB per running game by
  turn 30 (30 games at once: 533 MB peak; the heap is reused, not returned).
  CPU: ~23% of a core idle (the lobby UI's frame loop), ~40-50% with 8-30
  games at 3-5 turns/s in total.  `--frame-ms=50` (`LON_GS_FRAME_MS=50` for
  `gameserver.sh` / `gs_launcher.py`) halves the idle cost for ~5% fewer turns.
  Its host holds up to 64 games (finished ones 15 s more).
- `LON_GS_GAMES` (default 4) caps games per game server; keep it at 48 or
  below.  A finished game counts against it for `LON_GS_SLOT_HOLD` seconds
  (20), longer than the host keeps it, so the host's table can't overflow.
- `lon_server`: ~11 MB with 60 bot connections.  A finished game and its
  replay logs (~20 KB for a 30-turn pass-only game) are dropped
  `LON_GAME_KEEP` seconds (60) after the end.
- Stuck games: a running game with no game command from anyone for
  `LON_GAME_IDLE` seconds (1800; 0 = never) is ended for its players and
  observers (EndGame, no result; a tournament game is voided) and written off
  on its game server.  A game that is over here (forfeit, concede, abort, or
  already forgotten) but whose game server sent no `EndGame` within
  `LON_GS_FREE_WAIT` seconds (30) is written off too.  Writing off a game
  server's last game takes it out of the pool (its launcher restarts it);
  otherwise the game keeps a slot in that host's table until it restarts.
- Several launchers: give each its own `--prefix` (gameserver, gameserverb,
  ...) and `--name`; the server refuses names another launcher claims.  For
  launchers on other machines set `LON_CONTROL_LISTEN=0.0.0.0` (and
  `LON_LISTEN` for their game servers); then `LON_CONTROL_SECRET` is required
  and launchers send it in their hello (`--secret` / `LON_CONTROL_SECRET`).
  The control port is plain TCP: keep it on a private network.


`tools/re/logintest.sh` starts this server by default and links
`work/fake.log` to its log, so the other test scripts (`duo.sh`,
`fullgame.sh`, `gsduo.sh`, `launchtest.sh`, `tourney.sh`, `tourney2.sh`) run
against it unchanged.

## Code

- `src/wire.*`: wire format (compact ints, strings, headers, ValueData, PropertySet); `class_ids.inc` is generated from `tools/class_ids.json` by `tools/gen_class_ids.py`.
- `src/net.*`: single-threaded epoll loop, framing, buffered non-blocking writes, TLS (OpenSSL memory BIOs).
- `src/db.*`: MariaDB store.
- `src/server.*`: message handlers (one `h_*` per client message): login, lobby, account, decks, collection.
- `src/products.cpp`: opening products, booster rolls.
- `src/tourney.cpp`: tournament queues, rounds, drops, prizes.
- `src/games.cpp`: matches, games, the in-game relay, game servers, the launcher control port (`src/json.*`).
- `src/messages.h`: message builders shared by the two.
- `tools/`: `make_cert.sh` (self-signed TLS certificate), `gen_class_ids.py`, `import_python_store.py` (fake server's stored data → SQL), `gen_gamedata.py` (game data tables from the client's data files).
- `tests/`: `wire_check.py` (ctest), `login_probe.py` (scripted login; diff its output between the two servers), `deck_probe.py` (deck save/delete round trip).
