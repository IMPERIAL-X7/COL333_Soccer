"""On-ball action mix for a batch: python3 tools/onball_mix.py <tag>"""
import collections, csv, glob, json, os, sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
rows = list(csv.DictReader(open(os.path.join(HERE, "runlogs", "batch", sys.argv[1] + ".csv"))))
kinds, xs, total = collections.Counter(), collections.defaultdict(list), 0
for r in rows:
    for f in glob.glob(os.path.join(HERE, "runlogs", "trace", r["stamp"], "US", "*.jsonl")):
        for line in open(f):
            d = json.loads(line)
            if not d["kickable"]:
                continue
            total += 1
            for n in d.get("notes", []):
                kinds[n["note"]] += 1
                xs[n["note"]].append(d["ball"][0])
print(f"{total} on-ball decisions over {len(rows)} matches")
for k, c in kinds.most_common():
    v = sorted(xs[k])
    print(f"  {k:8s} {c:5d} {100 * c / max(total, 1):5.1f}%  ball x median {v[len(v) // 2]:6.1f}")
