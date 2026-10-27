"""
Possession share, spell length and territory for both teams in a batch.

    python3 tools/possession.py <batch tag> [<batch tag> ...]
"""
import collections
import csv
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import analyze as A  # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KICK, TACKLE = 0x2, 0x1000


def main():
    rows = [r for t in sys.argv[1:]
            for r in csv.DictReader(open(os.path.join(HERE, "runlogs", "batch", t + ".csv")))
            if r.get("valid") == "True"]
    time_ = collections.Counter()
    spells = collections.defaultdict(list)
    zone = collections.Counter()
    for r in rows:
        side, frames, modes = A.load_rcg(os.path.join(HERE, "logs", r["stamp"] + ".rcg"), "US")
        sign = 1.0 if side == "l" else -1.0
        poss, start = None, None
        for c, ball, ps in frames:
            toucher = next((s for (s, u), (x, y, f) in ps.items() if f & (KICK | TACKLE)), None)
            if toucher and toucher != poss:
                if poss:
                    spells["us" if poss == side else "them"].append(c - start)
                poss, start = toucher, c
            if poss:
                who = "us" if poss == side else "them"
                time_[who] += 1
                x = ball[0] * sign            # our frame: we attack +x
                zone[(who, "their third" if x > 17.5 else "middle" if x > -17.5 else "our third")] += 1
    total = sum(time_.values()) or 1
    print(f"{len(rows)} matches")
    for who in ("us", "them"):
        v = sorted(spells[who]) or [0]
        t = sum(n for (w, _), n in zone.items() if w == who) or 1
        where = "  ".join(f"{z} {100 * zone[(who, z)] / t:4.1f}%" for z in ("our third", "middle", "their third"))
        print(f"  {who:5s} possession {100 * time_[who] / total:4.1f}%  spells/match {len(spells[who]) / max(len(rows), 1):5.1f}"
              f"  median spell {v[len(v) // 2]:3d} cycles  | ball in: {where}")


if __name__ == "__main__":
    main()
