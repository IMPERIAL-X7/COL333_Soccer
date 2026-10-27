"""
Football analysis of traced matches: what our on-ball choices led to, how we
lose the ball, and how engaged our players are off it, with the opponent's
numbers alongside as a benchmark.

    python3 tools/analyze.py <batch tag> [<batch tag> ...]

Needs replays (logs/<stamp>.rcg) and, for the per-action breakdown, traces
(runlogs/trace/<stamp>/US, i.e. batches run with --trace).
"""
import collections
import csv
import glob
import json
import math
import os
import re
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KICK, TACKLE = 0x2, 0x1000
KICKABLE = 1.085
SHOW = re.compile(r"^\(show (\d+) \(\(b\) ([-\d.]+) ([-\d.]+) ([-\d.]+) ([-\d.]+)\)")
PLAYER = re.compile(r"\(\(([lr]) (\d+)\) \d+ (0x[0-9a-f]+) ([-\d.]+) ([-\d.]+) ([-\d.]+) ([-\d.]+) ([-\d.]+)")
MODE = re.compile(r"^\(playmode (\d+) (\w+)\)")


def load_rcg(path, us):
    """-> our side, frames [(cycle, ball(x,y), {(side, unum): (x, y, flags)})],
    playmode changes [(cycle, mode)]. One frame per cycle (the first show)."""
    side, frames, modes, seen = None, [], [], set()
    for line in open(path, errors="replace"):
        if line.startswith("(team ") and side is None:
            side = "l" if line.split()[2] == us else "r"
        elif line.startswith("(playmode"):
            m = MODE.match(line)
            modes.append((int(m.group(1)), m.group(2)))
        elif line.startswith("(show"):
            m = SHOW.match(line)
            c = int(m.group(1))
            if c in seen:
                continue
            seen.add(c)
            ps = {(s, int(u)): (float(x), float(y), int(f, 16))
                  for s, u, f, x, y, _vx, _vy, _b in PLAYER.findall(line)}
            frames.append((c, (float(m.group(2)), float(m.group(3))), ps))
    return side, frames, modes


def load_notes(stamp):
    """(unum) -> sorted [(cycle, note dict)] of on-ball decisions."""
    out = collections.defaultdict(list)
    for f in glob.glob(os.path.join(HERE, "runlogs", "trace", stamp, "US", "*.jsonl")):
        for line in open(f):
            d = json.loads(line)
            if d.get("kickable"):
                for n in d.get("notes", []):
                    out[d["unum"]].append((d["c"], n))
    for v in out.values():
        v.sort(key=lambda t: t[0])
    return out


def note_at(notes, unum, cycle):
    """The on-ball decision note behind a touch at `cycle` (within 4 cycles)."""
    best = None
    for c, n in notes.get(unum, []):
        if c > cycle:
            break
        best = (c, n)
    return best[1] if best and cycle - best[0] <= 4 else {}


def decision_at(notes, unum, cycle):
    return note_at(notes, unum, cycle).get("note", "?")


def analyse(stamp, us, stats):
    rcg = os.path.join(HERE, "logs", stamp + ".rcg")
    if not os.path.exists(rcg):
        return
    side, frames, modes = load_rcg(rcg, us)
    them = "r" if side == "l" else "l"
    sign = 1.0 if side == "l" else -1.0          # our attacking direction is +x
    notes = load_notes(stamp)
    stoppages = sorted(c for c, m in modes if m != "play_on")

    # touches: (cycle, side, unum, x, y)
    touches = []
    tackling = set()            # the tackle flag stays up for several cycles
    for c, ball, ps in frames:
        for (s, u), (x, y, f) in ps.items():
            new_tackle = bool(f & TACKLE) and (s, u) not in tackling
            if f & TACKLE:
                tackling.add((s, u))
            else:
                tackling.discard((s, u))
            if f & KICK or new_tackle:
                touches.append((c, s, u, x * sign, y * sign, new_tackle and not f & KICK))

    # group consecutive touches by one player into actions
    actions = []
    for t in touches:
        if actions and actions[-1][-1][1:3] == t[1:3] and t[0] - actions[-1][-1][0] <= 4:
            actions[-1].append(t)
        else:
            actions.append([t])

    for i, act in enumerate(actions):
        first, last = act[0], act[-1]
        if first[1] != side:
            continue
        kind = decision_at(notes, first[2], first[0]) if not first[5] else "tackle"
        nxt = actions[i + 1][0] if i + 1 < len(actions) else None
        stop = next((c for c in stoppages if c > last[0]), None)
        if stop is not None and (nxt is None or stop < nxt[0]):
            outcome = "stoppage"
        elif nxt is None:
            outcome = "end"
        elif nxt[1] == side:
            outcome = "teammate"
        else:
            outcome = "opponent"
        stats["kick"][kind][outcome] += 1
        p = note_at(notes, first[2], first[0]).get("p") if not first[5] else None
        if p is not None and kind.startswith("shot"):
            scored = any(m == f"goal_{side}" and last[0] < c <= last[0] + 30 for c, m in modes)
            stats["calib"][kind].append((p, scored))          # a shot succeeds if it scores
        elif p is not None and outcome in ("teammate", "opponent", "stoppage"):
            stats["calib"][kind].append((p, outcome == "teammate"))
        if outcome == "opponent":
            stats["lost_where"][kind].append(nxt[3])
        if kind in ("pass", "long") and nxt is not None:
            stats["pass_len"][kind][outcome].append(math.hypot(nxt[3] - last[3], nxt[4] - last[4]))

    # dispossessions: we had it at our feet, an opponent touched it before we kicked
    by_cycle = {c: (ball, ps) for c, ball, ps in frames}
    holder, since = None, None
    last_touch = {}
    for c, ball, ps in frames:
        mine = [(u, (x, y)) for (s, u), (x, y, f) in ps.items()
                if s == side and math.hypot(x - ball[0], y - ball[1]) < KICKABLE]
        their_touch = any(s == them and f & (KICK | TACKLE) for (s, u), (x, y, f) in ps.items())
        my_touch = any(s == side and f & (KICK | TACKLE) for (s, u), (x, y, f) in ps.items())
        if their_touch and holder is not None and not my_touch:
            kind = decision_at(notes, holder, c - 1)
            stats["dispossessed"][kind] += 1
            stats["held_for"].append(c - since)
            holder = None
        if mine:
            u = mine[0][0]
            if holder != u:
                holder, since = u, c
        elif my_touch or their_touch:
            holder = None

    # goals against: our last action before each one
    for c, m in modes:
        if m.startswith("goal_") and m[5:6] == them:
            ours = [a for a in actions if a[0][1] == side and a[-1][0] < c]
            if ours:
                a = ours[-1]
                kind = decision_at(notes, a[0][2], a[0][0]) if not a[0][5] else "tackle"
                stats["goal_against"][(kind, "our third" if a[-1][3] < -17.5 else
                                       "middle" if a[-1][3] < 17.5 else "their third")] += 1
            else:
                stats["goal_against"][("no touch", "-")] += 1

    # attack depth: possessions reaching their third, and shots
    poss_side, deepest = None, -99.0
    for c, ball, ps in frames:
        toucher = next((s for (s, u), (x, y, f) in ps.items() if f & (KICK | TACKLE)), None)
        if toucher and toucher != poss_side:
            if poss_side == side:
                stats["possessions"] += 1
                stats["final_third"] += deepest > 17.5
            poss_side, deepest = toucher, -99.0
        if poss_side == side:
            deepest = max(deepest, ball[0] * sign)

    # idle: a field player barely moving while 20 m+ from the ball
    prev = {}
    for c, ball, ps in frames:
        for (s, u), (x, y, f) in ps.items():
            if u == 1:
                continue
            label = "us" if s == side else "them"
            if (s, u) in prev:
                moved = math.hypot(x - prev[(s, u)][0], y - prev[(s, u)][1])
                far = math.hypot(x - ball[0], y - ball[1]) > 20.0
                stats["idle_n"][(label, u)] += 1
                stats["idle"][(label, u)] += (moved < 0.1 and far)
            prev[(s, u)] = (x, y)

    # engagement, measured on both teams
    poss = None
    for c, ball, ps in frames:
        for (s, u), (x, y, f) in ps.items():
            if f & (KICK | TACKLE):
                poss = s
        if poss is None:
            continue
        for team, label in ((side, "us"), (them, "them")):
            field = [(x, y) for (s, u), (x, y, f) in ps.items() if s == team and u != 1]
            d = sorted(math.hypot(x - ball[0], y - ball[1]) for x, y in field)
            if not d:
                continue
            phase = "attack" if poss == team else "defend"
            key = (label, phase)
            stats["eng_n"][key] += 1
            stats["eng_near"][key] += sum(v < 10.0 for v in d)
            stats["eng_first"][key] += d[0]
            stats["eng_second"][key] += d[1] if len(d) > 1 else d[0]


def main():
    rows = []
    for tag in sys.argv[1:]:
        rows += [r for r in csv.DictReader(open(os.path.join(HERE, "runlogs", "batch", tag + ".csv")))
                 if r.get("valid") == "True"]
    stats = {"kick": collections.defaultdict(collections.Counter),
             "lost_where": collections.defaultdict(list),
             "pass_len": collections.defaultdict(lambda: collections.defaultdict(list)),
             "dispossessed": collections.Counter(), "held_for": [],
             "eng_n": collections.Counter(), "eng_near": collections.Counter(),
             "eng_first": collections.Counter(), "eng_second": collections.Counter(),
             "goal_against": collections.Counter(), "possessions": 0, "final_third": 0,
             "idle": collections.Counter(), "idle_n": collections.Counter(),
             "calib": collections.defaultdict(list)}
    for r in rows:
        analyse(r["stamp"], "US", stats)
    n = max(len(rows), 1)
    print(f"{len(rows)} matches\n")
    print("ON-BALL ACTIONS: what happened next (per match)")
    print(f"  {'action':8s} {'count':>6s} {'to mate':>8s} {'to opp':>7s} {'stoppage':>9s}  lost at median x (our frame)")
    for kind, c in sorted(stats["kick"].items(), key=lambda kv: -sum(kv[1].values())):
        tot = sum(c.values())
        lost = sorted(stats["lost_where"][kind])
        med = f"{lost[len(lost) // 2]:6.1f}" if lost else "   -  "
        print(f"  {kind:8s} {tot / n:6.1f} {100 * c['teammate'] / tot:7.0f}% {100 * c['opponent'] / tot:6.0f}% "
              f"{100 * c['stoppage'] / tot:8.0f}%  {med}")
    for kind in ("pass", "long"):
        for oc in ("teammate", "opponent"):
            v = sorted(stats["pass_len"][kind][oc])
            if v:
                print(f"  {kind} -> {oc}: median distance {v[len(v) // 2]:.1f} m")
    if stats["calib"]:
        print("\nCALIBRATION: predicted success p vs actual (next touch by a teammate)")
        for kind, v in sorted(stats["calib"].items()):
            line = []
            for lo, hi in ((0.0, 0.5), (0.5, 0.8), (0.8, 0.95), (0.95, 1.01)):
                b = [ok for p, ok in v if lo <= p < hi]
                if b:
                    line.append(f"p {lo:.2f}-{min(hi, 1):.2f}: {100 * sum(b) / len(b):3.0f}% of {len(b)}")
            print(f"  {kind:8s} " + " | ".join(line))
    print("\nDISPOSSESSED (opponent took it off our feet), per match, by what we were doing")
    for kind, c in stats["dispossessed"].most_common():
        print(f"  {kind:8s} {c / n:5.1f}")
    if stats["held_for"]:
        h = sorted(stats["held_for"])
        print(f"  cycles on the ball before losing it: median {h[len(h) // 2]}")
    print("\nGOALS AGAINST: our last action before the goal (where it ended)")
    for (kind, zone), c in stats["goal_against"].most_common():
        print(f"  {kind:8s} {zone:12s} {c}")
    print(f"\nATTACK: {stats['possessions'] / n:.1f} possessions per match, "
          f"{100 * stats['final_third'] / max(stats['possessions'], 1):.0f}% reach their final third")
    print("\nIDLE (standing still 20 m+ from the ball), % of cycles per player")
    for label in ("us", "them"):
        row = "  ".join(f"#{u}: {100 * stats['idle'][(label, u)] / max(stats['idle_n'][(label, u)], 1):4.1f}%"
                        for u in range(2, 6))
        print(f"  {label:5s} {row}")
    print("\nENGAGEMENT (field players; distance to the ball)")
    print(f"  {'team':5s} {'phase':7s} {'players <10m':>13s} {'nearest':>8s} {'2nd nearest':>12s}")
    for key in sorted(stats["eng_n"]):
        k = stats["eng_n"][key]
        print(f"  {key[0]:5s} {key[1]:7s} {stats['eng_near'][key] / k:13.2f} "
              f"{stats['eng_first'][key] / k:7.1f}m {stats['eng_second'][key] / k:11.1f}m")


if __name__ == "__main__":
    main()
