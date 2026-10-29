"""
How teams defend and attack, from league replays: where they win the ball
back, how hard they press, how they build to a shot, and how their goals
start.

    python3 tools/phases.py rcg_files/*.rcg
    python3 tools/phases.py --goals rcg_files/*.rcg     # also narrate each goal

Coordinates are per team, attacking +x. A spell is the run of touches by one
team between touches by the other (or a dead ball).
"""
import bisect
import collections
import math
import sys

sys.path.insert(0, __file__.rsplit("/", 1)[0])
from team_style import KICK, TACKLE, load  # noqa: E402

HALF = 52.5


def med(v):
    v = sorted(v)
    return v[len(v) // 2] if v else float("nan")


def analyse(path, S, L, narrate):
    side_of, frames, modes = load(path)
    if not side_of or len(frames) < 100:     # a match still being played
        return
    mcyc = [c for c, _ in modes]

    def mode_at(c):
        i = bisect.bisect_right(mcyc, c) - 1
        return modes[i][1] if i >= 0 else "before_kick_off"

    sign = {"l": 1.0, "r": -1.0}
    other = {"l": "r", "r": "l"}
    goals = {s: sum(m == f"goal_{s}" for _, m in modes) for s in "lr"}
    for s in "lr":
        S[side_of[s]]["matches"] += 1
        S[side_of[s]]["gf"] += goals[s]
        S[side_of[s]]["ga"] += goals[other[s]]

    # touches and spells
    touches = []
    for c, ball, ps in frames:
        for (s, u), (x, y, f) in ps.items():
            if f & (KICK | TACKLE):
                touches.append((c, s, u, ball, bool(f & TACKLE)))
    spells, cur = [], None
    for t in touches:
        c, s = t[0], t[1]
        if cur and cur["side"] == s and c - cur["last"] < 60:
            cur["touches"].append(t)
            cur["last"] = c
        else:
            cur = {"side": s, "start": c, "last": c, "touches": [t],
                   "regain": bool(cur) and cur["side"] != s and c - cur["last"] < 60}
            spells.append(cur)

    # shots (as in team_style) by cycle
    shots = {}
    fidx = {c: i for i, (c, b, p) in enumerate(frames)}
    for c, s, u, ball, tk in touches:
        i = fidx[c]
        if i + 1 >= len(frames):
            continue
        b1 = frames[i + 1][1]
        vx, vy = b1[0] - ball[0], b1[1] - ball[1]
        tx = HALF * sign[s]
        if math.hypot(vx, vy) < 1.5 or (tx - ball[0]) * vx <= 0:
            continue
        yc = ball[1] + vy * (tx - ball[0]) / vx
        d = math.hypot(tx - ball[0], ball[1])
        if abs(yc) < 7.5 and d < 35:
            shots[c] = (s, d)
    goal_cycles = [(c, m[-1]) for c, m in modes if m in ("goal_l", "goal_r")]

    for sp in spells:
        team = side_of[sp["side"]]
        sg = sign[sp["side"]]
        x0 = sp["touches"][0][3][0] * sg
        xs = [t[3][0] * sg for t in sp["touches"]]
        players = [t[2] for t in sp["touches"]]
        passes = sum(1 for a, b in zip(players, players[1:]) if a != b)
        dur = sp["last"] - sp["start"]
        S[team]["spells"] += 1
        S[team]["spell_cyc"] += dur
        shot = any(sp["start"] <= c <= sp["last"] + 5 and s == sp["side"] for c, (s, d) in shots.items())
        S[team]["spell_shot"] += shot
        S[team]["reach_box"] += max(xs) > HALF - 16.5
        if sp["regain"]:
            prev = spells[spells.index(sp) - 1]
            lt = side_of[prev["side"]]
            lx = prev["touches"][-1][3][0] * sign[prev["side"]]
            L[lt]["lost_x"].append(lx)
            S[lt]["lost_own3"] += lx < -17.5
            S[lt]["lost_box"] += lx < -HALF + 16.5
            S[lt]["lost_by_kick"] += sum(1 for t in prev["touches"] if t[2] == prev["touches"][-1][2]) <= 2
            zone = "own3" if x0 < -17.5 else ("mid3" if x0 < 17.5 else "their3")
            S[team]["regain_" + zone] += 1
            S[team]["regain_tackle"] += sp["touches"][0][4]
            L[team]["regain_x"].append(x0)
            if shot:
                L[team]["regain_x_shot"].append(x0)
                c_shot = min(c for c, (s, d) in shots.items() if sp["start"] <= c and s == sp["side"])
                L[team]["regain_to_shot"].append(c_shot - sp["start"])
        L[team]["spell_passes"].append(passes)

    # pressure and shape while the opponent has the ball in play
    poss = None
    ti = 0
    for c, ball, ps in frames:
        while ti < len(touches) and touches[ti][0] <= c:
            poss = touches[ti][1]
            ti += 1
        if poss is None or mode_at(c) != "play_on":
            continue
        d = other[poss]                 # defending side
        team = side_of[d]
        sg = sign[d]
        bx = ball[0] * sg
        field = [(x * sg, y) for (s, u), (x, y, f) in ps.items() if s == d and u != 1]
        if not field:
            continue
        near = sorted(math.hypot(x - bx, y - ball[1]) for x, y in field)
        zone = "own" if bx < -17.5 else ("mid" if bx < 17.5 else "high")
        S[team][f"def_cyc_{zone}"] += 1
        S[team][f"press1_{zone}"] += near[0]
        S[team][f"press2_{zone}"] += near[1] if len(near) > 1 else near[0]
        S[team][f"goalside_{zone}"] += sum(1 for x, y in field if x < bx)
        S[team][f"line_{zone}"] += min(x for x, y in field)
        # attackers committed when we have it
        a = poss
        ateam = side_of[a]
        asg = sign[a]
        abx = ball[0] * asg
        afield = [(x * asg, y) for (s, u), (x, y, f) in ps.items() if s == a and u != 1]
        S[ateam]["att_cyc"] += 1
        S[ateam]["ahead_of_ball"] += sum(1 for x, y in afield if x > abx + 2)
        if abx > 17.5:
            S[ateam]["att_cyc_high"] += 1
            S[ateam]["in_box_high"] += sum(1 for x, y in afield if x > HALF - 16.5 and abs(y) < 20)

    # goals: the spell that scored
    for gc, s in goal_cycles:
        team = side_of[s]
        sp = next((p for p in reversed(spells) if p["side"] == s and p["start"] <= gc), None)
        if sp is None:
            continue
        sg = sign[s]
        x0 = sp["touches"][0][3][0] * sg
        start_mode = mode_at(sp["start"])
        prev = mode_at(sp["start"] - 1)
        how = "regain" if sp["regain"] else ("restart:" + prev if prev != "play_on" else "loose")
        players = [t[2] for t in sp["touches"]]
        passes = sum(1 for a, b in zip(players, players[1:]) if a != b)
        L[team]["goal_start_x"].append(x0)
        L[team]["goal_cycles"].append(gc - sp["start"])
        L[team]["goal_passes"].append(passes)
        S[team]["goal_" + ("regain_high" if sp["regain"] and x0 > 0 else
                           "regain_low" if sp["regain"] else "other")] += 1
        if narrate:
            path_s = " -> ".join(f"#{t[2]}({t[3][0] * sg:+.0f},{t[3][1] * sg:+.0f}){'T' if t[4] else ''}"
                                 for i, t in enumerate(sp["touches"])
                                 if i == 0 or t[2] != sp["touches"][i - 1][2] or i == len(sp["touches"]) - 1)
            opp = side_of[other[s]]
            print(f"GOAL {team} vs {opp} @{gc}: {how} at x={x0:+.0f}, {gc - sp['start']} cyc, "
                  f"{passes} passes [{start_mode}]: {path_s}")


def main(argv):
    narrate = "--goals" in argv
    paths = [a for a in argv if not a.startswith("--")]
    S = collections.defaultdict(lambda: collections.defaultdict(float))
    L = collections.defaultdict(lambda: collections.defaultdict(list))
    for p in paths:
        analyse(p, S, L, narrate)
    teams = sorted(S, key=lambda t: -(S[t]["gf"] - S[t]["ga"]) / S[t]["matches"])

    print(f"\nDEFENCE (opponent has the ball): nearest / 2nd nearest defender to ball (m), players goal-side, "
          f"deepest field player x; by ball zone (their own third / middle / our attacking third)")
    print(f"{'team':16s} {'GD/m':>5s} | {'press own':>9s} {'press mid':>9s} {'press high':>10s} | "
          f"{'2nd own':>7s} {'2nd mid':>7s} | {'gside own':>9s} {'gside mid':>9s} | {'line mid':>8s} {'line high':>9s}")
    for t in teams:
        s = S[t]
        f = lambda k, z: s[f"{k}_{z}"] / max(1, s[f"def_cyc_{z}"])
        print(f"{t[:16]:16s} {(s['gf'] - s['ga']) / s['matches']:+5.1f} | {f('press1', 'own'):9.1f} "
              f"{f('press1', 'mid'):9.1f} {f('press1', 'high'):10.1f} | {f('press2', 'own'):7.1f} "
              f"{f('press2', 'mid'):7.1f} | {f('goalside', 'own'):9.1f} {f('goalside', 'mid'):9.1f} | "
              f"{f('line', 'mid'):8.1f} {f('line', 'high'):9.1f}")

    print(f"\nWINNING THE BALL BACK (per match) and turning it into shots")
    print(f"{'team':16s} {'regains':>7s} {'own3':>5s} {'mid3':>5s} {'thr3':>5s} {'tackle%':>7s} {'reg x':>6s} | "
          f"{'shot reg x':>10s} {'reg->shot cyc':>13s} | {'spell s':>7s} {'pass/sp':>7s} {'box%':>5s} {'shot%':>6s}")
    for t in teams:
        s = S[t]
        n = s["matches"]
        r = s["regain_own3"] + s["regain_mid3"] + s["regain_their3"]
        print(f"{t[:16]:16s} {r / n:7.1f} {s['regain_own3'] / n:5.1f} {s['regain_mid3'] / n:5.1f} "
              f"{s['regain_their3'] / n:5.1f} {100 * s['regain_tackle'] / max(1, r):6.0f}% {med(L[t]['regain_x']):+6.1f} | "
              f"{med(L[t]['regain_x_shot']):+10.1f} {med(L[t]['regain_to_shot']):13.0f} | "
              f"{s['spell_cyc'] / max(1, s['spells']) / 10:6.1f}s {sum(L[t]['spell_passes']) / max(1, s['spells']):7.2f} "
              f"{100 * s['reach_box'] / max(1, s['spells']):4.0f}% {100 * s['spell_shot'] / max(1, s['spells']):5.1f}%")

    print(f"\nLOSING THE BALL (per match): where our spell ended in an opponent regain")
    print(f"{'team':16s} {'losses':>6s} {'own3':>5s} {'own box':>7s} {'median x':>8s}")
    for t in teams:
        s = S[t]
        n = s["matches"]
        print(f"{t[:16]:16s} {len(L[t]['lost_x']) / n:6.1f} {s['lost_own3'] / n:5.1f} {s['lost_box'] / n:7.1f} "
              f"{med(L[t]['lost_x']):+8.1f}")

    print(f"\nATTACK SHAPE and GOALS")
    print(f"{'team':16s} {'ahead of ball':>13s} {'in box (ball in thr3)':>21s} | {'goals':>5s} {'from regain x>0':>15s} "
          f"{'regain x<0':>10s} {'other':>5s} | {'start x':>7s} {'cycles':>6s} {'passes':>6s}")
    for t in teams:
        s = S[t]
        print(f"{t[:16]:16s} {s['ahead_of_ball'] / max(1, s['att_cyc']):13.1f} "
              f"{s['in_box_high'] / max(1, s['att_cyc_high']):21.1f} | {int(s['gf']):5d} {int(s['goal_regain_high']):15d} "
              f"{int(s['goal_regain_low']):10d} {int(s['goal_other']):5d} | {med(L[t]['goal_start_x']):+7.1f} "
              f"{med(L[t]['goal_cycles']):6.0f} {med(L[t]['goal_passes']):6.0f}")


if __name__ == "__main__":
    main(sys.argv[1:])
