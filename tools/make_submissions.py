"""
Build one self-contained agent.py per variant from src/student/agent.py.

    python3 tools/make_submissions.py            -> submissions/<variant>/agent.py
    python3 tools/make_submissions.py --src FILE  (build from another source)

Each output has its variant's settings in the VARIANT CONFIG block of Agent1,
and the DEV ONLY classes (A/B variants, Baseline, Agent2) stripped, so Agent1
is the only agent class in the file. Every output is linted.
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(HERE, "src", "student", "agent.py")
OUT = os.path.join(HERE, "submissions")
BEGIN = "    # --- VARIANT CONFIG"
END = "    # --- END VARIANT CONFIG ---"
DEV = "# --- DEV ONLY"
TAIL = "# STARTER CODE ENDS HERE #"

BASE = {
    "DEFENSE": '"midblock"',
    "SUPPORT": '"home"',
    "SHOT_RANGE": "35.0",
    "SHOT_N": "5",
    "PASS_RINGS": "((3.5, 6),)",
    "PASS_PACES": '("fast", "soft")',
    "LONG_ANGLES": "(-40.0, -20.0, 0.0, 20.0, 40.0)",
    "DRIBBLE_ANGLES": "(-60.0, -30.0, 0.0, 30.0, 60.0)",
    "DRIBBLE_LENS": "(5.0,)",
    "DEPTH2_K": "8",
    "M0": "None",
    "ADAPTIVE": "False",
    "ZONES": "{}",
}

# name -> (one-line description, overrides of BASE)
VARIANTS = {
    "balanced": ("the reference: ~50 kicks, 5 dribbles, depth-2 on the best 8 passes", {}),
    "dense": ("many parameters per action: 9 shot targets, 2 pass rings x 3 paces, "
              "9 long balls, 9 dribble angles x 2 lengths, depth-2 on 12", {
        "SHOT_N": "9",
        "PASS_RINGS": "((3.0, 8), (6.0, 8))",
        "PASS_PACES": '("fast", "medium", "soft")',
        "LONG_ANGLES": "(-60.0, -45.0, -30.0, -15.0, 0.0, 15.0, 30.0, 45.0, 60.0)",
        "DRIBBLE_ANGLES": "(-80.0, -60.0, -40.0, -20.0, 0.0, 20.0, 40.0, 60.0, 80.0)",
        "DRIBBLE_LENS": "(3.0, 6.0)",
        "DEPTH2_K": "12",
    }),
    "sparse": ("one parameter per action: the widest-gap shot, a fast pass straight to "
               "each teammate, one long ball, one dribble; depth-2 on every pass", {
        "SHOT_N": "1",
        "PASS_RINGS": "()",
        "PASS_PACES": '("fast",)',
        "LONG_ANGLES": "(0.0,)",
        "DRIBBLE_ANGLES": "(0.0,)",
        "DEPTH2_K": "20",
    }),
    "adaptive": ("parameters by ball zone: safe in our third, balanced in the middle, "
                 "aggressive in the final third", {
        "ADAPTIVE": "True",
        "ZONES": """{
        # our third: cautious passes, wide clearances, short dribbles
        "own": dict(M0=1.5, SHOT_N=0, PASS_PACES=("fast",),
                    LONG_ANGLES=(-50.0, -25.0, 0.0, 25.0, 50.0),
                    DRIBBLE_ANGLES=(-30.0, 0.0, 30.0), DRIBBLE_LENS=(4.0,)),
        "middle": {},
        # final third: more shots, through-ball rings, bolder passes
        "final": dict(M0=0.0, SHOT_N=9, SHOT_RANGE=38.0,
                      PASS_RINGS=((2.5, 8), (5.0, 6)), LONG_ANGLES=(),
                      DRIBBLE_ANGLES=(-90.0, -60.0, -30.0, 0.0, 30.0, 60.0, 90.0),
                      DRIBBLE_LENS=(3.0, 5.0), DEPTH2_K=12),
    }""",
    }),
    "press": ("balanced, but the D3 high press instead of the mid-block", {
        "DEFENSE": '"press"',
    }),
}


def config_block(name, overrides):
    vals = dict(BASE, **overrides)
    lines = [BEGIN + " (generated: variant %s) ---" % name, f'    VARIANT = "{name}"']
    lines += [f"    {k} = {v}" for k, v in vals.items()]
    return "\n".join(lines + [END])


def build(name, desc, overrides, src):
    head, rest = src.split(BEGIN, 1)
    _, rest = rest.split(END, 1)
    body = head + config_block(name, overrides) + rest
    pre, dev = body.split(DEV, 1)
    _, tail = dev.split(TAIL, 1)
    header = f"# Submission variant '{name}': {desc}\n"
    return header + pre.rstrip() + "\n\n\n" + TAIL + tail


def main():
    src = open(sys.argv[2] if len(sys.argv) > 2 and sys.argv[1] == "--src" else SRC).read()
    ok = True
    for name, (desc, overrides) in VARIANTS.items():
        d = os.path.join(OUT, name)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "agent.py")
        with open(path, "w") as fh:
            fh.write(build(name, desc, overrides, src))
        r = subprocess.run([sys.executable, os.path.join(HERE, "tools", "lint_submission.py"), path],
                           capture_output=True, text=True)
        c = subprocess.run([sys.executable, "-m", "py_compile", path], capture_output=True, text=True)
        status = "ok" if r.returncode == 0 and c.returncode == 0 else "FAILED"
        ok &= status == "ok"
        print(f"{name:10s} {status}  {os.path.relpath(path, HERE)}")
        if status != "ok":
            print(r.stdout, c.stderr)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
