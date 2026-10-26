# Your agent goes here. The Agent1 class must hold your final submission.
#
# Agent1: depth-limited expectimax over on-ball macro-actions, with a
# reach-time race model as the chance node, and a deterministic role
# assignment off the ball. Design notes: docs/03-formal-model.md and
# docs/decisions/.

import math

import numpy as np
from pyrusgeom.geom_2d import Vector2D
from src.student.interface import StarterAgent, Action, Tools, note

BIG = 999           # "never reaches it" in cycles


def _sig(z):
    return 1.0 / (1.0 + np.exp(-np.clip(z, -30.0, 30.0)))


class Physics:
    """Every constant the model needs, read once from server_params."""

    def __init__(self, sp):
        self.ball_decay = sp.ball_decay
        self.ball_speed_max = sp.ball_speed_max
        self.ball_accel_max = sp.ball_accel_max
        self.max_power = sp.max_power
        self.player_decay = sp.player_decay
        self.speed_max = sp.player_speed_max
        self.kickable = sp.kickable_margin + sp.player_size + sp.ball_size
        self.catchable = sp.catchable_area if sp.catchable_area > 0 else \
            math.hypot(sp.catch_area_l, sp.catch_area_w / 2.0)
        self.max_moment = sp.max_moment
        self.inertia_moment = sp.inertia_moment
        self.half_len = sp.pitch_half_length
        self.half_wid = sp.pitch_half_width
        self.goal_half = sp.goal_width / 2.0
        self.pen_x = sp.their_penalty_area_line_x
        self.pen_half_w = sp.penalty_area_half_width
        self.our_pen_x = -sp.pitch_half_length + sp.penalty_area_length
        # inertia: a player's velocity carries it vel / (1 - decay) further
        self.carry = 1.0 / (1.0 - self.player_decay)

        # dash table: distance covered after n full-power dashes from rest
        accel = sp.max_dash_power * sp.dash_power_rate
        table = []
        v = d = 0.0
        for _ in range(25):
            v = min(self.speed_max, v + accel)
            d += v
            table.append(d)
            v *= self.player_decay
        self.dash_table = np.array(table)
        self.cruise = table[-1] - table[-2]

    def dash_cycles(self, dist):
        """Cycles of full-power dashing from rest to cover `dist` (array)."""
        table = self.dash_table
        inside = np.searchsorted(table, dist, side="left") + 1
        beyond = len(table) + np.ceil((dist - table[-1]) / self.cruise)
        return np.where(dist <= 0.0, 0,
                        np.where(dist > table[-1], beyond, inside)).astype(np.int64)

    def max_one_kick_speed(self, kick_rate, ball_vx, ball_vy, angle_deg):
        """Fastest ball speed one touch can give along angle_deg (array
        version of Tools.calc_max_velocity)."""
        a = min(self.max_power * kick_rate, self.ball_accel_max)
        rad = np.radians(angle_deg)
        proj = np.cos(rad) * ball_vx + np.sin(rad) * ball_vy
        disc = proj * proj - (ball_vx * ball_vx + ball_vy * ball_vy) + a * a
        speed = proj + np.sqrt(np.maximum(disc, 0.0))
        return np.where(disc < 0.0, 0.0,
                        np.clip(speed, 0.0, self.ball_speed_max))


class Mover:
    """A player reduced to floats."""

    __slots__ = ("unum", "x", "y", "ix", "iy", "speed", "body", "goalie")

    def __init__(self, p, phys):
        pos, vel = p.position, p.velocity
        self.unum = p.uniform_number
        self.x, self.y = pos.x(), pos.y()
        self.ix = self.x + vel.x() * phys.carry
        self.iy = self.y + vel.y() * phys.carry
        self.speed = math.hypot(vel.x(), vel.y())
        self.body = p.body_direction
        self.goalie = p.is_goalie

    @classmethod
    def placed(cls, unum, x, y, body, goalie):
        """A standing player at (x, y): a predicted, not an observed one."""
        m = cls.__new__(cls)
        m.unum, m.x, m.y, m.ix, m.iy = unum, x, y, x, y
        m.speed, m.body, m.goalie = 0.0, body, goalie
        return m


class Group:
    """Players as parallel arrays, so a race is one numpy expression."""

    def __init__(self, movers):
        self.movers = movers
        self.n = len(movers)
        self.x = np.array([p.x for p in movers], float)
        self.y = np.array([p.y for p in movers], float)
        self.ix = np.array([p.ix for p in movers], float)
        self.iy = np.array([p.iy for p in movers], float)
        self.body = np.array([p.body for p in movers], float)
        self.speed = np.array([p.speed for p in movers], float)
        self.goalie = np.array([p.goalie for p in movers], bool)


class Model:
    """The formal model for one decision: the state as arrays, the race
    (who reaches a moving ball first) and the evaluation V(s)."""

    # evaluation weights (D2 feature set; values PROVISIONAL, tuned by batch)
    W_PROG, W_THREAT, W_SHOT, W_SPACE, W_DEPTH, W_OPT = \
        0.30, 0.30, 0.30, 0.12, 0.10, 0.10
    W_TURN_PROG, W_TURN_THREAT = 0.25, 0.75
    GOAL = 2.0
    BACKPASS = -1.6             # our goalie handles it: indirect free kick (D5)
    # race -> probability: p = sigmoid((margin - M0) / S), margin in cycles
    M0, S = 0.5, 1.0
    HORIZON = 45

    def __init__(self, agent, phys):
        wm = agent.wm
        self.phys = phys
        self.me = Mover(wm.self, phys)
        mates = [Mover(t, phys) for t in wm.teammates if t.uniform_number > 0]
        self.field_mates = [m for m in mates if not m.goalie]
        self.opps = Group([Mover(o, phys) for o in wm.opponents
                           if o.uniform_number > 0])
        self.mates = Group(self.field_mates)
        self.keeper = Group([m for m in mates if m.goalie])
        b = wm.ball
        self.bx, self.by = b.position.x(), b.position.y()
        self.bvx, self.bvy = b.velocity.x(), b.velocity.y()
        self.offside_x = wm.offside_line_x
        self.their_line = wm.their_defense_line_x

    # reach times

    def reach(self, X, Y, g, opp_side):
        """Cycles for each player of group g to control a ball at (X, Y).
        X, Y: arrays of any shape S -> result shape S + (g.n,).
        Opponents get at most one turn (the adversary's best case)."""
        ph = self.phys
        dx = X[..., None] - g.ix
        dy = Y[..., None] - g.iy
        if opp_side:
            in_box = (X > ph.pen_x) & (np.abs(Y) < ph.pen_half_w)
            ctrl = np.where(g.goalie & in_box[..., None],
                            ph.catchable, ph.kickable)
        else:
            ctrl = ph.kickable
        dist = np.hypot(dx, dy) - ctrl
        diff = np.abs((np.degrees(np.arctan2(dy, dx)) - g.body + 180.0)
                      % 360.0 - 180.0)
        per_turn = ph.max_moment / (1.0 + ph.inertia_moment * g.speed)
        turns = 1 if opp_side else np.where(diff <= per_turn, 1, 2)
        turns = np.where((dist > 1.0) & (diff > 15.0), turns, 0)
        return turns + ph.dash_cycles(dist)

    def trajectories(self, spd, ang, delay):
        """Ball positions for K kicks from the ball: X, Y of shape (K, T),
        index = cycle. Also the cycle each trajectory ends (`last`) and why
        (`kind`: 0 rolls to a stop, 1 goal, 2 out, 3 own goal)."""
        ph = self.phys
        K = len(spd)
        T = self.HORIZON + int(delay.max()) + 1
        t = np.arange(T)
        s = np.clip(t[None, :] - delay[:, None], 0, None)
        travel = spd[:, None] * (1.0 - ph.ball_decay ** s) / (1.0 - ph.ball_decay)
        rad = np.radians(ang)
        X = self.bx + np.cos(rad)[:, None] * travel
        Y = self.by + np.sin(rad)[:, None] * travel
        ev = (X > ph.half_len) | (X < -ph.half_len) | (np.abs(Y) > ph.half_wid)
        has = ev.any(axis=1)
        last = np.where(has, ev.argmax(axis=1), T - 1)
        k = np.arange(K)
        lx, ly = X[k, last], Y[k, last]
        kind = np.where(~has, 0,
                np.where((lx > ph.half_len) & (np.abs(ly) < ph.goal_half - 0.15), 1,
                np.where((lx < -ph.half_len) & (np.abs(ly) < ph.goal_half + 1.0), 3, 2)))
        return X, Y, t, last, kind

    def first_reach(self, traj, g, opp_side, where=None):
        """Earliest cycle any player of g controls the ball, per kick, and
        which player (index into g). (BIG, -1) when nobody can. `where`
        (K, T) limits it to the cycles the ball is in some region."""
        X, Y, t, last, kind = traj
        K = X.shape[0]
        if g.n == 0:
            return np.full(K, BIG), np.full(K, -1)
        R = self.reach(X, Y, g, opp_side)                       # (K, T, J)
        ok = (R <= t[None, :, None]) & (t[None, :] <= last[:, None])[:, :, None]
        k = np.arange(K)
        # a ball that rolls to a stop is reached eventually by everyone
        late = np.maximum(last[:, None], R[k, last, :])
        if where is not None:
            ok &= where[:, :, None]
            late = np.where(where[k, last][:, None], late, BIG)
        tj = np.where(ok.any(axis=1), ok.argmax(axis=1),
                      np.where((kind == 0)[:, None], late, BIG))
        j = tj.argmin(axis=1)
        return tj[k, j], j

    # evaluation

    def lane_margin(self, ax, ay, qx, qy):
        """How far (m) each opponent is outside the a->q lane, minus what it
        could close while the ball travels. Shape broadcast(a, q) + (J,)."""
        o = self.opps
        vx, vy = qx - ax, qy - ay
        L2 = np.maximum(vx * vx + vy * vy, 1e-6)
        u = np.clip(((o.x - ax[..., None]) * vx[..., None]
                     + (o.y - ay[..., None]) * vy[..., None]) / L2[..., None],
                    0.0, 1.0)
        gap = np.hypot(o.x - (ax[..., None] + vx[..., None] * u),
                       o.y - (ay[..., None] + vy[..., None] * u))
        return gap - 1.0 - 0.15 * u * np.sqrt(L2)[..., None]

    def v_own(self, xs, ys):
        """V(s) when we hold the ball at each (xs, ys)."""
        ph = self.phys
        hl, gh = ph.half_len, ph.goal_half
        o = self.opps
        prog = (xs + hl) / (2.0 * hl)
        threat = np.exp(-np.maximum(0.0, np.hypot(hl - xs, ys) - 8.0) / 12.0)

        # space: how soon the nearest opponent gets there
        if o.n:
            space = np.clip(self.reach(xs, ys, o, True).min(axis=-1), 0, 10) / 10.0
        else:
            space = np.ones_like(xs)

        # shot: opponents inside the triangle (point, both posts)
        def cross(ax, ay, bx, by):
            return ax * by - ay * bx
        px, py = o.x, o.y
        Ax, Ay = xs[..., None], ys[..., None]
        d1 = cross(px - Ax, py - Ay, hl - Ax, -gh - Ay)
        d2 = cross(px - hl, py + gh, 0.0, 2.0 * gh)
        d3 = cross(px - hl, py - gh, Ax - hl, Ay - gh)
        inside = (((d1 >= 0) & (d2 >= 0) & (d3 >= 0))
                  | ((d1 <= 0) & (d2 <= 0) & (d3 <= 0)))
        shot = threat / (1.0 + inside.sum(axis=-1))

        # depth: behind their last line of defence
        depth = _sig((xs - self.their_line) / 2.0)

        # options: teammates 4-30 m away with an open lane from the point
        m = self.mates
        if m.n and o.n:
            ax = np.broadcast_to(xs[..., None], xs.shape + (m.n,))
            ay = np.broadcast_to(ys[..., None], ys.shape + (m.n,))
            qx = np.broadcast_to(m.x, ax.shape)
            qy = np.broadcast_to(m.y, ay.shape)
            dist = np.hypot(qx - ax, qy - ay)
            open_ = (self.lane_margin(ax, ay, qx, qy).min(axis=-1) > 0.0) \
                & (dist > 4.0) & (dist < 30.0)
            options = np.minimum(open_.sum(axis=-1) / 3.0, 1.0)
        else:
            options = np.zeros_like(xs)

        return (self.W_PROG * prog + self.W_THREAT * threat
                + self.W_SHOT * shot + self.W_SPACE * space
                + self.W_DEPTH * depth + self.W_OPT * options)

    def v_turn(self, xs, ys):
        """V(s) when they win the ball at each (xs, ys)."""
        hl = self.phys.half_len
        prog = (xs + hl) / (2.0 * hl)
        threat = np.exp(-np.maximum(0.0, np.hypot(xs + hl, ys) - 8.0) / 12.0)
        return -(self.W_TURN_PROG * (1.0 - prog) + self.W_TURN_THREAT * threat)

    # chance nodes: K kicks at once

    def child(self, x, y, t, receiver):
        """The state after a pass: `receiver` has the ball at (x, y), t
        cycles from now, and every opponent has spent those t cycles
        closing on it (the adversary's best case). Others stay put."""
        ph = self.phys
        c = object.__new__(type(self))
        c.__dict__.update(self.__dict__)
        c.bx, c.by, c.bvx, c.bvy = x, y, 0.0, 0.0
        opps = []
        for o in self.opps.movers:
            dx, dy = x - o.ix, y - o.iy
            d = math.hypot(dx, dy)
            step = min(max(0.0, d - 2.0), 0.8 * t * ph.speed_max)
            k = step / d if d > 1e-6 else 0.0
            opps.append(Mover.placed(o.unum, o.ix + dx * k, o.iy + dy * k,
                                     math.degrees(math.atan2(dy, dx)), o.goalie))
        c.opps = Group(opps)
        everyone = [self.me] + self.field_mates
        c.me = Mover.placed(receiver.unum, x, y, receiver.body, False)
        c.field_mates = [p for p in everyone if p.unum != receiver.unum]
        c.mates = Group(c.field_mates)
        return c

    def eval_kicks(self, spd, ang, delay, receivers):
        """Expected value of each kick. Returns (ev, p, receiver_idx, aux)
        where aux holds what a second ply needs: the receive point and
        cycle, the turnover value, and which kicks are plain passes."""
        traj = self.trajectories(spd, ang, delay)
        X, Y, _, last, kind = traj
        t_opp, _ = self.first_reach(traj, self.opps, True)
        t_us, j_us = self.first_reach(traj, receivers, False)
        k = np.arange(len(spd))
        ui, oi = np.minimum(t_us, last), np.minimum(t_opp, last)
        p = _sig((t_opp - t_us - self.M0) / self.S)
        lose = self.v_turn(X[k, oi], Y[k, oi])
        ev = p * self.v_own(X[k, ui], Y[k, ui]) + (1.0 - p) * lose

        goal = (kind == 1) & (last < t_us)
        pg = _sig((t_opp - last - self.M0) / self.S)
        ev = np.where(goal, pg * self.GOAL + (1.0 - pg) * lose, ev)
        out = (kind >= 2) & (last < np.minimum(t_us, t_opp))
        ev = np.where(out, np.where(kind == 3, -self.GOAL,
                                    self.v_turn(X[k, last], Y[k, last])), ev)
        aux = {"ux": X[k, ui], "uy": Y[k, ui], "t": t_us, "lose": lose,
               "pass": ~goal & ~out & (j_us >= 0) & (t_us < BIG)}
        if self.keeper.n:
            ph = self.phys
            box = (X < ph.our_pen_x) & (np.abs(Y) < ph.pen_half_w)
            t_gk, _ = self.first_reach(traj, self.keeper, False, box)
            back = (t_gk < np.minimum(t_us, t_opp)) & ~goal
            ev = np.where(back, self.BACKPASS, ev)
            aux["pass"] &= ~back
        p = np.where(goal, pg, np.where(out, 0.0, p))
        return ev, p, j_us, aux

    def intercept_times(self, group, opp_side):
        """Each player's earliest cycle to the ball as it moves now."""
        spd = np.array([math.hypot(self.bvx, self.bvy)])
        ang = np.array([math.degrees(math.atan2(self.bvy, self.bvx))])
        traj = self.trajectories(spd, ang, np.array([0]))
        X, Y, t, last, kind = traj
        if group.n == 0:
            return np.zeros(0), traj
        R = self.reach(X, Y, group, opp_side)[0]                # (T, J)
        ok = (R <= t[:, None]) & (t <= last[0])[:, None]
        late = np.maximum(last[0], R[last[0]])
        tj = np.where(ok.any(axis=0), ok.argmax(axis=0),
                      late if kind[0] == 0 else BIG)
        return tj, traj


class Agent1(StarterAgent):
    """Expectimax on the ball, deterministic roles off it."""

    MATCH_CYCLES = 1500
    DRIBBLE_SPEED = 0.75        # m/cycle with the ball at our feet
    HOLD_PENALTY = 0.04         # holding wastes a cycle
    TACKLE_MIN_P = 0.8          # D3: strict tackling (foul=False always)
    TACKLE_MAX_BEHIND = 135.0   # D5: never tackle a carrier from behind
    MODEL = Model
    # D4: second ply
    GAMMA = 0.9                 # a later payoff is worth a little less
    CONTROL_DELAY = 1           # cycles a receiver needs before kicking
    ON_BALL_SHARE = 6.0         # on-ball allowance, x the fair per-cycle share
    WALL_RESERVE_MS = 500.0     # stop deepening with this much of the 1s left
                                # (network latency or other players' threads
                                # can eat wall time that CPU accounting misses)

    # --- VARIANT CONFIG (tools/make_submissions.py rewrites this block) ---
    VARIANT = "balanced"
    DEFENSE = "midblock"        # D3: "midblock" or "press"
    SHOT_RANGE = 35.0           # shoot only from inside this distance
    SHOT_N = 5                  # goal-mouth targets (1 = the widest gap only)
    PASS_RINGS = ((3.5, 6),)    # (radius, n) rings of points round a receiver
    PASS_PACES = ("fast", "soft")
    LONG_ANGLES = (-40.0, -20.0, 0.0, 20.0, 40.0)
    DRIBBLE_ANGLES = (-60.0, -30.0, 0.0, 30.0, 60.0)   # off the line to goal
    DRIBBLE_LENS = (5.0,)
    DEPTH2_K = 8                # passes expanded at ply 2 (at most)
    M0 = None                   # race margin override (None: the Model's)
    ADAPTIVE = False            # True: ZONES overrides the above by ball zone
    ZONES = {}
    # --- END VARIANT CONFIG ---

    PARAM_KEYS = ("SHOT_RANGE", "SHOT_N", "PASS_RINGS", "PASS_PACES",
                  "LONG_ANGLES", "DRIBBLE_ANGLES", "DRIBBLE_LENS", "DEPTH2_K",
                  "M0")

    def __init__(self):
        super().__init__()
        self.phys = None

    # budget

    def allowance_ms(self, agent, share):
        """CPU ms this decision may use: a share of the fair per-cycle
        budget, never near the 1s wall-clock cap."""
        b = agent.budget
        left = b.remaining_ms
        if left == float("inf"):
            left = 75000.0
        cycles_left = max(50, self.MATCH_CYCLES - agent.wm.cycle)
        return max(1.0, min(share * left / cycles_left,
                            b.decision_remaining_ms - 250.0))

    def model(self, agent):
        if self.phys is None:
            self.phys = Physics(agent.server_params)
        m = self.MODEL(agent, self.phys)
        m0 = self.params(m)["M0"]
        if m0 is not None:
            m.M0 = m0
        return m

    def params(self, m):
        """The sampling parameters for this state: the class defaults, or
        with ADAPTIVE the defaults overridden by the ball's third (D6)."""
        q = {k: getattr(self, k) for k in self.PARAM_KEYS}
        if self.ADAPTIVE:
            third = m.phys.half_len / 3.0
            zone = ("own" if m.bx < -third else
                    "final" if m.bx > third else "middle")
            q.update(self.ZONES.get(zone, {}))
        return q

    # on the ball

    def receivers(self, m):
        """Teammates who may legally receive: no goalie (back-pass) and
        nobody standing offside right now."""
        line = max(m.offside_x, m.bx, 0.0)
        return [t for t in m.field_mates if t.x <= line + 0.3 or t.x < 0.0]

    def candidates(self, m, kr, receivers):
        """Our max node's children as (kind, target, speed, angle, delay).
        kr is the kicker's kick rate (it limits one-touch pace)."""
        ph = m.phys
        q = self.params(m)
        out = []

        def one_touch(ang):
            return float(ph.max_one_kick_speed(kr, m.bvx, m.bvy, ang))

        # shots: the goal mouth, one touch and full wind-up
        if q["SHOT_N"] and math.hypot(ph.half_len - m.bx, m.by) < q["SHOT_RANGE"]:
            for ty in self.shot_targets(m, q["SHOT_N"]):
                ang = math.degrees(math.atan2(ty - m.by, ph.half_len - m.bx))
                target = Vector2D(ph.half_len, ty)
                one = one_touch(ang)
                if one > 1.8:
                    out.append(("shot1", target, one, ang, 0))
                out.append(("shot3", target, ph.ball_speed_max, ang, 2))

        # passes: each legal receiver and rings round them
        for t in receivers:
            centre = Vector2D(t.x, t.y)
            points = [centre]
            for radius, n in q["PASS_RINGS"]:
                points += Tools.points_around(centre, radius, n)
            for p in points:
                tx, ty = p.x(), p.y()
                if abs(tx) > ph.half_len - 1.0 or abs(ty) > ph.half_wid - 1.0:
                    continue
                dist = math.hypot(tx - m.bx, ty - m.by)
                if dist < 3.0:
                    continue
                ang = math.degrees(math.atan2(ty - m.by, tx - m.bx))
                one = one_touch(ang)
                fast = ph.ball_speed_max
                soft = min(fast, max(1.0, (dist + 4.0) * (1.0 - ph.ball_decay)))
                pace = {"fast": fast, "soft": soft, "medium": 0.5 * (fast + soft)}
                for spd in (pace[k] for k in q["PASS_PACES"]):
                    out.append(("pass", p, spd, ang, 0 if spd <= one else 2))

        # long balls up the field (a clearance that was planned)
        for ang in q["LONG_ANGLES"]:
            target = Vector2D(m.bx + 40.0 * math.cos(math.radians(ang)),
                              m.by + 40.0 * math.sin(math.radians(ang)))
            delay = 0 if one_touch(ang) >= ph.ball_speed_max - 0.2 else 2
            out.append(("long", target, ph.ball_speed_max, ang, delay))
        return out

    def shot_targets(self, m, n):
        """n points across the goal mouth; n = 1 is the single point
        furthest from their goalie (the widest gap)."""
        ph = m.phys
        g = ph.goal_half - 0.7
        if n > 1:
            return [-g + 2.0 * g * i / (n - 1) for i in range(n)]
        keeper = [o for o in m.opps.movers if o.goalie]
        ky = keeper[0].y if keeper else 0.0
        return [g if ky < 0.0 else -g]

    def eval_dribbles(self, m, angles):
        """Chance node for dribbles: the race at 4 points along each path,
        for every (angle, length) pair. Returns (ev, p, end_x, end_y);
        out-of-bounds get -inf."""
        ph = m.phys
        lens = np.array(self.params(m)["DRIBBLE_LENS"], float)
        rad = np.repeat(np.radians(angles), len(lens))
        L = np.tile(lens, len(angles))[:, None]
        frac = np.array([0.25, 0.5, 0.75, 1.0])
        px = m.bx + np.cos(rad)[:, None] * L * frac
        py = m.by + np.sin(rad)[:, None] * L * frac
        t_me = L * frac / self.DRIBBLE_SPEED
        if m.opps.n:
            t_opp = m.reach(px, py, m.opps, True).min(axis=-1)
        else:
            t_opp = np.full(px.shape, BIG)
        p = _sig(((t_opp - t_me).min(axis=1) - 1.5) / m.S)
        ex, ey = px[:, -1], py[:, -1]
        ev = p * m.v_own(ex, ey) + (1.0 - p) * m.v_turn(ex, ey)
        inside = (np.abs(ex) < ph.half_len - 1.0) & (np.abs(ey) < ph.half_wid - 1.0)
        return np.where(inside, ev, -np.inf), p, ex, ey

    def dribble_angles(self, m):
        """A forward fan of directions around the line to goal."""
        goal_ang = math.degrees(math.atan2(-m.by, m.phys.half_len - m.bx))
        return goal_ang + np.array(self.params(m)["DRIBBLE_ANGLES"], float)

    def kick_options(self, m, kr, extra_delay=0):
        """Generate and evaluate every kick from m's ball in one batch.
        Returns (candidates, eval_kicks result or None, receiver group)."""
        recv = Group(self.receivers(m))
        cands = self.candidates(m, kr, recv.movers)
        if not cands:
            return cands, None, recv
        res = m.eval_kicks(np.array([c[2] for c in cands]),
                           np.array([c[3] for c in cands]),
                           np.array([c[4] for c in cands]) + extra_delay, recv)
        return cands, res, recv

    def best_followup(self, m, kr):
        """The second ply's max node: the receiver's best action in the
        predicted state m (a kick, a dribble, or keeping it)."""
        best = float(m.v_own(np.array([m.bx]), np.array([m.by]))[0]) \
            - self.HOLD_PENALTY
        cands, res, _ = self.kick_options(m, kr, self.CONTROL_DELAY)
        if cands:
            best = max(best, float(res[0].max()))
        return max(best, float(self.eval_dribbles(m, self.dribble_angles(m))[0].max()))

    def on_ball(self, agent) -> None:
        m = self.model(agent)
        start = agent.budget.remaining_ms
        allow = self.allowance_ms(agent, self.ON_BALL_SHARE)
        kr = agent.wm.self.kick_rate
        options = []          # (ev, action tuple)

        # hold: a ply like any other - one cycle on, the opponents are a
        # cycle closer, and we pick the best follow-up from there
        bx, by = np.array([m.bx]), np.array([m.by])
        t_opp = m.reach(bx, by, m.opps, True).min() if m.opps.n else BIG
        p_keep = float(_sig((t_opp - 2.0) / m.S))
        later = self.best_followup(m.child(m.bx, m.by, 1, m.me), kr)
        ev_hold = (p_keep * (self.GAMMA * later - self.HOLD_PENALTY)
                   + (1.0 - p_keep) * float(m.v_turn(bx, by)[0]))
        options.append((ev_hold, ("hold",)))

        # dribbles: a forward fan
        ev, p, ex, ey = self.eval_dribbles(m, self.dribble_angles(m))
        i = int(ev.argmax())
        options.append((float(ev[i]), ("dribble", Vector2D(float(ex[i]), float(ey[i])))))

        # kicks: shots, passes and long balls, all in one batch (ply 1)
        cands, res, recv = self.kick_options(m, kr)
        n2 = 0
        if cands:
            ev, p, j, aux = res
            ev = ev.copy()
            # ply 2: expand the most promising passes, best first, while
            # the allowance lasts; the rest keep their static value
            is_pass = aux["pass"]
            k2 = self.params(m)["DEPTH2_K"]
            for i in np.argsort(-np.where(is_pass, ev, -np.inf))[:k2]:
                if (not is_pass[i] or start - agent.budget.remaining_ms > allow
                        or agent.budget.decision_remaining_ms < self.WALL_RESERVE_MS):
                    break
                child = m.child(float(aux["ux"][i]), float(aux["uy"][i]),
                                int(aux["t"][i]), recv.movers[int(j[i])])
                v2 = self.GAMMA * self.best_followup(child, kr)
                ev[i] = p[i] * v2 + (1.0 - p[i]) * aux["lose"][i]
                n2 += 1
            i = int(ev.argmax())
            options.append((float(ev[i]), cands[i]))

        best = max(options, key=lambda o: o[0])
        self.execute(agent, m, best[1])
        note(agent, best[1][0], ev=round(best[0], 3), n=len(cands), d2=n2,
             ms=round(start - agent.budget.remaining_ms, 2))

    def execute(self, agent, m, act):
        kind = act[0]
        ph = m.phys
        if kind == "hold":
            Action.hold(agent)
        elif kind == "dribble":
            Action.dribble(agent, act[1])
        elif kind == "shot1":
            Action.kick_one_step(agent, act[1])
        elif kind in ("shot3", "long"):
            Action.kick(agent, act[1], 1)
        else:
            target, spd = act[1], act[2]
            dist = target.dist(agent.wm.ball.position)
            n = Tools.steps_required(spd, dist, ph.ball_decay,
                                     ph.ball_speed_max) or 1
            Action.kick(agent, target, n)
        Action.clear(agent)          # only runs if the above emitted nothing

    # off the ball

    def roles(self, m):
        """Our field players' interception times, keyed by unum, computed
        identically in every process so roles agree without talking."""
        group = Group([m.me] + m.field_mates)
        tj, traj = m.intercept_times(group, False)
        ours = {p.unum: int(t) for p, t in zip(group.movers, tj)}
        t_opp, _ = m.intercept_times(m.opps, True)
        opp_best = int(t_opp.min()) if len(t_opp) else BIG
        order = sorted(ours, key=lambda u: (ours[u], u))
        return ours, order, opp_best, traj

    def off_ball(self, agent) -> None:
        wm = agent.wm
        m = self.model(agent)
        me = wm.self.uniform_number
        ours, order, t_opp, traj = self.roles(m)
        chaser = order[0]

        # an opponent is on the ball and we can win it cleanly
        # (wm.self.foul_probability is no help here: it reads 0.93-1.0 on
        # every tackle, fouled or clean - see D3)
        if (wm.kickable_opponent_existance
                and wm.self.tackle_probability >= self.TACKLE_MIN_P
                and self.facing_carrier(wm)):
            # push it away from our goal, but stay within +-90 of the body
            # so the tackle keeps at least half its force
            rel = (0.0 - wm.self.body_direction + 180.0) % 360.0 - 180.0
            rel = max(-90.0, min(90.0, rel))
            Action.tackle(agent, rel, False)
            note(agent, "tackle", p=round(wm.self.tackle_probability, 2),
                 dir=round(rel))
            Action.intercept(agent)
            return

        if not wm.kickable_teammate_existance and chaser == me:
            note(agent, "chase", t=ours[me], opp=t_opp)
            Action.intercept(agent)
            return

        attacking = wm.kickable_teammate_existance or ours[chaser] < t_opp
        if attacking:
            target = self.support_spot(agent, m)
            note(agent, "support")
        elif self.DEFENSE == "press":
            target, role = self.press_spot(agent, m, order, t_opp, traj)
            note(agent, role)
        else:
            target, role = self.midblock_spot(agent, m, chaser)
            note(agent, role)
        Action.go_to_point(agent, target, max_dash_power=self.dash_power(agent))
        Action.go_to_point(agent, Tools.home_position(agent))

    def facing_carrier(self, wm):
        """True unless we are within 45 degrees of straight behind the
        opponent nearest the ball: tackles from there were fouls 24% of the
        time, from the front or side almost never (D5)."""
        ball = wm.ball.position
        carrier = min((o for o in wm.opponents if o.uniform_number > 0),
                      key=lambda o: o.position.dist(ball), default=None)
        if carrier is None:
            return False
        a = (wm.self.position - carrier.position).th().degree()
        off = abs((a - carrier.body_direction + 180.0) % 360.0 - 180.0)
        return off < self.TACKLE_MAX_BEHIND

    def support_spot(self, agent, m):
        """The open spot near my formation slot that a pass from the ball
        reaches best. Spots next to a teammate are penalised, so the
        supporters spread out (only shared state is used)."""
        ph = m.phys
        line = max(m.offside_x, 0.0)
        home = Tools.home_position(agent)
        spots = [home] + Tools.points_around(home, 6.0, 6)
        sx = np.array([s.x() for s in spots])
        sy = np.array([s.y() for s in spots])
        ok = ((np.abs(sx) < ph.half_len - 2.0) & (np.abs(sy) < ph.half_wid - 2.0)
              & (sx < line - 0.5))
        if not ok.any():
            return home
        bx, by = np.full_like(sx, m.bx), np.full_like(sy, m.by)
        if m.opps.n:
            lane = _sig(m.lane_margin(bx, by, sx, sy).min(axis=-1))
        else:
            lane = np.ones_like(sx)
        crowd = sum(0.15 * (np.hypot(sx - t.x, sy - t.y) < 6.0)
                    for t in m.field_mates)
        v = (m.v_own(sx, sy) * lane - crowd
             - 0.01 * np.hypot(sx - m.me.x, sy - m.me.y)
             - 0.2 * (np.hypot(sx - m.bx, sy - m.by) > 30.0))
        return spots[int(np.where(ok, v, -np.inf).argmax())]

    def press_spot(self, agent, m, order, t_opp, traj):
        """D3 high press. The chaser goes for the ball (handled above); the
        second-fastest covers goal-side of where they will win it; the rest
        cut the passing lanes to the most dangerous receivers (marking
        goal-side instead when the ball is in our third). Greedy in unum
        order over shared state, so every process gets the same answer."""
        ph = m.phys
        me = agent.wm.self.uniform_number
        gx = -ph.half_len
        X, Y, _, last, _ = traj
        i = int(min(t_opp, last[0]))
        cx, cy = float(X[0, i]), float(Y[0, i])     # where they get the ball

        dx, dy = gx - cx, -cy
        d = max(math.hypot(dx, dy), 1e-6)
        if len(order) > 1 and order[1] == me:
            k = min(2.5, d)
            return Vector2D(cx + dx / d * k, cy + dy / d * k), "cover"

        opps = [p for p in m.opps.movers if not p.goalie]
        carrier = min(opps, key=lambda p: math.hypot(p.x - cx, p.y - cy),
                      default=None)
        threats = sorted([p for p in opps if p is not carrier],
                         key=lambda p: (math.hypot(p.x - gx, p.y), p.unum))
        pos = {p.unum: p for p in [m.me] + m.field_mates}
        deep = cx < -ph.half_len / 3.0
        for u in sorted(order[2:]):
            if not threats:
                break
            p = pos[u]
            o = min(threats, key=lambda o: (math.hypot(o.x - p.x, o.y - p.y), o.unum))
            threats.remove(o)
            if u != me:
                continue
            if deep:
                ex, ey = gx - o.x, -o.y
                e = max(math.hypot(ex, ey), 1e-6)
                return Vector2D(o.x + ex / e * 2.0, o.y + ey / e * 2.0), "mark"
            return Vector2D(cx + (o.x - cx) * 0.6, cy + (o.y - cy) * 0.6), "cut"
        return Tools.home_position(agent), "shape"

    def midblock_spot(self, agent, m, chaser):
        """v1 mid-block: whoever is nearest the ball-goal line blocks it,
        the rest mark the most dangerous opponents goal-side."""
        ph = m.phys
        me = agent.wm.self.uniform_number
        gx = -ph.half_len
        threats = sorted([o for o in m.opps.movers if not o.goalie
                          and math.hypot(o.x - m.bx, o.y - m.by) > 2.0],
                         key=lambda o: (math.hypot(o.x - gx, o.y), o.unum))
        others = sorted([p for p in [m.me] + m.field_mates if p.unum != chaser],
                        key=lambda p: p.unum)
        if not others:
            return Tools.home_position(agent), "shape"
        to_gx, to_gy = gx - m.bx, -m.by
        L = math.hypot(to_gx, to_gy)
        k = min(8.0, 0.4 * L) / max(L, 1e-6)
        bpx, bpy = m.bx + to_gx * k, m.by + to_gy * k
        blocker = min(others, key=lambda p: (math.hypot(p.x - bpx, p.y - bpy), p.unum))
        if blocker.unum == me:
            return Vector2D(bpx, bpy), "block"
        for p in others:
            if p.unum == blocker.unum or not threats:
                continue
            o = min(threats, key=lambda o: (math.hypot(o.x - p.x, o.y - p.y), o.unum))
            threats.remove(o)
            if p.unum == me:
                dx, dy = gx - o.x, -o.y
                d = max(math.hypot(dx, dy), 1e-6)
                return Vector2D(o.x + dx / d * 2.0, o.y + dy / d * 2.0), "mark"
        return Tools.home_position(agent), "shape"


# --- DEV ONLY (tools/make_submissions.py strips from here to the end marker) ---

class Agent1Press(Agent1):
    """A/B variant: the D3 high press instead of the mid-block."""
    DEFENSE = "press"


class ModelV1(Model):
    """A/B variant: the v1 evaluation (progress, threat, space only)."""
    W_PROG, W_THREAT, W_SHOT, W_SPACE, W_DEPTH, W_OPT = \
        0.35, 0.65, 0.0, 0.15, 0.0, 0.0


class Agent1F1(Agent1):
    """A/B variant: Agent1 with the v1 evaluation features."""
    MODEL = ModelV1


class Baseline(StarterAgent):
    """The unmodified starter, for A/B batches."""


class Agent2(StarterAgent):
    def on_ball(self, agent) -> None:
        return None

    def off_ball(self, agent) -> None:
        return None

# STARTER CODE ENDS HERE #
