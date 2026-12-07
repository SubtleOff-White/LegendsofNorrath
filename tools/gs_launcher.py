#!/usr/bin/env python3
"""Game server launcher: keeps N headless game servers (LoNHost --gameserver)
running and restarts any that exit, like EQEmu's eqlaunch does for zones.

    python3 tools/gs_launcher.py [-n 2] [--server 127.0.0.1] [--control 15784]
                                 [--prefix gameserver] [--secret S] [--name launcher]

Several launchers (on this or other machines) can serve one server: give
each its own --prefix (game server names must start with "gameserver", e.g.
--prefix gameserverb runs gameserverb, gameserverb2, ...) and --name.  The
server's control port listens on 127.0.0.1 unless LON_CONTROL_LISTEN says
otherwise; off loopback it requires LON_CONTROL_SECRET, which launchers send
in their hello (--secret, or LON_CONTROL_SECRET in their environment).

Game servers are named gameserver, gameserver2, ... (each logs in as that
user; the fake server puts every gameserver* account in its pool).  They run
under Wine's null graphics driver in their own prefix (.wine-gameserver at the
project root, created on first use), so no X display is needed.

The launcher connects to the server's control port and reports starts and
exits; the server can send {"restart": user} for a game server stuck in a
game.  Before each start the launcher asks it for a one-time login ticket
({"ticket": user} -> {"ticket": user, "id": ...}) and passes it as
--sessionID=; without a control connection (or with fake_server.py, which
doesn't answer) it falls back to the old s-USER.  Ctrl-C / SIGTERM stops every game server it started,
after telling the server ({"stopping": user}), so their players get "The game
server has been stopped." (GameServiceError 27) instead of "...has crashed."
Logs: tools/re/work/launcher.log, wine-USER.log, and lonhost-USER.log in the
client folder.
"""
import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
CLIENT = os.path.join(ROOT, "LegendsOfNorrath Client")
WORK = os.path.join(ROOT, "tools", "re", "work")
PREFIX = os.path.join(ROOT, ".wine-gameserver")
# the host logs itself in (Log In at 4 s) and closes Player Tips (16 s)
CLICKS = "935,554,4000;626,518,16000"
# LON_GS_FRAME_MS: the game servers' frame loop wait (LoNHost --frame-ms; empty = its default 15)
FRAME_MS = os.environ.get("LON_GS_FRAME_MS", "")
STOP_WAIT = 8        # seconds between SIGTERM and SIGKILL
MIN_BACKOFF, MAX_BACKOFF = 2, 60
HEALTHY_AFTER = 60   # a run this long resets the backoff

_lock = threading.Lock()
_log_file = None


def log(msg):
    line = time.strftime("%H:%M:%S ") + msg
    print(line, flush=True)
    if _log_file:
        _log_file.write(line + "\n")
        _log_file.flush()


def wine_env():
    env = dict(os.environ, WINEPREFIX=PREFIX, WINEDEBUG="-all,+seh")
    env.pop("DISPLAY", None)
    env.pop("WAYLAND_DISPLAY", None)
    return env


def make_prefix():
    if os.path.isdir(PREFIX):
        return
    log(f"creating {PREFIX} (Wine null graphics driver)")
    env = wine_env()
    subprocess.run(["wineboot", "-i"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["wine", "reg", "add", r"HKCU\Software\Wine\Drivers", "/v", "Graphics",
                    "/d", "null", "/f"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def host_pids(user):
    """PIDs of running LoNHost processes logged in as `user` (Wine renames
    the process, so match its argv in /proc)."""
    want = f"--username={user}"
    pids = []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/cmdline", "rb") as f:
                argv = f.read().split(b"\0")
        except OSError:
            continue
        args = [a.decode("latin1") for a in argv if a]
        if args and args[0].endswith("LoNHost.exe") and want in args and "--gameserver" in args:
            pids.append(int(d))
    return pids


class GameServer:
    def __init__(self, user, server, tls_pin=None):
        self.user, self.server, self.tls_pin = user, server, tls_pin
        self.proc = None
        self.started = 0.0
        self.backoff = MIN_BACKOFF
        self.next_start = 0.0
        self.stopping = False

    def start(self, session):
        log_path = os.path.join(CLIENT, f"lonhost-{self.user}.log")
        if os.path.exists(log_path):
            os.replace(log_path, log_path + ".old")
        out = open(os.path.join(WORK, f"wine-{self.user}.log"), "w")
        self.proc = subprocess.Popen(
            ["wine", "LoNHost.exe", f"--server={self.server}", f"--username={self.user}",
             f"--sessionID={session}", f"--log=lonhost-{self.user}.log",
             "--gameserver", "--hidden", f"--clicks={CLICKS}"]
            + ([f"--tls-pin={self.tls_pin}"] if self.tls_pin else [])
            + ([f"--frame-ms={FRAME_MS}"] if FRAME_MS else []),
            cwd=CLIENT, env=wine_env(), stdout=out, stderr=subprocess.STDOUT,
            start_new_session=True)
        out.close()
        self.started = time.time()
        log(f"{self.user}: started (wine pid {self.proc.pid})")
        return self.proc.pid

    def alive(self):
        if self.proc is not None and self.proc.poll() is None:
            return True
        return bool(host_pids(self.user))

    def kill(self):
        """SIGTERM, then SIGKILL, every process of this game server."""
        pids = host_pids(self.user) + ([self.proc.pid] if self.proc and self.proc.poll() is None else [])
        for sig in (signal.SIGTERM, signal.SIGKILL):
            for pid in pids:
                try:
                    os.kill(pid, sig)
                except ProcessLookupError:
                    pass
            deadline = time.time() + STOP_WAIT
            while time.time() < deadline and self.alive():
                time.sleep(0.3)
            if not self.alive():
                break
            pids = host_pids(self.user)
        if self.proc:
            try:
                self.proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass


class Launcher:
    def __init__(self, args):
        self.name = args.name
        self.control = (args.server, args.control)
        p = args.prefix
        names = [p] + [f"{p}{i}" for i in range(2, args.n + 1)]
        self.secret = args.secret
        self.servers = {u: GameServer(u, args.server, args.tls_pin) for u in names}
        self.sock = None
        self.running = True
        self.tickets = {}            # user -> ticket from the server's answer
        self.ticket_cv = threading.Condition(_lock)

    # ---- control connection ------------------------------------------------
    def send(self, msg):
        with _lock:
            s = self.sock
        if not s:
            return
        try:
            s.sendall((json.dumps(msg) + "\n").encode())
        except OSError:
            pass

    def control_loop(self):
        """Stay connected to the server's control port; reconnect if it drops."""
        while self.running:
            try:
                s = socket.create_connection(self.control, timeout=5)
                s.settimeout(None)
            except OSError:
                time.sleep(3)
                continue
            with _lock:
                self.sock = s
            log(f"connected to the server's control port {self.control[1]}")
            hello = {"hello": self.name, "servers": sorted(self.servers)}
            if self.secret:
                hello["secret"] = self.secret
            self.send(hello)
            buf = b""
            try:
                while self.running:
                    data = s.recv(4096)
                    if not data:
                        break
                    buf += data
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        self.command(json.loads(line))
            except (OSError, ValueError) as e:
                log(f"control connection: {e}")
            with _lock:
                self.sock = None
            s.close()
            if self.running:
                log("control connection lost; reconnecting")
                time.sleep(3)

    def ticket(self, user, wait=5):
        """A login ticket for `user` from the server, or s-USER if none comes."""
        deadline = time.time() + 10      # at launcher start: let the control connection come up
        while self.sock is None and time.time() < deadline and self.running:
            time.sleep(0.2)
        with _lock:
            self.tickets.pop(user, None)
        self.send({"ticket": user})
        with self.ticket_cv:
            self.ticket_cv.wait_for(lambda: user in self.tickets, timeout=wait)
            t = self.tickets.pop(user, None)
        if t:
            return t
        log(f"{user}: no login ticket from the server, using s-{user}")
        return f"s-{user}"

    def command(self, msg):
        if "ticket" in msg:
            with self.ticket_cv:
                self.tickets[msg["ticket"]] = msg.get("id") or ""
                self.ticket_cv.notify_all()
            return
        user = msg.get("restart")
        if user in self.servers:
            log(f"{user}: restart requested by the server")
            gs = self.servers[user]
            gs.kill()        # the monitor loop starts it again
            gs.backoff = MIN_BACKOFF
            gs.next_start = 0
        elif user:
            log(f"restart for unknown game server {user!r} ignored")

    # ---- process monitor ---------------------------------------------------
    def monitor(self):
        for gs in self.servers.values():
            if host_pids(gs.user):
                log(f"{gs.user}: already running outside this launcher; stopping it first")
                gs.kill()
        while self.running:
            now = time.time()
            for gs in self.servers.values():
                if gs.proc is not None and not gs.alive():
                    code = gs.proc.poll()
                    ran = now - gs.started
                    log(f"{gs.user}: exited (code {code}) after {ran:.0f} s")
                    self.send({"exited": gs.user, "code": code})
                    gs.proc = None
                    gs.backoff = MIN_BACKOFF if ran >= HEALTHY_AFTER else min(gs.backoff * 2, MAX_BACKOFF)
                    gs.next_start = now + gs.backoff
                    log(f"{gs.user}: restarting in {gs.backoff} s")
                if gs.proc is None and now >= gs.next_start and self.running:
                    pid = gs.start(self.ticket(gs.user))
                    self.send({"started": gs.user, "pid": pid})
            time.sleep(1)

    def stop(self, *_):
        if not self.running:
            return
        self.running = False
        log("stopping every game server")
        for gs in self.servers.values():     # an operator stop: their players get "has been stopped"
            if gs.proc is not None and gs.alive():
                self.send({"stopping": gs.user})
        time.sleep(0.3)                      # let the server read them before the connections drop
        for gs in self.servers.values():
            gs.kill()
        log("stopped")


def main():
    global _log_file
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-n", type=int, default=int(os.environ.get("LON_GAMESERVERS", "2")),
                    help="number of game servers (default 2)")
    ap.add_argument("--server", default="127.0.0.1", help="server address (game + control)")
    ap.add_argument("--control", type=int, default=15784, help="server control port")
    ap.add_argument("--tls-pin", help="SHA-256 of the server's TLS certificate (game servers connect with TLS)")
    ap.add_argument("--name", default="launcher", help="this launcher's name")
    ap.add_argument("--prefix", default=os.environ.get("LON_GS_PREFIX", "gameserver"),
                    help="game server names: PREFIX, PREFIX2, ... (must start with gameserver)")
    ap.add_argument("--secret", default=os.environ.get("LON_CONTROL_SECRET", ""),
                    help="the server's LON_CONTROL_SECRET (default: that variable)")
    args = ap.parse_args()
    os.makedirs(WORK, exist_ok=True)
    _log_file = open(os.path.join(WORK, "launcher.log" if args.name == "launcher" else f"launcher-{args.name}.log"), "a")
    make_prefix()
    la = Launcher(args)
    signal.signal(signal.SIGTERM, lambda *_: (la.stop(), sys.exit(0)))
    signal.signal(signal.SIGINT, lambda *_: (la.stop(), sys.exit(0)))
    log(f"launcher {args.name!r}: {args.n} game server(s) -> {args.server}")
    threading.Thread(target=la.control_loop, daemon=True).start()
    la.monitor()


if __name__ == "__main__":
    main()
