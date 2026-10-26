"""
Where do goals come from? For each goal in a batch's replays: who touched
the ball last before it (and where), the restart that started the move, and
how long the move took.

    python3 tools/goals.py ab9_depth2 ab9_depth2hold
"""
import collections
import csv
import os
import re
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KICK, TACKLE = 0x2, 0x1000
PLAYER = re.compile(r"\(\(([lr]) (\d+)\) \d+ (0x[0-9a-f]+) ([-\d.]+) ([-\d.]+)")
BALL = re.compile(r"\(\(b\) ([-\d.]+) ([-\d.]+)")
MODE = re.compile(r"^\(playmode (\d+) (\w+)\)")


def goals_in(rcg, us):
    side, mode, restart = None, "before_kick_off", ("kick_off", 0)
    touches = []                      # (cycle, side, unum, x, y)
    out = []
    for line in open(rcg, errors="replace"):
        if line.startswith("(team ") and side is None:
            a = line.split()
            side = "l" if a[2] == us else "r"
        elif line.startswith("(playmode"):
            m = MODE.match(line)
            c, mode = int(m.group(1)), m.group(2)
            if mode.startswith("goal_") and mode[5] in "lr":
                scorer = "us" if mode[5] == side else "them"
                ours = [t for t in touches if t[1] == side]
                theirs = [t for t in touches if t[1] != side]
                out.append({
                    "by": scorer, "cycle": c,
                    "restart": restart[0], "move": c - restart[1],
                    "our_last": ours[-1] if ours else None,
                    "their_first_after": next((t for t in theirs if ours and t[0] > ours[-1][0]), None),
                })
                touches = []
            elif mode != "play_on":
                restart = (re.sub(r"_[lr]$", "", mode) + ("(ours)" if mode.endswith("_" + str(side)) else "(theirs)"), c)
        elif line.startswith("(show"):
            c = int(line.split()[1])
            for s, unum, flags, x, y in PLAYER.findall(line):
                if int(flags, 16) & (KICK | TACKLE):
                    touches.append((c, s, int(unum), float(x), float(y)))
    return out, side


def main():
    rows = []
    for tag in sys.argv[1:]:
        rows += list(csv.DictReader(open(os.path.join(HERE, "runlogs", "batch", tag + ".csv"))))
    against = collections.Counter()
    zone = collections.Counter()
    moves = []
    for r in rows:
        rcg = os.path.join(HERE, "logs", r["stamp"] + ".rcg")
        if not os.path.exists(rcg) or r.get("valid") != "True":
            continue
        goals, side = goals_in(rcg, "US")
        for g in goals:
            if g["by"] != "them":
                continue
            against[g["restart"]] += 1
            moves.append(g["move"])
            last = g["our_last"]
            if last is None:
                zone["no touch of ours"] += 1
            else:
                x = last[3] if side == "l" else -last[3]      # our frame
                zone["our third" if x < -17.5 else "middle third" if x < 17.5 else "their third"] += 1
    n = sum(against.values())
    print(f"{n} goals conceded in {len(rows)} matches")
    print(" started from:", dict(against.most_common()))
    print(" our last touch was in:", dict(zone.most_common()))
    if moves:
        moves.sort()
        print(f" cycles from restart to goal: median {moves[len(moves) // 2]}, "
              f"under 100: {sum(m < 100 for m in moves)}")


if __name__ == "__main__":
    main()
