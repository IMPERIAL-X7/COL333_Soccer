"""
Start our private league: our own bot endpoints plus the match site.

    ../.venv/bin/python start_league.py            (from league/)

- Each of our submission variants gets a bot endpoint (tournament/server.py
  from the assignment repo) on 127.0.0.1:5101.. with a private token kept in
  instance/secrets.json, and is registered in instance/registry.csv.
- The site (app.py) runs on 127.0.0.1:$PORT (default 5050) with the shared
  password from instance/secrets.json (generated once). Forward that port
  publicly in VS Code to let friends in.
Ctrl-C stops everything.
"""
import csv
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

LEAGUE = Path(__file__).resolve().parent
REPO = LEAGUE.parent
PY = REPO / ".venv" / "bin" / "python"
INSTANCE = LEAGUE / "instance"
SECRETS = INSTANCE / "secrets.json"
REGISTRY = INSTANCE / "registry.csv"
HEADERS = ["Timestamp", "NAME1_NAME2", "Submission identifier",
           "Health status OK", "Consent", "Public endpoint", "API token"]
OUR_TEAM = "imperial"          # first name of our entries: imperial_<variant>
VARIANTS = ["balanced", "adaptive", "sparse", "press", "dense"]
FIRST_BOT_PORT = 5101


def load_secrets():
    INSTANCE.mkdir(parents=True, exist_ok=True)
    data = json.loads(SECRETS.read_text()) if SECRETS.exists() else {}
    data.setdefault("site_password", secrets.token_urlsafe(9))
    data.setdefault("flask_secret_key", secrets.token_hex(32))
    tokens = data.setdefault("bot_tokens", {})
    for v in VARIANTS:
        tokens.setdefault(v, secrets.token_urlsafe(32))
    SECRETS.write_text(json.dumps(data, indent=2))
    os.chmod(SECRETS, 0o600)
    return data


def register_our_bots(data):
    """Append a registry row for each variant whose endpoint/token is not
    already the latest entry (the site uses the newest row per team)."""
    rows = []
    if REGISTRY.exists():
        with open(REGISTRY, newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
    else:
        with open(REGISTRY, "w", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerow(HEADERS)
    latest = {r["NAME1_NAME2"]: r for r in rows}
    with open(REGISTRY, "a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        for i, v in enumerate(VARIANTS):
            name = f"{OUR_TEAM}_{v}"
            endpoint = f"http://127.0.0.1:{FIRST_BOT_PORT + i}"
            token = data["bot_tokens"][v]
            old = latest.get(name)
            if old and old["Public endpoint"] == endpoint and old["API token"] == token:
                continue
            w.writerow([datetime.now().astimezone().isoformat(timespec="seconds"), name, v,
                        "Yes", "Yes, I understand my agent will play remotely", endpoint, token])


# league matches use simulator ports 6200-6399 (lanes 50 apart); every
# process of a match names its port on its command line
MATCH_PROCESS = re.compile(r"(--server-port 6[23]\d\d\b|server::port=6[23]\d\d\b|"
                           r"\s-p 6[23]\d\d\b|league/engine_runner\.py)")


def reap_matches():
    """Stop match processes left over from the site (they run in their own
    sessions, so stopping the site alone leaves them behind)."""
    me = {os.getpid(), os.getppid()}
    found = []
    for d in os.listdir("/proc"):
        if not d.isdigit() or int(d) in me:
            continue
        try:
            cmd = open(f"/proc/{d}/cmdline", "rb").read().replace(b"\0", b" ").decode(errors="replace")
        except OSError:
            continue
        if MATCH_PROCESS.search(cmd):
            found.append(int(d))
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in found:
            try:
                os.kill(pid, sig)
            except (ProcessLookupError, PermissionError):
                pass
        if found and sig == signal.SIGTERM:
            time.sleep(2)
    return len(found)


def main():
    n = reap_matches()
    if n:
        print(f"Stopped {n} leftover match processes from a previous run.")
    data = load_secrets()
    register_our_bots(data)
    procs = []
    logs = INSTANCE / "logs"
    logs.mkdir(exist_ok=True)
    for i, v in enumerate(VARIANTS):
        agent = REPO / "submissions" / v / "agent.py"
        out = open(logs / f"bot_{v}.log", "w")
        procs.append(subprocess.Popen(
            [str(PY), "tournament/server.py", "--agent", str(agent), "--class", "Agent1",
             "--host", "127.0.0.1", "--port", str(FIRST_BOT_PORT + i),
             "--token", data["bot_tokens"][v]],
            cwd=REPO, stdout=out, stderr=subprocess.STDOUT, start_new_session=True))
    env = dict(os.environ,
               BOT_REGISTRY_CSV=str(REGISTRY),
               SITE_PASSWORD=data["site_password"],
               FLASK_SECRET_KEY=data["flask_secret_key"],
               FOOTBALL_ENGINE_ROOT=str(LEAGUE),
               FOOTBALL_ENGINE_PYTHON=str(PY),
               PORT=os.environ.get("PORT", "5050"),
               # remote bots behind a relay tunnel need ~10 min per match;
               # the site's 420 s default would discard those matches
               MATCH_MAX_SECONDS=os.environ.get("MATCH_MAX_SECONDS", "4800"))
    site_out = open(logs / "site.log", "w")
    procs.append(subprocess.Popen([str(PY), "app.py"], cwd=LEAGUE, env=env,
                                  stdout=site_out, stderr=subprocess.STDOUT,
                                  start_new_session=True))
    print(f"League site : http://127.0.0.1:{env['PORT']}  (forward this port, visibility Public)")
    print(f"Password    : {data['site_password']}   (share only with your friends)")
    print(f"Our bots    : {', '.join(f'{OUR_TEAM}_{v}' for v in VARIANTS)} on ports "
          f"{FIRST_BOT_PORT}-{FIRST_BOT_PORT + len(VARIANTS) - 1}")
    print(f"Registry    : {REGISTRY}")
    print(f"Logs        : {logs}")
    print("Ctrl-C to stop.", flush=True)

    def stop(*_):
        for p in procs:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        time.sleep(1)
        n = reap_matches()
        print(f"Stopped the site, our bots{f' and {n} match processes' if n else ''}.", flush=True)
        sys.exit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGHUP, stop)          # terminal closed
    while True:
        for p in procs:
            if p.poll() is not None:
                print(f"process {p.args[1]} exited with {p.returncode}; see {logs}", flush=True)
                stop()
        time.sleep(2)


if __name__ == "__main__":
    main()
