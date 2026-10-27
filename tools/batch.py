"""
Run a batch of matches and summarise them with the assignment's tiebreak stats.

    python3 tools/batch.py --left :Agent1 --right full -n 6 -j 3
    python3 tools/batch.py --left :Agent1 --right :Agent2 -n 4 --tag v1_vs_passive

Each match is a3.py on its own server port (rpc ports are already random).
Results are appended to runlogs/batch/<tag>.csv. Not part of the submission.
"""
import argparse
import csv
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOGS = os.path.join(HERE, "logs")
OUT_DIR = os.path.join(HERE, "runlogs", "batch")

YELLOW, RED = 0x40000, 0x80000          # rcssserver player-state flags
RESULT = re.compile(r"result\s*:\s*(\S+) (\d+)-(\d+) (\S+)\s+\[(.*)\]")
PLANNING = re.compile(r"planning\s*:\s*(\S+)\s+(\d+)% of \d+ms[^\n]*?(?:(\d+) cut short)?$", re.M)
PLAYMODE = re.compile(r"^\(playmode \d+ (\w+)\)")
TEAMS = re.compile(r"^\(team \d+ (\S+) (\S+) ")
PLAYER = re.compile(r"\(\(([lr]) (\d+)\) \d+ (0x[0-9a-f]+)")
FOUL_MODES = ("foul_charge", "free_kick_fault", "back_pass", "offside")


def parse_rcg(path):
    """-> {side: {'name', 'yellow', 'red', <playmode>: count}}"""
    sides = {"l": {}, "r": {}}
    last_show = None
    with open(path, errors="replace") as fh:
        for line in fh:
            if line.startswith("(show"):
                last_show = line
            elif line.startswith("(playmode"):
                m = PLAYMODE.match(line)
                if not m:
                    continue
                mode = m.group(1)
                for key in FOUL_MODES:
                    # e.g. foul_charge_l = a foul BY left, so left is penalised
                    if mode.startswith(key) and mode[-2:] in ("_l", "_r"):
                        side = mode[-1]
                        sides[side][key] = sides[side].get(key, 0) + 1
            elif line.startswith("(team") and "name" not in sides["l"]:
                m = TEAMS.match(line)
                if m:
                    sides["l"]["name"], sides["r"]["name"] = m.group(1), m.group(2)
    if last_show:
        for side, _unum, flags in PLAYER.findall(last_show):
            f = int(flags, 16)
            sides[side]["yellow"] = sides[side].get("yellow", 0) + bool(f & YELLOW)
            sides[side]["red"] = sides[side].get("red", 0) + bool(f & RED)
    return sides


def run_one(i, a):
    # each match uses port..port+2 and its proxies a debug port at port+32,
    # so space matches well apart (and never reuse a port within a batch)
    port = a.base_port + 50 * i
    stamp = f"{a.tag}_{int(time.time())}_{i}"
    cmd = [sys.executable, "a3.py", "match", "US", "THEM",
           "--left", a.left, "--right", a.right,
           "-p", str(port), "--stamp", stamp,
           # every server's text log is logs/incomplete.rcl until renamed,
           # so parallel matches clobber each other's: we only need the rcg
           "-o", "server::text_logging=false"]
    for ov in a.override:
        cmd += ["-o", ov]
    if not a.trace:
        cmd.append("--no-trace")
    proc = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True)
    # a3.py's cleanup occasionally leaves one proxy behind; reap it
    # ([s] keeps the pattern from matching a shell that contains it)
    subprocess.run(["pkill", "-f", f"[s]ample_player .* -p {port} "])
    out = proc.stdout + proc.stderr
    row = {"i": i, "stamp": stamp, "valid": False}
    m = RESULT.search(out)
    if not m:
        row["error"] = out.strip().splitlines()[-1] if out.strip() else "no output"
        return row
    score = {m.group(1): int(m.group(2)), m.group(4): int(m.group(3))}
    row.update(gf=score.get("US", 0), ga=score.get("THEM", 0),
               valid=m.group(5).strip() == "valid")
    if not row["valid"]:
        row["error"] = m.group(5).strip()          # e.g. INVALID: EXCEPTION[US]
    for team, pct, cuts in PLANNING.findall(out):
        key = "us" if team == "US" else "them"
        row[f"cpu_{key}"] = int(pct)
        row[f"cuts_{key}"] = int(cuts or 0)
    row["forfeit"] = out.count("FORFEIT")
    rcg = os.path.join(LOGS, stamp + ".rcg")
    if os.path.exists(rcg):
        for side, st in parse_rcg(rcg).items():
            key = "us" if st.get("name") == "US" else "them"
            for k in ("yellow", "red") + FOUL_MODES:
                row[f"{k}_{key}"] = st.get(k, 0)
    return row


def summarise(rows):
    ok = [r for r in rows if "gf" in r and r["valid"]]
    w = sum(r["gf"] > r["ga"] for r in ok)
    d = sum(r["gf"] == r["ga"] for r in ok)
    tot = lambda k: sum(r.get(k, 0) for r in ok)
    print(f"\n{len(ok)}/{len(rows)} matches  W-D-L {w}-{d}-{len(ok) - w - d}  "
          f"GF {tot('gf')} GA {tot('ga')}  GD {tot('gf') - tot('ga'):+d}")
    print(f"  ours : yellow {tot('yellow_us')} red {tot('red_us')} "
          f"fouls {tot('foul_charge_us')} offside {tot('offside_us')} "
          f"backpass {tot('back_pass_us')}  cuts {tot('cuts_us')} "
          f"forfeits {tot('forfeit')}  max cpu {max((r.get('cpu_us', 0) for r in ok), default=0)}%")
    for r in rows:
        if "gf" not in r or not r["valid"]:
            print(f"  ! match {r['i']}: {r.get('error', 'INVALID')}  ({r['stamp']})")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--left", default=":Agent1", help="a3.py team spec for us")
    ap.add_argument("--right", default="full", help="a3.py team spec for them")
    ap.add_argument("-n", type=int, default=4, help="number of matches")
    ap.add_argument("-j", "--jobs", type=int, default=3,
                    help="parallel matches (more than 3 at once stall before "
                         "kick-off on a 12-core machine)")
    ap.add_argument("--tag", default=None)
    ap.add_argument("--base-port", type=int, default=6100)
    ap.add_argument("--trace", action="store_true")
    ap.add_argument("-o", "--override", action="append", default=[],
                    help="passed to a3.py, e.g. a3::budget_match_s=25")
    a = ap.parse_args()
    a.tag = a.tag or re.sub(r"\W+", "", f"{a.left}_vs_{a.right}")

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=a.jobs) as ex:
        rows = list(ex.map(lambda i: run_one(i, a), range(a.n)))

    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, a.tag + ".csv")
    new = not os.path.exists(path)
    if new:
        keys = sorted({k for r in rows for k in r})
    else:
        with open(path, newline="") as fh:
            keys = next(csv.reader(fh))      # keep the existing column order
    with open(path, "a", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=keys, extrasaction="ignore")
        if new:
            wr.writeheader()
        wr.writerows(rows)
    summarise(rows)
    print(f"  {time.time() - t0:.0f}s, appended to {os.path.relpath(path, HERE)}")


if __name__ == "__main__":
    main()
