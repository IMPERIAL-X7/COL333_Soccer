from pathlib import Path
import os
import runpy
import sys


PROJECT_ROOT = Path(__file__).resolve().parent.parent
RUNTIME_ROOT = PROJECT_ROOT / "support" / "runtime"


def launch(entrypoint):
    for path in (RUNTIME_ROOT, PROJECT_ROOT):
        value = str(path)
        if value not in sys.path:
            sys.path.insert(0, value)
    os.chdir(RUNTIME_ROOT)
    runpy.run_path(str(RUNTIME_ROOT / entrypoint), run_name="__main__")
