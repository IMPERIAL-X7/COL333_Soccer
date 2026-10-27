import csv
import json
import os
import random
import tempfile
from pathlib import Path

from support.runtime.a3 import parse_players, validate, walk_rcg


YELLOW_CARD = 0x00040000
RED_CARD = 0x00080000


def evaluate_match(path, expected_players):
    path = os.fspath(path)
    checked = validate(path, expect_players=expected_players)
    if not checked["ok"]:
        return checked
    flags = {"l": {}, "r": {}}
    fouls = {"l": 0, "r": 0}
    previous_mode = None
    for kind, payload in walk_rcg(path):
        if kind == "playmode":
            if payload in ("foul_charge_l", "foul_charge_r") and payload != previous_mode:
                fouls[payload[-1]] += 1
            previous_mode = payload
            continue
        if kind != "show":
            continue
        _, body = payload
        for (side, uniform_number), values in parse_players(body).items():
            state = values[0]
            flags[side][uniform_number] = flags[side].get(uniform_number, 0) | state

    card_weight = {"l": 0.0, "r": 0.0}
    for side in ("l", "r"):
        for state in flags[side].values():
            yellow = bool(state & YELLOW_CARD)
            red = bool(state & RED_CARD)
            if yellow and red:
                card_weight[side] += 2.0
            elif red:
                card_weight[side] += 2.5
            elif yellow:
                card_weight[side] += 1.0

    checked["cards"] = card_weight
    checked["fouls"] = fouls
    return checked


def standings(teams, results, seed):
    rows = {
        team: {
            "team": team,
            "played": 0,
            "wins": 0,
            "draws": 0,
            "losses": 0,
            "gf": 0,
            "ga": 0,
            "points": 0,
            "card_weight": 0.0,
            "fouls": 0,
        }
        for team in teams
    }
    for result in results:
        left = rows[result["left_name"]]
        right = rows[result["right_name"]]
        left_score = int(result["left_score"])
        right_score = int(result["right_score"])
        left["played"] += 1
        right["played"] += 1
        left["gf"] += left_score
        left["ga"] += right_score
        right["gf"] += right_score
        right["ga"] += left_score
        left["card_weight"] += float(result["left_cards"])
        right["card_weight"] += float(result["right_cards"])
        left["fouls"] += int(result["left_fouls"])
        right["fouls"] += int(result["right_fouls"])
        if left_score > right_score:
            left["wins"] += 1
            left["points"] += 3
            right["losses"] += 1
        elif left_score < right_score:
            right["wins"] += 1
            right["points"] += 3
            left["losses"] += 1
        else:
            left["draws"] += 1
            right["draws"] += 1
            left["points"] += 1
            right["points"] += 1

    randomizer = random.Random(seed)
    draw = {team: randomizer.random() for team in sorted(teams)}
    ordered = sorted(
        rows.values(),
        key=lambda row: (
            -row["points"],
            -(row["gf"] - row["ga"]),
            -row["gf"],
            row["card_weight"],
            row["fouls"],
            draw[row["team"]],
        ),
    )
    for rank, row in enumerate(ordered, start=1):
        row["rank"] = rank
        row["gd"] = row["gf"] - row["ga"]
    return ordered


def write_standings(directory, rows):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    json_path = directory / "standings.json"
    csv_path = directory / "standings.csv"
    _atomic_write(json_path, json.dumps(rows, indent=2, ensure_ascii=False) + "\n")
    with csv_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=(
                "rank", "team", "played", "wins", "draws", "losses",
                "gf", "ga", "gd", "points", "card_weight", "fouls",
            ),
        )
        writer.writeheader()
        writer.writerows(rows)


def save_result(directory, number, result):
    path = Path(directory) / "matches" / f"{number:04d}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, json.dumps(result, indent=2, ensure_ascii=False) + "\n")


def load_results(directory, count):
    results = []
    for number in range(1, count + 1):
        path = Path(directory) / "matches" / f"{number:04d}.json"
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if result.get("valid"):
            results.append(result)
    return results


def _atomic_write(path, contents):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=path.name, dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(contents)
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
