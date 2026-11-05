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
        # a ball at a player's feet can be tackled from further than it can
        # be kicked (D9)
        self.tackle_reach = max(sp.tackle_dist, self.kickable)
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
    # S30: HELIOS scored in 9% of the possessions it began in its own box and
    # 15-17% of those from midfield or near our goal (replays, rounds 19-22):
    # x GOAL = 2, a turnover costs ~0.2-0.35 anywhere. v_turn said 0.02 near
    # their goal and 1.0 near ours. A flat part makes losing it high costly.
    W_TURN_BASE = 0.0
    GOAL = 2.0
    BACKPASS = -1.6             # our goalie handles it: indirect free kick (D5)
    OWN_BOX_RISK = 1.0          # penalty for a kick from outside our box that ends inside it
    OWN_BOX_PATH = True         # ...also when only its path (if missed) runs into our box
    # race -> probability: p = sigmoid((margin - M0 - M_T * t) / S), margin in
    # cycles, t = the ball's flight time. Reach estimates and kick noise both
    # drift with flight time, so long balls must win by more (D7: calibrated
    # on traced matches, where >=95% predictions came true 77-89% of the time)
    M0, S, M_T = 0.5, 1.0, 0.1
    # S26: passes the race rated p >= 0.95 reached a teammate 83% of the time
    # from our box and 94% from our third (97-98% elsewhere; 479 traced
    # passes vs HELIOS). Extra margin (cycles) on kicks from our own third,
    # where a lost ball is a chance against us.
    OWN_THIRD_M = 0.0
    # D9: where opponents get tackle reach on a ball at our feet:
    # "none", "dribble" (dribble paths only) or "all" (+ kick wind-ups, hold)
    FEET_REACH = "none"
    # D10: cycles added to their keeper's reach in the shot race. The framework
    # keeper reacts late (HELIOS's shots beat it 80-90%), but HELIOS's own
    # keeper does not: any delay made us shoot into saves and cut our goals
    # vs HELIOS from 10 to 2 in 16 matches. 0 = the plain race (reverted).
    # 29 Oct, back to 0: replaying this race on 169 real shots on target (all
    # league replays), shots the keeper cannot reach scored 75/76, shots he
    # reaches 18/93 however early he is. A delay of 3 rated the second kind
    # as goals (Brier 0.229 vs 0.110): our long shots went to the keeper.
    GK_DELAY = 0
    # 29 Oct (league loss vs yash_hardhik: all 8 times their keeper got the
    # ball it was from our shot): v_turn says losing it to their keeper costs
    # ~0, but HELIOS scored from 9% of possessions begun in its own box, so
    # x GOAL 2 that is about 0.18
    KEEPER_LOSS = 0.18
    # S24: the server keeper can't dash backwards (min_dash_power 0, Piazza
    # @32): an advanced keeper is slow to get back, so a shot past him is
    # likelier than the plain race says. Extra cycles when he is off his line.
    GK_BACK_DELAY = 2           # S24 kept (round 19: 7-40 vs 4-38)
    KEEPER_OUT = 6.0
    # S1 (strategy log, docs/strategies.md): a shot's chance of beating the
    # keeper, fitted on 139 of our on-target shots vs HELIOS (logistic in the
    # shot distance and the keeper's gap to where the ball crosses the line;
    # predicted 0.8-1.0 scored 91%, 0.6-0.8 scored 75%). Field defenders
    # still block shots through the race. "race" = the old keeper race.
    SHOT_MODEL = "race"          # S1 tested: no gain vs HELIOS (see docs/strategies.md)
    SHOT_W = (2.255, -0.227, 0.323)     # intercept, per m of distance, per m of gap
    SLOW_SHOT = 2.0                      # below this speed only 8% went in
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
        self.split_opponents()
        b = wm.ball
        self.bx, self.by = b.position.x(), b.position.y()
        self.bvx, self.bvy = b.velocity.x(), b.velocity.y()
        self.offside_x = wm.offside_line_x
        self.their_line = wm.their_defense_line_x

    def split_opponents(self):
        """Their keeper and their field players as separate groups (shots)."""
        self.their_keeper = Group([o for o in self.opps.movers if o.goalie])
        self.their_field = Group([o for o in self.opps.movers if not o.goalie])

    # reach times

    def reach(self, X, Y, g, opp_side, ctrl=None):
        """Cycles for each player of group g to control a ball at (X, Y).
        X, Y: arrays of any shape S -> result shape S + (g.n,).
        Opponents get at most one turn (the adversary's best case)."""
        ph = self.phys
        dx = X[..., None] - g.ix
        dy = Y[..., None] - g.iy
        if ctrl is None and opp_side:
            in_box = (X > ph.pen_x) & (np.abs(Y) < ph.pen_half_w)
            ctrl = np.where(g.goalie & in_box[..., None],
                            ph.catchable, ph.kickable)
        elif ctrl is None:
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

    def first_reach(self, traj, g, opp_side, where=None, at_feet=None):
        """Earliest cycle any player of g controls the ball, per kick, and
        which player (index into g). (BIG, -1) when nobody can. `where`
        (K, T) limits it to the cycles the ball is in some region."""
        X, Y, t, last, kind = traj
        K = X.shape[0]
        if g.n == 0:
            return np.full(K, BIG), np.full(K, -1)
        R = self.reach(X, Y, g, opp_side)                       # (K, T, J)
        if at_feet is not None and opp_side and self.FEET_REACH == "all":
            # while the ball is still at our feet they only need tackle range
            R = np.where(at_feet[:, :, None],
                         np.minimum(R, self.reach(X, Y, g, True, self.phys.tackle_reach)), R)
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
        return -(self.W_TURN_BASE + self.W_TURN_PROG * (1.0 - prog) + self.W_TURN_THREAT * threat)

    # chance nodes: K kicks at once

    def child(self, x, y, t, receiver):
        """The state after a pass: `receiver` has the ball at (x, y), t
        cycles from now, and every opponent has spent those t cycles
        closing on it (the adversary's best case). Others stay put."""
        ph = self.phys
        c = object.__new__(type(self))
        c.phys, c.M0, c.keeper = self.phys, self.M0, self.keeper
        c.offside_x, c.their_line = self.offside_x, self.their_line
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
        c.split_opponents()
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
        X, Y, t, last, kind = traj
        at_feet = t[None, :] <= delay[:, None]          # wind-up cycles
        t_opp, j_opp = self.first_reach(traj, self.opps, True, at_feet=at_feet)
        t_us, j_us = self.first_reach(traj, receivers, False)
        k = np.arange(len(spd))
        ui, oi = np.minimum(t_us, last), np.minimum(t_opp, last)
        m0 = self.M0 + (self.OWN_THIRD_M if self.bx < -self.phys.half_len / 3.0 else 0.0)
        p = _sig((t_opp - t_us - m0 - self.M_T * np.minimum(t_us, last)) / self.S)
        lose = self.v_turn(X[k, oi], Y[k, oi])
        if self.KEEPER_LOSS and self.opps.n:
            # their keeper gets it: a free restart, never ~0 as v_turn says
            by_keeper = (j_opp >= 0) & self.opps.goalie[np.maximum(j_opp, 0)]
            lose = np.where(by_keeper, np.minimum(lose, -self.KEEPER_LOSS), lose)
        ev = p * self.v_own(X[k, ui], Y[k, ui]) + (1.0 - p) * lose

        goal = (kind == 1) & (last < t_us)
        if goal.any() and self.SHOT_MODEL == "empirical":
            t_field, _ = self.first_reach(traj, self.their_field, True, at_feet=at_feet)
            unblocked = _sig((t_field - last - self.M0 - self.M_T * last) / self.S)
            pg = unblocked * self.keeper_beaten(Y[k, last], spd)
        elif goal.any():
            t_field, _ = self.first_reach(traj, self.their_field, True, at_feet=at_feet)
            t_keep, _ = self.first_reach(traj, self.their_keeper, True)
            back = self.GK_BACK_DELAY if (self.their_keeper.n and
                                          self.phys.half_len - self.their_keeper.ix[0] > self.KEEPER_OUT) else 0
            t_keep = t_keep + self.GK_DELAY + back
            if self.their_keeper.n and (self.GK_DELAY or back):
                # the reaction delay only applies where the keeper has to
                # move: a ball through his catch area (plus a step) is saved
                # at once. vs Om all 4 saves were aimed within 0.3-3.7 m of
                # him, both goals 10-11 m away (delay alone rated them alike)
                near = np.hypot(X - self.their_keeper.ix[0], Y - self.their_keeper.iy[0]) \
                    <= self.phys.catchable + 1.0
                near &= t[None, :] <= last[:, None]
                t_near = np.where(near.any(axis=1), near.argmax(axis=1), BIG)
                t_keep = np.minimum(t_keep, t_near)
            t_stop = np.minimum(t_field, t_keep)
            pg = _sig((t_stop - last - self.M0 - self.M_T * last) / self.S)
        else:
            pg = _sig((t_opp - last - self.M0 - self.M_T * last) / self.S)
        ev = np.where(goal, pg * self.GOAL + (1.0 - pg) * lose, ev)
        out = (kind >= 2) & (last < np.minimum(t_us, t_opp))
        ev = np.where(out, np.where(kind == 3, -self.GOAL,
                                    self.v_turn(X[k, last], Y[k, last])), ev)
        if self.OWN_BOX_RISK:
            # league replay: a pass to our deep guard ran past him, our keeper
            # picked it up (back-pass) and the indirect free kick was scored.
            # A ball that ends up in our own box is never worth that risk.
            ph = self.phys
            ex, ey = X[k, ui], Y[k, ui]
            in_box = (ex < ph.our_pen_x) & (np.abs(ey) < ph.pen_half_w)
            if self.OWN_BOX_PATH:
                # traces: every back-pass came from a pass the model was sure
                # of (p = 1.0) that ran past its receiver to our keeper, so
                # judge the whole path, not just the expected receive point
                tt = np.arange(X.shape[1])[None, :]
                on_path = (tt <= last[:, None]) & (X < ph.our_pen_x) & (np.abs(Y) < ph.pen_half_w)
                in_box = in_box | on_path.any(axis=1)
            started_out = not (self.bx < ph.our_pen_x and abs(self.by) < ph.pen_half_w)
            if started_out:
                ev = np.where(in_box, ev - self.OWN_BOX_RISK, ev)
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

    def keeper_beaten(self, y_cross, spd):
        """S1: chance a shot from the ball's position crossing the goal line
        at y_cross gets past their keeper (fitted on shots vs HELIOS)."""
        p = self.shot_chance(self.bx, self.by, y_cross)
        return np.where(spd < self.SLOW_SHOT, 0.15 * p, p)

    def shot_chance(self, ox, oy, y_cross):
        """S1 keeper model for a hard shot from (ox, oy) crossing at y_cross."""
        ph = self.phys
        d = np.hypot(ph.half_len - ox, oy)
        k = self.their_keeper
        gap = np.abs(y_cross - k.iy[0]) if k.n else np.full_like(np.asarray(y_cross, float), 10.0)
        a, b, c = self.SHOT_W
        return _sig(a + b * d + c * gap)

    def best_shot_from(self, ox, oy):
        """S2: chance of scoring from spots (ox, oy), shooting at the corner
        away from the keeper."""
        g = self.phys.goal_half - 0.7
        ky = self.their_keeper.iy[0] if self.their_keeper.n else 0.0
        return self.shot_chance(ox, oy, np.where(ky < 0.0, g, -g))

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


def _permutations(n, k):
    """All ordered choices of k distinct indices out of range(n)."""
    if k == 0:
        yield ()
        return
    for i in range(n):
        for rest in _permutations(n, k - 1):
            if i not in rest:
                yield (i,) + rest


class Agent1(StarterAgent):
    """Expectimax on the ball, deterministic roles off it."""

    MATCH_CYCLES = 1500
    DRIBBLE_SPEED = 0.75        # m/cycle with the ball at our feet (S20: 0.48/0.60 tested, no gain)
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

    # attacking strategies (docs/strategies.md); each can be switched off
    BOX_RUNS = True             # S2: supporters take scoring positions
    BOX_PASSES = True           # S3: pass options to the scoring spots
    DRIBBLE_PLY2 = False        # S4: score dribbles by the shot they lead to
    ATTACK_X = 5.0              # S2/S3 start once the ball is past this x
    PUSH_UP = 14.0              # S5: metres the supporters' anchor moves up in possession
    CLOSE_DOWN = 0.0            # S7: within this distance of our goal, block 2 m from the ball
    SAFE_DRIBBLE_P = 0.0        # S8: outside their final third, no dribble below this p
    REST_DEFENCE = False        # S10: the deepest supporter doesn't push up
    BOX_GUARDS = 1              # S11: field players holding zones in front of our goal
    GUARD_X = 20.0              # S11: while the ball is short of this x (our frame)
    MARK_TIGHT = False          # S12: danger-zone threats first, 1 m marking, no far blocker
    LANE_DENY = False           # S13: markers stand in the ball->man passing lane
    DRIBBLE_MARGIN = 1.5        # S14: cycles a dribble must win its race by
    COUNTER_PRESS = 0           # S15: cycles after losing the ball in their half that a 2nd player presses
    HIGH_LINE = 0.0             # S16: defenders hold a line this far from our goal (offside trap)
    SEARCH_DEPTH = 2            # S17: plies of passes searched (3 = pass -> pass -> shot)
    DEPTH3_K = 4                # S17: passes expanded at the third ply, per second-ply node
    WIDTH = 1.3                 # S18: in possession, supporters' anchors spread by this factor
    WIDE_PASSES = False         # S19: pass options into the wide channels near their byline
    DEFEND_SPRINT = True        # S21: defenders run back at full power with the ball in our half
    THROUGH_BALLS = True        # S22: passes into the space behind a high defensive line
    CUTBACK_BLOCK = True        # S23: near our byline, block the pass back to the penalty spot
    COMPACT_ATT = 0.0           # S25 (rejected, rounds 20+22): in possession, supporters' anchors within this x of the ball
    CUTBACK_RUN = False         # S42: ball wide in their third: runners sprint to the central cut-back spots
    DEEP_THROUGH = False        # S41: their line high (< x 10): through balls 5-22 m behind it from anywhere
    QUICK_KICK = False          # S40: an opponent within 2.5 m of the ball: one-touch kicks only (no wind-up)
    HIGH_SAFETY = False         # S37: attacking in their half, the safety stays within SAFETY_GAP of the ball
    SAFETY_GAP = 25.0
    MAN_MARK = False            # S38: ball > MAN_MARK_DIST from our goal: every non-carrier opponent marked, no guard/blocker
    MAN_MARK_DIST = 30.0
    ROLE_STAMINA = True         # S34 (kept: head to head +0.78, vs HELIOS -1.00 vs -1.22): defenders keep a smaller reserve
    STAMINA_RESERVE_DEF = 3000.0
    ATTACK_BURST = False        # S35: in their half, the box runners sprint (spend the attackers' reserve)
    BOX_SPACE = False           # S36: box runners prefer scoring spots with no opponent standing on them
    BOX_PANIC = False           # S33: within 20 m of our goal and an opponent in tackle range: no hold/dribble
    DUEL_SPRINT = False         # S32: close loose-ball races: sprint through the meeting point, no easing off
    STAMINA_RESERVE = 5000.0    # S31 (adopted 28 Oct): below this stamina, off-ball runs jog unless the ball is near our goal
    STAMINA_FLOOR = 2900.0      # S31: never sprint below this (effort/recovery decay under 2400)
    LEAD_PASSES = False         # S29: in their half, passes 7 and 12 m ahead of each receiver, toward goal
    ANTICIPATE = False          # S28: defend from where the opponent will receive the ball, not where it is
    CHANNEL_RUN = False         # S27: building from our half, the most advanced wide supporter runs the wing channel
    COMPACT_DEF = 0.0           # S25 (rejected, rounds 20+22): defending outside our third, nobody but the guard deeper than ball x - this
    DRIBBLE_LOSS_AT = "end"     # S6: where a failed dribble is charged: "end" or "start"

    # --- VARIANT CONFIG (tools/make_submissions.py rewrites this block) ---
    VARIANT = "balanced"
    DEFENSE = "midblock"        # D3: "midblock" or "press"
    SUPPORT = "home"            # D8: "home" (ring round the slot) or "dynamic"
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
        shot_range = q["SHOT_RANGE"]
        keeper = [o for o in m.opps.movers if o.goalie]
        if m.GK_BACK_DELAY and keeper and ph.half_len - keeper[0].ix > m.KEEPER_OUT:
            shot_range = max(shot_range, 45.0)      # S24: long shot past an advanced keeper
        if q["SHOT_N"] and math.hypot(ph.half_len - m.bx, m.by) < shot_range:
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

        # S29: into a runner's path. Our final balls into HELIOS's box scored
        # 12% when the receiver stood still (to feet) and 73% when he ran
        # 8-15 m onto it; the rings round a receiver are only 3.5 m
        if self.LEAD_PASSES:
            for t in receivers:
                if t.x < 0.0:
                    continue
                gx, gy = ph.half_len - 6.0, 0.3 * t.y
                d = math.hypot(gx - t.x, gy - t.y)
                if d < 4.0:
                    continue
                for lead in (7.0, 12.0):
                    k = min(lead, d) / d
                    tx, ty = t.x + (gx - t.x) * k, t.y + (gy - t.y) * k
                    dist = math.hypot(tx - m.bx, ty - m.by)
                    if dist < 5.0:
                        continue
                    ang = math.degrees(math.atan2(ty - m.by, tx - m.bx))
                    one = one_touch(ang)
                    for spd in (ph.ball_speed_max,
                                min(ph.ball_speed_max, max(1.2, (dist + 3.0) * (1.0 - ph.ball_decay)))):
                        out.append(("pass", Vector2D(tx, ty), spd, ang, 0 if spd <= one else 2))

        # S3: balls into the scoring spots (cut-backs, through balls); the
        # race decides which teammate, if any, gets there first
        if self.BOX_PASSES and m.bx > self.ATTACK_X:
            line = max(m.offside_x, m.bx, 0.0)
            for tx, ty in self.scoring_spots(m, line):
                dist = math.hypot(tx - m.bx, ty - m.by)
                if dist < 4.0:
                    continue
                ang = math.degrees(math.atan2(ty - m.by, tx - m.bx))
                one = one_touch(ang)
                for spd in (ph.ball_speed_max,
                            min(ph.ball_speed_max, max(1.2, (dist + 3.0) * (1.0 - ph.ball_decay)))):
                    out.append(("pass", Vector2D(tx, ty), spd, ang, 0 if spd <= one else 2))

        # S22: through balls. The best league teams defend high (their deepest
        # outfield player ~10-14 m into their half); a ball into the space
        # behind the line for a runner who is onside now is how ABHINAV scored
        # against Devansh. The race decides whether our runner gets there.
        deep = self.DEEP_THROUGH and m.offside_x < 10.0
        if self.THROUGH_BALLS and (m.bx > -10.0 or deep) and m.offside_x < ph.half_len - 12.0:
            # S41: vs ABHINAV's press (3.35 of 4 outfielders in our half, their
            # last man at x -1.6 when we had it deep) the space is behind them,
            # and these balls were never generated from our own half
            for depth in ((5.0, 10.0, 15.0, 22.0) if deep else (5.0, 10.0)):
                tx = min(m.offside_x + depth, ph.half_len - 6.0)
                for ty in (-10.0, 0.0, 10.0):
                    dist = math.hypot(tx - m.bx, ty - m.by)
                    if dist < 8.0:
                        continue
                    ang = math.degrees(math.atan2(ty - m.by, tx - m.bx))
                    one = one_touch(ang)
                    for spd in (ph.ball_speed_max,
                                min(ph.ball_speed_max, max(1.2, (dist + 2.0) * (1.0 - ph.ball_decay)))):
                        out.append(("pass", Vector2D(tx, ty), spd, ang, 0 if spd <= one else 2))

        # S19: go round the outside: balls into the wide channels near their
        # byline, from where a cut-back (S3) is on
        if self.WIDE_PASSES and m.bx > self.ATTACK_X:
            line = max(m.offside_x, m.bx, 0.0)
            for ty in (-24.0, 24.0):
                tx = min(ph.half_len - 6.0, line - 0.5)
                dist = math.hypot(tx - m.bx, ty - m.by)
                if dist < 5.0:
                    continue
                ang = math.degrees(math.atan2(ty - m.by, tx - m.bx))
                one = one_touch(ang)
                for spd in (ph.ball_speed_max,
                            min(ph.ball_speed_max, max(1.2, (dist + 3.0) * (1.0 - ph.ball_decay)))):
                    out.append(("pass", Vector2D(tx, ty), spd, ang, 0 if spd <= one else 2))

        # long balls up the field (a clearance that was planned)
        for ang in q["LONG_ANGLES"]:
            target = Vector2D(m.bx + 40.0 * math.cos(math.radians(ang)),
                              m.by + 40.0 * math.sin(math.radians(ang)))
            delay = 0 if one_touch(ang) >= ph.ball_speed_max - 0.2 else 2
            out.append(("long", target, ph.ball_speed_max, ang, delay))
        return out

    def scoring_spots(self, m, line):
        """S2/S3: the classic finishing positions (penalty spot, near and far
        post, edge of the box), pulled back onside."""
        hl = m.phys.half_len
        spots = [(hl - 11.0, 0.0), (hl - 7.0, 5.0), (hl - 7.0, -5.0),
                 (hl - 5.0, 8.0), (hl - 5.0, -8.0), (hl - 16.0, 4.0), (hl - 16.0, -4.0)]
        return [(min(x, line - 0.5), y) for x, y in spots]

    def shot_targets(self, m, n):
        """n points across the goal mouth; n = 1 is the single point
        furthest from their goalie (the widest gap)."""
        ph = m.phys
        g = ph.goal_half - 0.7
        keeper = [o for o in m.opps.movers if o.goalie]
        ky = keeper[0].iy if keeper else 0.0
        far = g if ky < 0.0 else -g              # the corner away from the keeper
        if n > 1:
            return [-g + 2.0 * g * i / (n - 1) for i in range(n)] + [far]
        return [far]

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
            ctrl = ph.tackle_reach if m.FEET_REACH in ("dribble", "all") else None
            t_opp = m.reach(px, py, m.opps, True, ctrl).min(axis=-1)
        else:
            t_opp = np.full(px.shape, BIG)
        p = _sig(((t_opp - t_me).min(axis=1) - self.DRIBBLE_MARGIN) / m.S)
        ex, ey = px[:, -1], py[:, -1]
        if self.DRIBBLE_LOSS_AT == "start":
            # S6: a dribble is lost where they close it down - near its start
            lx, ly = px[:, 0], py[:, 0]
        else:
            lx, ly = ex, ey
        ev = p * m.v_own(ex, ey) + (1.0 - p) * m.v_turn(lx, ly)
        if self.SAFE_DRIBBLE_P:
            # S8: where a lost ball leads to their counter, don't gamble
            risky = (p < self.SAFE_DRIBBLE_P) & (ex < ph.half_len / 3.0)
            ev = np.where(risky, -np.inf, ev)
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
        if self.QUICK_KICK and cands and m.opps.n and \
                float(np.hypot(m.opps.ix - m.bx, m.opps.iy - m.by).min()) < 2.5:
            # S40 (user, vs vedant F380-400): with their #4 0.9 m away our #3
            # took a set-up touch for a 3-touch shot; their tackle met the
            # kick and it flew wide, the far half of the goal empty. The race
            # ignores tackles during a wind-up (D9), so under pressure kick
            # first time.
            quick = [c for c in cands if c[4] == 0]
            if quick:
                cands = quick
        if not cands:
            return cands, None, recv
        res = m.eval_kicks(np.array([c[2] for c in cands]),
                           np.array([c[3] for c in cands]),
                           np.array([c[4] for c in cands]) + extra_delay, recv)
        return cands, res, recv

    def best_followup(self, m, kr, depth=1, out_of_time=None):
        """A deeper max node: the receiver's best action in the predicted
        state m (a kick, a dribble, or keeping it). With depth > 1 its best
        passes are expanded once more (S17), while time allows."""
        best = float(m.v_own(np.array([m.bx]), np.array([m.by]))[0]) \
            - self.HOLD_PENALTY
        cands, res, recv = self.kick_options(m, kr, self.CONTROL_DELAY)
        if cands:
            ev, p, j, aux = res
            if depth > 1 and out_of_time is not None:
                ev = ev.copy()
                is_pass = aux["pass"]
                for i in np.argsort(-np.where(is_pass, ev, -np.inf))[:self.DEPTH3_K]:
                    if not is_pass[i] or out_of_time():
                        break
                    child = m.child(float(aux["ux"][i]), float(aux["uy"][i]),
                                    int(aux["t"][i]), recv.movers[int(j[i])])
                    deeper = self.best_followup(child, kr, depth - 1, out_of_time)
                    ev[i] = p[i] * self.GAMMA * deeper + (1.0 - p[i]) * aux["lose"][i]
            best = max(best, float(ev.max()))
        return max(best, float(self.eval_dribbles(m, self.dribble_angles(m))[0].max()))

    def on_ball(self, agent) -> None:
        m = self.model(agent)
        start = agent.budget.remaining_ms
        allow = self.allowance_ms(agent, self.ON_BALL_SHARE)
        kr = agent.wm.self.kick_rate
        options = []          # (ev, action tuple)
        shot_info = {}        # best shot considered (diagnostics)

        # hold: a ply like any other - one cycle on, the opponents are a
        # cycle closer, and we pick the best follow-up from there
        bx, by = np.array([m.bx]), np.array([m.by])
        ctrl = m.phys.tackle_reach if m.FEET_REACH == "all" else None
        t_opp = m.reach(bx, by, m.opps, True, ctrl).min() if m.opps.n else BIG
        p_keep = float(_sig((t_opp - 2.0) / m.S))
        later = self.best_followup(m.child(m.bx, m.by, 1, m.me), kr)
        ev_hold = (p_keep * (self.GAMMA * later - self.HOLD_PENALTY)
                   + (1.0 - p_keep) * float(m.v_turn(bx, by)[0]))
        options.append((ev_hold, ("hold",), p_keep))

        # dribbles: a forward fan
        ev, p, ex, ey = self.eval_dribbles(m, self.dribble_angles(m))
        if self.DRIBBLE_PLY2:
            # S4: a dribble that ends in shooting range is worth the shot it
            # sets up (ply 2 from the end point, a few cycles later)
            for j in np.argsort(-ev)[:3]:
                if not np.isfinite(ev[j]) or ex[j] < self.ATTACK_X:
                    continue
                t = int(math.ceil(math.hypot(ex[j] - m.bx, ey[j] - m.by) / self.DRIBBLE_SPEED))
                later = self.best_followup(m.child(float(ex[j]), float(ey[j]), t, m.me), kr)
                ev[j] = p[j] * self.GAMMA * later + (1.0 - p[j]) * float(m.v_turn(ex[j:j + 1], ey[j:j + 1])[0])
        i = int(ev.argmax())
        options.append((float(ev[i]), ("dribble", Vector2D(float(ex[i]), float(ey[i]))),
                        float(p[i])))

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

            def out_of_time():
                return (start - agent.budget.remaining_ms > allow
                        or agent.budget.decision_remaining_ms < self.WALL_RESERVE_MS)
            for i in np.argsort(-np.where(is_pass, ev, -np.inf))[:k2]:
                if not is_pass[i] or out_of_time():
                    break
                child = m.child(float(aux["ux"][i]), float(aux["uy"][i]),
                                int(aux["t"][i]), recv.movers[int(j[i])])
                v2 = self.GAMMA * self.best_followup(child, kr, self.SEARCH_DEPTH - 1, out_of_time)
                ev[i] = p[i] * v2 + (1.0 - p[i]) * aux["lose"][i]
                n2 += 1
            i = int(ev.argmax())
            options.append((float(ev[i]), cands[i], float(p[i])))
            shots = [k for k, c in enumerate(cands) if c[0].startswith("shot")]
            if shots:
                k = max(shots, key=lambda k: ev[k])
                shot_info = dict(shot_ev=round(float(ev[k]), 3), shot_p=round(float(p[k]), 3))

        if self.BOX_PANIC and options and m.opps.n:
            # S33: near our goal with an opponent in tackle range, holding or
            # dribbling loses it where it costs a goal (league: our #3 held in
            # our box with ABHINAV's man 0.9 m away -> goal 8 cycles later;
            # 17 HELIOS goals began with a loss in our box). Kick it.
            near = float(np.hypot(m.opps.x - m.bx, m.opps.y - m.by).min())
            if near < m.phys.tackle_reach and math.hypot(m.bx + m.phys.half_len, m.by) < 20.0:
                kicks = [o for o in options if o[1][0] not in ("hold", "dribble")]
                if not kicks:
                    note(agent, "panic_clear", opp=round(near, 2))
                    Action.clear(agent)
                    return
                options = kicks
        best = max(options, key=lambda o: o[0])
        self.execute(agent, m, best[1])
        note(agent, best[1][0], ev=round(best[0], 3), p=round(best[2], 3), n=len(cands), d2=n2,
             **shot_info,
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
        # Piazza @32: when kick() can't meet accept_late it returns false and the
        # proxy runs the next action, so a clear() here booted the ball away
        # (seen in league replays). Keep the ball instead; clear only last.
        if kind != "hold":
            Action.hold(agent)
        Action.clear(agent)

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
            rel, ev = self.tackle_direction(agent, m)
            Action.tackle(agent, rel, False)
            note(agent, "tackle", p=round(wm.self.tackle_probability, 2),
                 dir=round(rel), ev=round(ev, 3))
            Action.intercept(agent)
            return

        if not wm.kickable_teammate_existance and chaser == me:
            note(agent, "chase", t=ours[me], opp=t_opp)
            if (self.DUEL_SPRINT and not wm.kickable_opponent_existance
                    and abs(t_opp - ours[me]) <= 2 and wm.self.stamina > self.STAMINA_FLOOR):
                # S32: in loose-ball duels our chaser eased off on the way in
                # (0.90 -> 0.59 m/cycle over the last 4 cycles vs ABHINAV; we
                # won 20% of 153 duels vs HELIOS/press): body_intercept plans to
                # arrive just in time. Run flat out at a point 2 m past the
                # meeting point so there is no braking before the ball.
                X, Y, _, last, _ = traj
                i = int(min(ours[me], last[0]))
                px, py = float(X[0, i]), float(Y[0, i])
                dx, dy = px - m.me.x, py - m.me.y
                d = math.hypot(dx, dy)
                if d > 1.5:
                    Action.go_to_point(agent, Vector2D(px + 2.0 * dx / d, py + 2.0 * dy / d),
                                       max_dash_power=100.0, distance_threshold=0.5)
                    Action.intercept(agent)
                    return
            Action.intercept(agent)
            return

        attacking = wm.kickable_teammate_existance or ours[chaser] < t_opp
        if attacking:
            self.last_attack = wm.cycle
        if (self.COUNTER_PRESS and not attacking and m.bx > 0.0
                and wm.cycle - getattr(self, "last_attack", -999) <= self.COUNTER_PRESS
                and len(order) > 1 and order[1] == me):
            # S15: just lost it in their half: a second player presses at once,
            # before they organise (35% of our goals start from high wins)
            X, Y, _, last, _ = traj
            i = int(min(t_opp, last[0]))
            note(agent, "counterpress")
            Action.go_to_point(agent, Vector2D(float(X[0, i]), float(Y[0, i])), max_dash_power=100.0)
            Action.intercept(agent)
            return
        if attacking and self.BOX_RUNS and m.bx > self.ATTACK_X:
            target, role = self.box_spot(agent, m, ours, chaser, traj)
            note(agent, role)
        elif attacking and self.SUPPORT == "dynamic":
            target, role = self.dynamic_support(agent, m, ours, chaser, traj)
            note(agent, role)
        elif attacking:
            target, role = self.support_spot(agent, m), "support"
            note(agent, role)
        elif self.DEFENSE == "press":
            target, role = self.press_spot(agent, m, order, t_opp, traj)
            note(agent, role)
        else:
            if self.ANTICIPATE and t_opp < BIG:
                # S28: HELIOS converted 14% of attacks into our box when our
                # nearest man was within 1.5 m of the receiver as he got the
                # ball, 55% from 3 m+; marking at the moment of the pass made
                # no difference. Our shape followed the ball in flight, so
                # it arrived late: take positions from the reception point.
                X, Y, _, last, _ = traj
                i = int(min(t_opp, last[0]))
                m.bx, m.by = float(X[0, i]), float(Y[0, i])
            target, role = self.midblock_spot(agent, m, chaser)
            if self.COMPACT_DEF and role != "guard" and m.bx > -m.phys.half_len / 3.0:
                # S25: the top student teams defend as a block 11-13 m long that
                # steps up with the ball (deepest man ~ -6 with the ball in
                # midfield; ours sat at -24) and win it back there
                floor = m.bx - self.COMPACT_DEF
                if target.x() < floor:
                    target = Vector2D(floor, target.y())
                    role += "+compact"
            if self.HIGH_LINE:
                # S16: offside trap. HELIOS scores with passes to runners
                # behind our defenders; holding the line (never deeper than
                # the ball allows) leaves those runners offside.
                floor = min(-m.phys.half_len + self.HIGH_LINE, m.bx - 1.0)
                if target.x() < floor:
                    target = Vector2D(floor, target.y())
                    role += "+line"
            note(agent, role)
        power = self.dash_power(agent)
        if self.DEFEND_SPRINT and not attacking and m.bx < 0.0:
            # S21: replays showed the box guard a median 25 m from goal when
            # their attack arrived (in position 33% of the time), jogging back
            # at stamina-saving pace; a goal costs more than tired legs
            power = 100.0
        if self.STAMINA_RESERVE:
            # S31: league replays: our field players spent 18-32% of matches
            # at the stamina floor (HELIOS 0.1%, ABHINAV 1.7%), one ending at
            # effort 0.6 / recovery 0.56, and could not sprint when their
            # cut-backs came. A jog at ~stamina_inc_max holds stamina; the
            # sprint is saved for a ball near our goal.
            st = wm.self.stamina
            urgent = not attacking and math.hypot(m.bx + m.phys.half_len, m.by) < 30.0
            reserve = self.STAMINA_RESERVE
            if self.ROLE_STAMINA and me in (2, 3):
                # S34 (user): defenders need no reserve for a late burst at goal
                reserve = self.STAMINA_RESERVE_DEF
            if self.CUTBACK_RUN and attacking and role == "box" and abs(m.by) > 14.0 and m.bx > 18.0:
                urgent = True       # S42: arrive in time for the cut-back
                power = 100.0
            if self.ATTACK_BURST and attacking and m.bx > 10.0 and role == "box":
                # S35 (user): the attackers' saved energy is for this: a
                # sprint into the box when we are attacking
                urgent = True
                power = 100.0
            if st < self.STAMINA_FLOOR:
                power = min(power, 40.0)
            elif st < reserve and not urgent:
                power = min(power, 45.0)
        Action.go_to_point(agent, target, max_dash_power=power)
        Action.go_to_point(agent, Tools.home_position(agent))

    def tackle_direction(self, agent, m):
        """Where to knock the ball: the direction (within +-90 of our body,
        so at least half force) whose race we are likeliest to win, scored
        like any kick (D7). The tackler counts as a receiver too."""
        sp = agent.server_params
        body = agent.wm.self.body_direction
        rel = np.arange(-90.0, 91.0, 15.0)
        force = 1.0 - np.abs(rel) / 180.0           # half force at +-90
        spd = np.minimum(m.phys.ball_speed_max,
                         sp.max_tackle_power * sp.tackle_power_rate * force)
        recv = Group([m.me] + m.field_mates)
        ev, _, _, _ = m.eval_kicks(spd, body + rel, np.zeros(len(rel), int), recv)
        i = int(ev.argmax())
        return float(rel[i]), float(ev[i])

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
        deepest = min([m.me] + m.field_mates, key=lambda p: (p.x, p.unum))
        if self.CHANNEL_RUN and m.bx < 0.0:
            # S27: 9 of our 28 goals vs HELIOS came from one kick-off move: a
            # long ball from deep into the wing channel behind their pressing
            # midfield (#3 at about (+24, -22)), then inside. Keep a runner
            # there whenever we build from our half. Everyone picks the same
            # runner: the supporter furthest up and out, not the man on the ball.
            everyone = [m.me] + m.field_mates
            holder = min(everyone, key=lambda p: (math.hypot(p.x - m.bx, p.y - m.by), p.unum))
            others = [p for p in everyone if p.unum != holder.unum]
            if others:
                runner = max(others, key=lambda p: (p.x + 0.5 * abs(p.y), -p.unum))
                if runner.unum == m.me.unum:
                    side = 1.0 if runner.y >= 0.0 else -1.0
                    return Vector2D(min(line - 1.0, m.bx + 30.0), side * 22.0)
        if self.REST_DEFENCE and deepest.unum == m.me.unum:
            # S10: someone stays behind the attack, against counters
            return home
        if self.PUSH_UP:
            # S5: in possession the whole shape steps up (staying onside), so
            # there are forward passing options instead of sideways ones
            home = Vector2D(min(home.x() + self.PUSH_UP, max(line, m.bx) - 1.0), home.y())
        if self.COMPACT_ATT:
            # S25: top teams keep a 13-16 m long group round the ball in
            # possession (ours spread 21-30 m), so short passes stay open
            home = Vector2D(max(m.bx - self.COMPACT_ATT, min(m.bx + self.COMPACT_ATT, home.x())), home.y())
        if self.WIDTH != 1.0:
            # S18: stretch a compact defence by spreading our shape wide
            home = Vector2D(home.x(), max(-ph.half_wid + 3.0, min(ph.half_wid - 3.0, home.y() * self.WIDTH)))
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

    def dynamic_support(self, agent, m, ours, chaser, traj):
        """D8 support: every process scores the same ball-relative spots
        (passing angles round where we will have the ball, runs onto their
        last line) and assigns them greedily, so the choices agree without
        talking. The supporter deepest in our half stays home as the safety
        against counters."""
        ph = m.phys
        me = agent.wm.self.uniform_number
        home = Tools.home_position(agent)
        everyone = [m.me] + m.field_mates
        holder = min(everyone, key=lambda p: (math.hypot(p.x - m.bx, p.y - m.by), p.unum)) \
            if agent.wm.kickable_teammate_existance else \
            next(p for p in everyone if p.unum == chaser)
        X, Y, _, last, _ = traj
        i = int(min(ours.get(holder.unum, 0), last[0]))
        rx, ry = float(X[0, i]), float(Y[0, i])         # where we will have it
        players = sorted((p for p in everyone if p.unum != holder.unum), key=lambda p: p.unum)
        if not players:
            return home, "support"
        safety = min(players, key=lambda p: (p.x, p.unum))
        if safety.unum == me:
            return home, "safety"
        runners = [p for p in players if p.unum != safety.unum]

        line = max(m.offside_x, rx, 0.0)
        cx, cy = [], []
        for d in (10.0, 18.0):
            for a in (-60.0, -30.0, 0.0, 30.0, 60.0):
                cx.append(rx + d * math.cos(math.radians(a)))
                cy.append(ry + d * math.sin(math.radians(a)))
        if line - rx > 5.0:                              # runs in behind
            for y in (-20.0, -8.0, 8.0, 20.0):
                cx.append(line - 1.0)
                cy.append(y)
        sx, sy = np.array(cx), np.array(cy)
        ok = ((np.abs(sx) < ph.half_len - 2.0) & (np.abs(sy) < ph.half_wid - 2.0)
              & ((sx < line - 0.5) | (sx < 0.0)))
        if not ok.any():
            return home, "support"
        sx, sy = sx[ok], sy[ok]
        if m.opps.n:
            lane = _sig(m.lane_margin(np.full_like(sx, rx), np.full_like(sy, ry), sx, sy).min(axis=-1))
        else:
            lane = np.ones_like(sx)
        score = m.v_own(sx, sy) * lane
        free = np.ones(len(sx), bool)
        left = list(runners)
        while left and free.any():
            best = None
            for p in left:
                util = np.where(free, score - 0.015 * np.hypot(sx - p.x, sy - p.y), -np.inf)
                j = int(util.argmax())
                if best is None or util[j] > best[0] + 1e-12:
                    best = (util[j], p, j)
            _, p, j = best
            if p.unum == me:
                return Vector2D(float(sx[j]), float(sy[j])), "run" if sx[j] >= line - 1.5 else "support"
            left.remove(p)
            free &= np.hypot(sx - sx[j], sy - sy[j]) > 7.0
        return home, "support"

    def box_spot(self, agent, m, ours, chaser, traj):
        """S2: with the ball in their half, the supporters fill the scoring
        spots that are both dangerous (S1 shot chance) and reachable by a
        pass, assigned greedily so every process agrees; the deepest
        supporter stays home as the safety."""
        me = agent.wm.self.uniform_number
        home = Tools.home_position(agent)
        everyone = [m.me] + m.field_mates
        holder = min(everyone, key=lambda p: (math.hypot(p.x - m.bx, p.y - m.by), p.unum)) \
            if agent.wm.kickable_teammate_existance else \
            next(p for p in everyone if p.unum == chaser)
        X, Y, _, last, _ = traj
        i = int(min(ours.get(holder.unum, 0), last[0]))
        rx, ry = float(X[0, i]), float(Y[0, i])
        players = sorted((p for p in everyone if p.unum != holder.unum), key=lambda p: p.unum)
        if not players:
            return home, "support"
        safety = min(players, key=lambda p: (p.x, p.unum))
        if safety.unum == me:
            if self.HIGH_SAFETY:
                # S37 (user, league replay vs vedant): attacking at ball x ~31
                # our #2 stood at -13..-23, so they outnumbered us near the
                # ball (3.4 vs 2.9). Stay within SAFETY_GAP of the ball.
                return Vector2D(max(home.x(), m.bx - self.SAFETY_GAP), home.y()), "safety"
            return home, "safety"
        line = max(m.offside_x, rx, 0.0)
        spots = self.scoring_spots(m, line)
        sx = np.array([x for x, _ in spots])
        sy = np.array([y for _, y in spots])
        lane = _sig(m.lane_margin(np.full_like(sx, rx), np.full_like(sy, ry), sx, sy).min(axis=-1)) \
            if m.opps.n else np.ones_like(sx)
        score = m.best_shot_from(sx, sy) * lane
        if self.CUTBACK_RUN and abs(m.by) > 14.0 and m.bx > 18.0:
            # S42: 16 of 26 goals by the strong league teams came from a ball
            # from wide to a central attacker 10-16 m out; we moved the ball
            # from wide into the middle 5% of the time (garv 19%)
            score = score * (1.0 + np.clip(1.0 - np.abs(sy) / 8.0, 0.0, 1.0))
        if self.BOX_SPACE and m.their_field.n:
            # S36 (user, league replays): attackers get pinned by markers;
            # rotate to the spots nobody is standing on
            d_opp = np.hypot(sx[:, None] - m.their_field.x[None, :],
                             sy[:, None] - m.their_field.y[None, :]).min(axis=1)
            score = score * np.clip((d_opp - 1.0) / 4.0, 0.2, 1.0)
        free = np.ones(len(sx), bool)
        left = [p for p in players if p.unum != safety.unum]
        while left and free.any():
            best = None
            for p in left:
                util = np.where(free, score - 0.01 * np.hypot(sx - p.x, sy - p.y), -np.inf)
                j = int(util.argmax())
                if best is None or util[j] > best[0] + 1e-12:
                    best = (util[j], p, j)
            _, p, j = best
            if p.unum == me:
                return Vector2D(float(sx[j]), float(sy[j])), "box"
            left.remove(p)
            free &= np.hypot(sx - sx[j], sy - sy[j]) > 4.0
        return home, "support"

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
        if self.MAN_MARK and math.hypot(m.bx - gx, m.by) > self.MAN_MARK_DIST:
            # S38 (user, league replay vs vedant): with a chaser, a guard and a
            # blocker, one marker was left for three receivers and the pass
            # went to a free man. Away from our goal, mark every non-carrier
            # (one-to-one, the assignment with the least total running, which
            # every process computes alike), ball-side and goal-side of him.
            field = [o for o in m.opps.movers if not o.goalie]
            if field:
                carrier = min(field, key=lambda o: (math.hypot(o.x - m.bx, o.y - m.by), o.unum))
                targets = sorted((o for o in field if o.unum != carrier.unum), key=lambda o: o.unum)
                k = min(len(others), len(targets))
                best = None
                for perm in _permutations(len(targets), k):
                    cost = sum(math.hypot(others[i].x - targets[j].x, others[i].y - targets[j].y)
                               for i, j in enumerate(perm))
                    if best is None or cost < best[0] - 1e-9:
                        best = (cost, perm)
                for i, j in enumerate(best[1] if best else ()):
                    if others[i].unum == me:
                        o = targets[j]
                        ux, uy = m.bx - o.x, m.by - o.y
                        vx, vy = gx - o.x, -o.y
                        nu, nv = max(math.hypot(ux, uy), 1e-6), max(math.hypot(vx, vy), 1e-6)
                        dx, dy = ux / nu + vx / nv, uy / nu + vy / nv
                        n = max(math.hypot(dx, dy), 1e-6)
                        return Vector2D(o.x + 1.8 * dx / n, o.y + 1.8 * dy / n), "manmark"
        if self.BOX_GUARDS and m.bx < self.GUARD_X:
            # S11: HELIOS scores from long passes into our box, which our
            # players had left empty (no one within 18 m of goal at 50% of
            # their goals). Guards hold zones 10 m out, either side of the
            # line to the ball, assigned greedily (every process agrees).
            lean = max(-6.0, min(6.0, 0.25 * m.by))
            zones = [(gx + 10.0, lean - 4.0), (gx + 10.0, lean + 4.0)] if self.BOX_GUARDS > 1 \
                else [(gx + 10.0, lean)]
            free = list(others)
            for zx, zy in zones:
                if not free:
                    break
                g = min(free, key=lambda p: (math.hypot(p.x - zx, p.y - zy), p.unum))
                free.remove(g)
                if g.unum == me:
                    return Vector2D(zx, zy), "guard"
            others = free
            if not others:
                return Tools.home_position(agent), "shape"
        to_gx, to_gy = gx - m.bx, -m.by
        L = math.hypot(to_gx, to_gy)
        if L < self.CLOSE_DOWN:
            # S7: near our goal, block right in front of the ball: from 2 m a
            # body covers most of the goal mouth, from 8 m only its middle
            k = min(2.0, 0.5 * L) / max(L, 1e-6)
        else:
            k = min(8.0, 0.4 * L) / max(L, 1e-6)
        bpx, bpy = m.bx + to_gx * k, m.by + to_gy * k
        if self.CUTBACK_BLOCK and abs(m.by) > 12.0 and m.bx < gx + 25.0:
            # S23: ABHINAV scores by carrying to our byline and cutting the
            # ball back to a runner near the penalty spot; block that lane
            spot_x, spot_y = gx + 9.0, 0.15 * m.by
            vx, vy = spot_x - m.bx, spot_y - m.by
            n = max(math.hypot(vx, vy), 1e-6)
            bpx, bpy = m.bx + vx / n * 3.0, m.by + vy / n * 3.0
        if self.MARK_TIGHT:
            # S12: their goals come from receivers near our goal; mark those
            # first, and don't spend a player blocking a lane 30 m+ from goal
            threats.sort(key=lambda o: (math.hypot(o.x - gx, o.y) > 30.0,
                                        math.hypot(o.x - gx, o.y), o.unum))
            blocker = None if L > 30.0 else \
                min(others, key=lambda p: (math.hypot(p.x - bpx, p.y - bpy), p.unum))
        else:
            blocker = min(others, key=lambda p: (math.hypot(p.x - bpx, p.y - bpy), p.unum))
        if blocker is not None and blocker.unum == me:
            return Vector2D(bpx, bpy), "block"
        gap = 1.0 if self.MARK_TIGHT else 2.0
        for p in others:
            if (blocker is not None and p.unum == blocker.unum) or not threats:
                continue
            o = min(threats, key=lambda o: (math.hypot(o.x - p.x, o.y - p.y), o.unum))
            threats.remove(o)
            if p.unum == me:
                if self.LANE_DENY:
                    # S13: stand in the passing lane, 3/4 of the way from the
                    # ball to the man, where a pass to him can be cut out
                    return Vector2D(m.bx + (o.x - m.bx) * 0.75, m.by + (o.y - m.by) * 0.75), "deny"
                dx, dy = gx - o.x, -o.y
                d = max(math.hypot(dx, dy), 1e-6)
                return Vector2D(o.x + dx / d * gap, o.y + dy / d * gap), "mark"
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
