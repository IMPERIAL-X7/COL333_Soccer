"""
Batch-evaluate Agent1 with some parameters overridden, without editing agent.py.

    python3 tools/tune.py M0=1.5
    python3 tools/tune.py GOAL=3.5 GAMMA=0.97 -n 9
    python3 tools/tune.py --report

Model parameters (weights, M0, S, GOAL, HORIZON) and Agent1 parameters (GAMMA,
HOLD_PENALTY, DEPTH2_K, ...) are told apart by which class defines them. Each
config writes runlogs/tune/<name>.py (a subclass) and runs tools/batch.py on it.
"""
import argparse
import csv
import glob
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TUNE = os.path.join(HERE, "runlogs", "tune")
BATCH = os.path.join(HERE, "runlogs", "batch")
sys.path.insert(0, HERE)


def owner(name):
    """'model' or 'agent' - which class a parameter belongs to."""
    from src.student import agent
    if hasattr(agent.Model, name):
        return "model"
    if hasattr(agent.Agent1, name):
        return "agent"
    sys.exit(f"unknown parameter {name!r}")


def write_variant(name, params):
    m = {k: v for k, v in params.items() if owner(k) == "model"}
    a = {k: v for k, v in params.items() if k not in m}
    lines = ["from src.student.agent import Agent1, Model", "",
             "class TunedModel(Model):"]
    lines += [f"    {k} = {v}" for k, v in m.items()] or ["    pass"]
    lines += ["", "class Tuned(Agent1):", "    MODEL = TunedModel"]
    lines += [f"    {k} = {v}" for k, v in a.items()]
    os.makedirs(TUNE, exist_ok=True)
    path = os.path.join(TUNE, name + ".py")
    with open(path, "w") as fh:
        fh.write("\n".join(lines) + "\n")
    return path


def report():
    rows = []
    for path in sorted(glob.glob(os.path.join(BATCH, "*.csv"))):
        data = [r for r in csv.DictReader(open(path)) if r.get("valid") == "True"]
        if not data:
            continue
        n = len(data)
        gf = sum(int(r["gf"]) for r in data)
        ga = sum(int(r["ga"]) for r in data)
        w = sum(int(r["gf"]) > int(r["ga"]) for r in data)
        d = sum(int(r["gf"]) == int(r["ga"]) for r in data)
        fouls = sum(int(r.get("foul_charge_us") or 0) for r in data)
        rows.append((os.path.basename(path)[:-4], n, w, d, gf, ga, (gf - ga) / n, fouls / n))
    print(f"{'tag':28s} {'n':>3s}  W-D-L    GF  GA  GD/match  fouls/match")
    for tag, n, w, d, gf, ga, gd, f in sorted(rows, key=lambda r: -r[6]):
        print(f"{tag:28s} {n:3d}  {w}-{d}-{n - w - d:<3d} {gf:3d} {ga:3d}  {gd:+7.2f}  {f:8.2f}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("params", nargs="*", help="NAME=value overrides")
    ap.add_argument("-n", type=int, default=9)
    ap.add_argument("--right", default="full")
    ap.add_argument("--base-port", type=int, default=7000)
    ap.add_argument("--report", action="store_true")
    a = ap.parse_args()
    if a.report:
        return report()
    params = dict(p.split("=", 1) for p in a.params)
    name = "tune_" + ("_".join(f"{k}{v}" for k, v in params.items()) or "base")
    name = name.replace(".", "p").replace("-", "m")
    vs = "" if a.right == "full" else "_vs" + a.right.replace(":", "")
    path = write_variant(name, params)
    subprocess.run([sys.executable, os.path.join(HERE, "tools", "batch.py"),
                    "--left", f"{os.path.relpath(path, HERE)}:Tuned",
                    "--right", a.right, "-n", str(a.n), "-j", "3",
                    "--tag", name + vs, "--base-port", str(a.base_port)], cwd=HERE)


if __name__ == "__main__":
    main()
