"""Fixed public engine bootstrap; all live children share the caller's group.

Invoked only by peer_live_runner with a locally generated owner-only spec. No
code, config path, class or command is taken from the assignment. --engine and
--team are internal trusted-runtime roles, not remotely supplied entrypoints.
"""

import argparse
import hashlib
import os
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "support" / "runtime"


def allocate_sequence(path, token):
    """Atomic capability-wide sequence allocation across every player process.

    The private ledger is per accepted lease, never reset within a match. A crash
    can skip a reserved number but cannot reuse it. SDK accepts unordered proofs.
    Journal mode stays at the SQLite default. Setting it on every decision while
    the other players have this file open raises "database is locked" at once.
    That exception is logged as a student crash and the finished replay is dropped.
    """
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    os.chmod(path, 0o600)
    capability = hashlib.sha256(token.encode("ascii")).hexdigest()
    deadline = time.monotonic() + 5
    while True:
        try:
            with sqlite3.connect(path, timeout=5) as connection:
                connection.execute("PRAGMA busy_timeout=5000")
                connection.execute("CREATE TABLE IF NOT EXISTS sequences (cap TEXT PRIMARY KEY, n INTEGER NOT NULL)")
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute("SELECT n FROM sequences WHERE cap=?", (capability,)).fetchone()
                number = row[0] if row else 0
                if number >= 100000:
                    raise RuntimeError("peer capability sequence exhausted")
                connection.execute("INSERT INTO sequences VALUES (?,?) ON CONFLICT(cap) DO UPDATE SET n=excluded.n",
                                   (capability, number + 1))
            return number
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() or time.monotonic() >= deadline:
                raise
            time.sleep(0.01)


def _imports():
    for path in (ROOT, RUNTIME, ROOT / "tournament"):
        sys.path.insert(0, str(path))


def _contained_popen():
    original = subprocess.Popen

    def contained(*args, **kwargs):
        # Trusted start.py normally detaches proxy shells. Contain all those
        # descendants so cancellation can kill even orphaned proxy/RPC children.
        kwargs.pop("preexec_fn", None)
        kwargs["start_new_session"] = False
        return original(*args, **kwargs)

    subprocess.Popen = contained


def _team(argv):
    import psutil
    _contained_popen()
    original_killpg = os.killpg

    def kill_children(group, sig):
        if group != os.getpgrp():
            return original_killpg(group, sig)
        for process in reversed(psutil.Process().children(recursive=True)):
            try:
                process.send_signal(sig)
            except psutil.NoSuchProcess:
                pass

    # start.py's normal cleanup must not signal its shared parent group.
    os.killpg = kill_children
    sys.argv = [str(RUNTIME / "start.py"), *argv]
    os.chdir(RUNTIME)
    runpy.run_path(str(RUNTIME / "start.py"), run_name="__main__")


def _engine(argv):
    from support.runtime import a3
    _contained_popen()

    def signal_children(procs, sig):
        for process in procs:
            try:
                process.send_signal(sig)
            except ProcessLookupError:
                pass

    def spawn_teams(processes, environment, args, settings, teams):
        formation = a3.FORMATIONS.get(settings.size, a3.FORMATIONS[11])
        for name, mode, cls, submission in teams:
            output = str(RUNTIME / "runlogs" / f"{settings.stamp}_{name}.out")
            processes.output_paths[name] = output
            processes.start(
                [sys.executable, "-I", str(Path(__file__).resolve()), "--team",
                 "-t", name, "--use-different-rpc-port", "--server-port", str(args.port),
                 "--disable-log-file"],
                a3._team_env(environment, args, settings, mode, cls, submission, formation), output,
            )

    a3._signal_groups = signal_children
    a3._spawn_teams = spawn_teams
    sys.argv = [str(RUNTIME / "a3.py"), *argv]
    os.chdir(RUNTIME)
    raise SystemExit(a3.main())


def _match(spec_path, port):
    from tournament.peer_live_runner import _read_json, _write_private
    from tournament import run
    spec_path = Path(spec_path).resolve()
    spec = _read_json(spec_path)
    manifest = spec["assignment"]["manifest"]
    # No reroll: both roster and aliases retain manifest order.
    roster = [{"id": team["id"], "name": team["name"], "endpoint": team["endpoint"]}
              for team in manifest["teams"]]
    args = SimpleNamespace(conf=ROOT / "tournament" / "tournament.conf", size=5,
                           half=75, port=port, request_timeout=5,
                           network_margin_ms=900, decision_safety_ms=50,
                           peer_spec=str(spec_path))
    # The public manifest match ID remains the wire match ID; a fixed safe local
    # stamp avoids interpreting arbitrary identifiers as filesystem paths.
    os.environ["TOURNAMENT_PEER_MATCH_ID"] = manifest["match_id"]
    result = run.run_match(roster, {"left_index": 0, "right_index": 1}, args, "peer", port)
    _write_private(spec_path.parent / "result.json", {
        "valid": result.get("valid") is True and result.get("return_code") == 0,
        "score_team1": result.get("left_score"), "score_team2": result.get("right_score"),
    })


def main():
    _imports()
    if len(sys.argv) > 1 and sys.argv[1] in ("--engine", "--team"):
        return (_engine if sys.argv[1] == "--engine" else _team)(sys.argv[2:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    _match(args.spec, args.port)


if __name__ == "__main__":
    main()
