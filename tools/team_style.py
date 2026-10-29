"""
Profile each team's playing style from league replays (team names come from
the site's "Teams: T001 (...) | T002 (...)" message in each .rcg).

    python3 tools/team_style.py rcg_files/*.rcg

Per team, over all its matches: results, possession and territory, passes
and dribbles, shots (count, distance), how its goals are built, its box
defence when the opponent shoots, and its average shape in and out of
possession.
"""
import collections
import math
import re
import sys

KICK, TACKLE = 0x2, 0x1000
SHOW = re.compile(r"^\(show (\d+) \(\(b\) ([-\d.]+) ([-\d.]+)")
PLAYER = re.compile(r"\(\(([lr]) (\d+)\) \d+ (0x[0-9a-f]+) ([-\d.]+) ([-\d.]+)")
MODE = re.compile(r"^\(playmode (\d+) (\w+)\)")
TEAMS = re.compile(r"Teams: T001 \((.*?)\) \| T002 \((.*?)\)\"")


def short(name):
    return re.sub(r"\s*\(.*$", "", name)


def load(path):
    txt = open(path, errors="replace").read()
    m = TEAMS.search(txt)
    # local a3.py matches have no "Teams:" message: their (team ...) names are used as they are
    names = {"T001": short(m.group(1)), "T002": short(m.group(2))} if m else {}
    side_of, frames, modes, seen = {}, [], [], set()
    for line in txt.splitlines():
        if line.startswith("(team ") and not side_of:
            a = line.split()
            side_of = {"l": names.get(a[2], a[2]), "r": names.get(a[3], a[3])}
        elif line.startswith("(playmode"):
            mm = MODE.match(line)
            modes.append((int(mm.group(1)), mm.group(2)))
        elif line.startswith("(show"):
            mm = SHOW.match(line)
            c = int(mm.group(1))
            if c in seen:
                continue
            seen.add(c)
            ps = {(s, int(u)): (float(x), float(y), int(f, 16)) for s, u, f, x, y in PLAYER.findall(line)}
            frames.append((c, (float(mm.group(2)), float(mm.group(3))), ps))
    return side_of, frames, modes


def main(paths):
    S = collections.defaultdict(lambda: collections.defaultdict(float))
    L = collections.defaultdict(lambda: collections.defaultdict(list))
    for path in paths:
        side_of, frames, modes = load(path)
        goals = {"l": sum(m == "goal_l" for _, m in modes), "r": sum(m == "goal_r" for _, m in modes)}
        for s, o in (("l", "r"), ("r", "l")):
            t = side_of[s]
            S[t]["matches"] += 1
            S[t]["gf"] += goals[s]
            S[t]["ga"] += goals[o]
            S[t]["w"] += goals[s] > goals[o]
            S[t]["d"] += goals[s] == goals[o]
        idx = {c: i for i, (c, b, p) in enumerate(frames)}
        touches = []
        for c, ball, ps in frames:
            for (s, u), (x, y, f) in ps.items():
                if f & (KICK | TACKLE):
                    touches.append((c, s, u, ball))
        # possession, territory and shape
        poss = None
        for c, ball, ps in frames:
            t = next(((s, u) for (s, u), (x, y, f) in ps.items() if f & (KICK | TACKLE)), None)
            if t:
                poss = t[0]
            if poss is None:
                continue
            for s in ("l", "r"):
                team = side_of[s]
                sign = 1.0 if s == "l" else -1.0
                phase = "att" if poss == s else "def"
                S[team]["cyc_" + phase] += 1
                if poss == s and ball[0] * sign > 17.5:
                    S[team]["their_third"] += 1
                field = [(x * sign, y) for (ss, u), (x, y, f) in ps.items() if ss == s and u != 1]
                if field:
                    S[team][f"x_{phase}"] += sum(x for x, _ in field) / len(field)
                    S[team][f"deepest_{phase}"] += min(x for x, _ in field)
                    S[team][f"width_{phase}"] += max(y for _, y in field) - min(y for _, y in field)
        # actions: chains of touches by one player = a dribble/carry; a change of player = a pass
        prev = None
        for t in touches:
            c, s, u, ball = t
            team = side_of[s]
            if prev and prev[1] == s and prev[2] == u and c - prev[0] <= 4:
                S[team]["carry_touches"] += 1
            elif prev and prev[1] == s and prev[2] != u:
                S[team]["passes"] += 1
                L[team]["pass_len"].append(math.hypot(ball[0] - prev[3][0], ball[1] - prev[3][1]))
            elif prev and prev[1] != s:
                S[side_of[prev[1]]]["turnovers"] += 1
            prev = t
        # shots: fast kicks crossing the goal mouth within 35 m
        for c, s, u, ball in touches:
            i = idx[c]
            if i + 1 >= len(frames):
                continue
            b1 = frames[i + 1][1]
            vx, vy = b1[0] - ball[0], b1[1] - ball[1]
            tx = 52.5 if s == "l" else -52.5
            if math.hypot(vx, vy) < 1.5 or (tx - ball[0]) * vx <= 0:
                continue
            yc = ball[1] + vy * (tx - ball[0]) / vx
            d = math.hypot(tx - ball[0], ball[1])
            if abs(yc) < 7.5 and d < 35:
                team = side_of[s]
                S[team]["shots"] += 1
                L[team]["shot_d"].append(d)
                o = "r" if s == "l" else "l"
                inbox = sum(1 for (ss, uu), (x, y, f) in frames[i][2].items()
                            if ss == o and uu != 1 and math.hypot(x - tx, y) < 18)
                L[side_of[o]]["box_defenders_vs_shot"].append(inbox)
        # how goals are built
        for gc, m in modes:
            if m not in ("goal_l", "goal_r"):
                continue
            s = m[-1]
            team = side_of[s]
            prior = [t for t in touches if t[0] < gc]
            if not prior or prior[-1][1] != s:
                continue
            shot = prior[-1]
            j = len(prior) - 1
            while j > 0 and prior[j - 1][1] == s and prior[j - 1][2] == shot[2]:
                j -= 1
            carry = shot[0] - prior[j][0]
            if j > 0 and prior[j - 1][1] == s:
                L[team]["goal_type"].append("pass")
                L[team]["assist_len"].append(math.hypot(prior[j][3][0] - prior[j - 1][3][0],
                                                        prior[j][3][1] - prior[j - 1][3][1]))
            else:
                L[team]["goal_type"].append("solo")
            L[team]["scorer_carry"].append(carry)
            tx = 52.5 if s == "l" else -52.5
            L[team]["goal_shot_d"].append(math.hypot(tx - shot[3][0], shot[3][1]))

    def med(v):
        v = sorted(v)
        return v[len(v) // 2] if v else float("nan")

    teams = sorted(S, key=lambda t: -(3 * S[t]["w"] + S[t]["d"]) / S[t]["matches"])
    print(f"{'team':16s} {'n':>2s} {'W-D-L':7s} {'GF-GA':6s} {'poss':>5s} {'inTheir3':>8s} {'shots/m':>7s} {'shot d':>6s} "
          f"{'passes/m':>8s} {'pass len':>8s} {'carry/m':>7s} {'turnov/m':>8s}")
    for t in teams:
        s = S[t]
        n = s["matches"]
        poss = s["cyc_att"] / max(1, s["cyc_att"] + s["cyc_def"])
        print(f"{t:16s} {int(n):2d} {int(s['w'])}-{int(s['d'])}-{int(n - s['w'] - s['d']):<3d} "
              f"{int(s['gf'])}-{int(s['ga']):<4d} {100 * poss:4.0f}% {100 * s['their_third'] / max(1, s['cyc_att']):7.0f}% "
              f"{s['shots'] / n:7.1f} {med(L[t]['shot_d']):6.1f} {s['passes'] / n:8.1f} {med(L[t]['pass_len']):8.1f} "
              f"{s['carry_touches'] / n:7.1f} {s['turnovers'] / n:8.1f}")
    print(f"\n{'team':16s} {'shape: avg x att/def':>21s} {'deepest att/def':>16s} {'width att/def':>14s} "
          f"{'box defenders vs shots':>23s}  goals: pass/solo, assist len, scorer carry, shot d")
    for t in teams:
        s = S[t]
        a, d = max(1, s["cyc_att"]), max(1, s["cyc_def"])
        gt = collections.Counter(L[t]["goal_type"])
        print(f"{t:16s} {s['x_att'] / a:9.1f} / {s['x_def'] / d:5.1f}   {s['deepest_att'] / a:6.1f} / {s['deepest_def'] / d:5.1f}"
              f"   {s['width_att'] / a:5.1f} / {s['width_def'] / d:4.1f}   median {med(L[t]['box_defenders_vs_shot']):3.0f} "
              f"(n={len(L[t]['box_defenders_vs_shot'])})      {gt['pass']}/{gt['solo']}, {med(L[t]['assist_len']):4.1f} m, "
              f"{med(L[t]['scorer_carry']):3.0f} cyc, {med(L[t]['goal_shot_d']):4.1f} m")


if __name__ == "__main__":
    main(sys.argv[1:])
