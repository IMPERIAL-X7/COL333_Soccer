"""
Static checks on the submission against the assignment's rules
(docs/01-traps-and-gotchas.md). Exit code 1 on any violation.

    python3 tools/lint_submission.py [src/student/agent.py]
"""
import ast
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ALLOWED_IMPORTS = {"math", "numpy", "random", "time", "itertools", "functools",
                   "collections", "heapq", "bisect", "pyrusgeom",
                   "src.student.interface", "typing", "dataclasses", "enum"}
# what interface.py documents on `agent`
AGENT_ATTRS = {"wm", "budget", "server_params", "memory", "add_log_message"}
BANNED_CALLS = {"open", "exec", "eval", "compile", "__import__", "print",
                "input", "globals", "setattr", "delattr"}


def check(path):
    tree = ast.parse(open(path).read(), path)
    problems = []

    def bad(node, msg):
        problems.append(f"{path}:{node.lineno}: {msg}")

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] not in ALLOWED_IMPORTS and a.name not in ALLOWED_IMPORTS:
                    bad(node, f"import {a.name} is not on the allowed list")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod not in ALLOWED_IMPORTS and mod.split(".")[0] not in ALLOWED_IMPORTS - {"src"}:
                bad(node, f"from {mod} import ... is not on the allowed list")
        elif isinstance(node, ast.ExceptHandler):
            if node.type is None:
                bad(node, "bare `except:` also catches BudgetExceeded (penalised)")
            elif isinstance(node.type, ast.Name) and node.type.id == "BaseException":
                bad(node, "`except BaseException` catches BudgetExceeded (penalised)")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in BANNED_CALLS:
                bad(node, f"call to {node.func.id}()")
        elif isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id == "agent" \
                    and node.attr not in AGENT_ATTRS:
                bad(node, f"agent.{node.attr} is not part of the documented API")
            if node.attr.startswith("_") and not node.attr.startswith("__"):
                bad(node, f"private attribute .{node.attr}")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "tackle":
            foul = [k.value for k in node.keywords if k.arg == "foul"]
            foul += node.args[2:3]
            if any(not (isinstance(f, ast.Constant) and f.value is False) for f in foul):
                bad(node, "tackle(..., foul) must be the constant False")

    names = {n.name for n in tree.body if isinstance(n, ast.ClassDef)}
    if "Agent1" not in names:
        problems.append(f"{path}: no class Agent1")
    for n in tree.body:
        if isinstance(n, ast.Call) or (isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)):
            problems.append(f"{path}:{n.lineno}: module-level call (charged to the budget at load)")
    return problems


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "src", "student", "agent.py")
    problems = check(path)
    for p in problems:
        print(p)
    print("clean" if not problems else f"{len(problems)} problem(s)")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
