import importlib
import json
import os
import random
import sys
from pathlib import Path
from types import SimpleNamespace


engine_root = Path(os.environ["FOOTBALL_ENGINE_ROOT"]).resolve()
sys.path.insert(0, str(engine_root / "tournament"))
runner = importlib.import_module("run")

team1 = {
    "id": os.environ["MATCH_TEAM1_ID"],
    "name": os.environ["MATCH_TEAM1_NAME"],
    "endpoint": os.environ["MATCH_TEAM1_ENDPOINT"],
    "token": os.environ["MATCH_TEAM1_TOKEN"],
}
team2 = {
    "id": os.environ["MATCH_TEAM2_ID"],
    "name": os.environ["MATCH_TEAM2_NAME"],
    "endpoint": os.environ["MATCH_TEAM2_ENDPOINT"],
    "token": os.environ["MATCH_TEAM2_TOKEN"],
}
team1_is_left = bool(random.SystemRandom().getrandbits(1))
roster = [team1, team2] if team1_is_left else [team2, team1]
args = SimpleNamespace(
    conf=os.environ.get("FOOTBALL_ENGINE_CONF", str(engine_root / "tournament" / "tournament.conf")),
    size=int(os.environ.get("MATCH_TEAM_SIZE", "5")),
    half=int(os.environ.get("MATCH_HALF_TIME", "75")),
    port=int(os.environ.get("MATCH_PORT", "6200")),
    request_timeout=float(os.environ.get("MATCH_REQUEST_TIMEOUT", "6.0")),  # slow tunnels: wait, do not forfeit
    network_margin_ms=900.0,
    decision_safety_ms=50.0,
)
match = {"number": 1, "left_index": 0, "right_index": 1}
# which bot is T001/T002 in the replay (printed first, so it survives a timeout)
print("TEAM_MAP:" + json.dumps({"T001": roster[0]["name"], "T002": roster[1]["name"]},
                               separators=(",", ":")), flush=True)
result = runner.run_match(roster, match, args, os.environ["MATCH_ID"], args.port)
left_score = result.get("left_score")
right_score = result.get("right_score")
score_team1 = left_score if team1_is_left else right_score
score_team2 = right_score if team1_is_left else left_score
payload = {
    "valid": bool(result.get("valid")) and result.get("return_code") == 0,
    "score_team1": score_team1,
    "score_team2": score_team2,
    "replay_path": result.get("log"),
    "problems": result.get("problems", []),
}
print("RESULT_JSON:" + json.dumps(payload, separators=(",", ":")), flush=True)
