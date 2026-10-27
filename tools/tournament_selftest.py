"""
Self-test for the tournament endpoint (tournament/server.py) before going live.

    python3 tournament/server.py --agent submissions/balanced/agent.py --port 5055 --token T &
    python3 tools/tournament_selftest.py --url http://127.0.0.1:5055 --token T

Builds realistic world models (server params from one of our replays), then:
health -> check -> on_ball + off_ball for one player -> a burst of 4 players
deciding at once, as in a match, reporting wall times against the 1 s deadline.
"""
import argparse
import base64
import glob
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import service_pb2 as pb2  # noqa: E402

DERIVED = dict(pitch_half_length=52.5, pitch_half_width=34.0, goal_width=14.02,
               penalty_area_length=16.5, penalty_area_half_width=20.16,
               their_penalty_area_line_x=36.0, our_penalty_area_line_x=-36.0,
               catchable_area=1.3, kickable_area=1.085)


# rcssserver 19 values, used when there is no replay to read them from
DEFAULT_PARAMS = ("(ball_decay 0.94)(ball_size 0.085)(ball_speed_max 3)(ball_accel_max 2.7)"
                  "(player_decay 0.4)(player_size 0.3)(player_speed_max 1.05)(player_accel_max 1)"
                  "(dash_power_rate 0.006)(kickable_margin 0.7)(kick_power_rate 0.027)"
                  "(max_power 100)(max_dash_power 100)(min_dash_power 0)(max_moment 180)"
                  "(inertia_moment 5)(stamina_max 8000)(tackle_dist 2)(tackle_width 1.25)"
                  "(catch_area_l 1.2)(catch_area_w 1)(half_time 75)(simulator_step 100)")


def server_params():
    sp = pb2.ServerParam()
    rcgs = sorted(glob.glob(os.path.join(HERE, "logs", "*.rcg")))
    line = next((l for l in open(rcgs[-1], errors="replace") if l.startswith("(server_param")),
                DEFAULT_PARAMS) if rcgs else DEFAULT_PARAMS
    fields = {f.name: f for f in sp.DESCRIPTOR.fields}
    for name, val in re.findall(r"\((\w+) ([-\d.e]+)\)", line):
        f = fields.get(name)
        if f is None:
            continue
        try:
            if f.type in (f.TYPE_FLOAT, f.TYPE_DOUBLE):
                setattr(sp, name, float(val))
            elif f.type == f.TYPE_BOOL:
                setattr(sp, name, float(val) != 0.0)
            elif f.type in (f.TYPE_INT32, f.TYPE_INT64):
                setattr(sp, name, int(float(val)))
        except (TypeError, ValueError):
            pass
    for k, v in DERIVED.items():
        setattr(sp, k, v)
    return sp


def player(msg, unum, x, y, body=0.0, goalie=False):
    msg.uniform_number = unum
    msg.position.x, msg.position.y = x, y
    msg.body_direction = body
    msg.is_goalie = goalie
    return msg


def world(unum, on_ball):
    wm = pb2.WorldModel()
    wm.game_mode_type = pb2.GameModeType.Value("PlayOn")
    wm.cycle = 300
    wm.offside_line_x, wm.their_defense_line_x, wm.our_defense_line_x = 18.0, 18.0, -30.0
    wm.our_goalie_uniform_number = wm.their_goalie_uniform_number = 1
    me = {2: (-10.0, -8.0), 3: (5.0, 0.0), 4: (-5.0, 10.0), 5: (15.0, 6.0)}
    sx, sy = me[unum]
    player(wm.self, unum, sx, sy)
    wm.self.kick_rate = 0.022
    wm.self.stamina = 7000.0
    wm.self.is_kickable = on_ball
    wm.self.tackle_probability = 0.0
    bx, by = (sx + 0.5, sy) if on_ball else (5.5, 0.0)
    wm.ball.position.x, wm.ball.position.y = bx, by
    wm.ball.dist_from_self = ((bx - sx) ** 2 + (by - sy) ** 2) ** 0.5
    player(wm.teammates.add(), 1, -50.0, 0.0, goalie=True)
    for u, (x, y) in me.items():
        if u != unum:
            player(wm.teammates.add(), u, x, y)
    for u, x, y, g in ((1, 50.0, 0.0, True), (2, 10.0, -5.0, False),
                       (3, 12.0, 8.0, False), (4, 25.0, 0.0, False), (5, 0.0, 15.0, False)):
        player(wm.opponents.add(), u, x, y, body=180.0, goalie=g)
    wm.kickable_teammate_existance = (not on_ball) and unum != 3
    it = wm.intercept_table
    it.self_reach_steps, it.first_teammate_reach_steps, it.first_opponent_reach_steps = 3, 1, 5
    return wm


def b64(msg):
    return base64.b64encode(msg.SerializeToString()).decode("ascii")


def act(url, token, match, unum, on_ball, init):
    payload = {"protocol_version": 1, "phase": "on_ball" if on_ball else "off_ball",
               "match_id": match, "player_id": f"US_{unum}",
               "world_model": b64(world(unum, on_ball)),
               "home_position": [0.0, 0.0],
               "budget": {"match_ms": 75000, "ceiling_ms": 1000, "hard_ms": 1500, "max_cuts": 5}}
    if init:
        pt = pb2.PlayerType(id=0, player_speed_max=1.05, player_decay=0.4,
                            dash_power_rate=0.006, kickable_margin=0.7,
                            player_size=0.3, inertia_moment=5.0)
        payload["init"] = {"server_params": b64(server_params()),
                           "player_params": b64(pb2.PlayerParam()),
                           "player_types": {"0": b64(pt)}, "memory": {}}
    t0 = time.monotonic()
    r = requests.post(url + "/v1/act", json=payload, timeout=5,
                      headers={"Authorization": "Bearer " + token})
    return r, (time.monotonic() - t0) * 1000.0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--url", default="http://127.0.0.1:5055")
    ap.add_argument("--token", required=True)
    a = ap.parse_args()
    ok = True

    h = requests.get(a.url + "/health", timeout=5).json()
    print("health :", h)
    ok &= h.get("status") == "ok" and h.get("protocol_version") == 1
    c = requests.post(a.url + "/v1/check", timeout=5,
                      headers={"Authorization": "Bearer " + a.token})
    print("check  :", c.status_code, c.json())
    ok &= c.status_code == 200
    bad = requests.post(a.url + "/v1/check", timeout=5, headers={"Authorization": "Bearer wrong"})
    print("bad tok:", bad.status_code, "(should be 401)")
    ok &= bad.status_code == 401

    for on_ball in (True, False):
        # the first request of a session carries the init block
        r, ms = act(a.url, a.token, "selftest1", 3, on_ball, init=on_ball)
        j = r.json()
        print(f"{'on_ball ' if on_ball else 'off_ball'}: http {r.status_code}, {len(j.get('actions', []))} "
              f"action(s), agent cpu {j.get('cpu_ms', 0):.1f} ms, round trip {ms:.1f} ms, "
              f"timed_out={j.get('timed_out')}")
        ok &= r.status_code == 200 and bool(j.get("actions")) and not j.get("timed_out")

    # a match cycle: all four field players at once, repeated
    worst = 0.0
    with ThreadPoolExecutor(max_workers=4) as ex:
        for cycle in range(20):
            jobs = [ex.submit(act, a.url, a.token, "selftest2", u, u == 3, cycle == 0)
                    for u in (2, 3, 4, 5)]
            for f in jobs:
                r, ms = f.result()
                worst = max(worst, ms)
                j = r.json()
                ok &= r.status_code == 200 and bool(j.get("actions")) and not j.get("timed_out")
    print(f"burst  : 20 cycles x 4 players at once, worst round trip {worst:.1f} ms (deadline 1000 ms)")
    requests.post(a.url + "/v1/end_match", json={"match_id": "selftest1"}, timeout=5,
                  headers={"Authorization": "Bearer " + a.token})
    requests.post(a.url + "/v1/end_match", json={"match_id": "selftest2"}, timeout=5,
                  headers={"Authorization": "Bearer " + a.token})
    print("RESULT :", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
