import argparse
import csv
import getpass
import io
import itertools
import json
import math
import os
import random
import re
import subprocess
import sys
import zipfile
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import requests

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
BRIDGE = HERE / "remote_agent.py"
DEFAULT_CONF = HERE / "tournament.conf"
DEFAULT_SHEET_URL = (
    "https://docs.google.com/spreadsheets/d/"
    "1WRUMQuO6HcR-MlgqF50rdITxZdE9FtSGBsaUp8KOQwI/"
    "edit?resourcekey=&gid=70347293#gid=70347293"
)
DEFAULT_CREDENTIALS = HERE / "credentials.csv"

for import_path in (PROJECT_ROOT / "support" / "runtime", PROJECT_ROOT):
    value = str(import_path)
    if value not in sys.path:
        sys.path.insert(0, value)

from scoring import evaluate_match, load_results, save_result, standings, write_standings


def read_roster(path):
    with Path(path).open(newline="", encoding="utf-8-sig") as stream:
        reader = csv.DictReader(stream)
        required = {"name", "endpoint", "token"}
        if not reader.fieldnames or not required.issubset(reader.fieldnames):
            raise ValueError("roster CSV must have name, endpoint, and token columns")
        roster = []
        seen = set()
        for row in reader:
            name = (row.get("name") or "").strip()
            endpoint = (row.get("endpoint") or "").strip().rstrip("/")
            token = (row.get("token") or "").strip()
            if not name or not endpoint or not token:
                raise ValueError("every roster row needs a name, endpoint, and token")
            if name.casefold() in seen:
                raise ValueError(f"duplicate participant name: {name}")
            if not endpoint.startswith(("http://", "https://")):
                raise ValueError(f"endpoint for {name} must begin with http:// or https://")
            seen.add(name.casefold())
            roster.append({"name": name, "endpoint": endpoint, "token": token})
    if len(roster) < 2:
        raise ValueError("the round robin needs at least two participants")
    return roster


def _normalize(value):
    return re.sub(r"[^a-z0-9]+", "", str(value).casefold())


def _find_sheet_column(headers, description, predicate, required=True):
    matches = [header for header in headers if predicate(_normalize(header))]
    if not matches and not required:
        return None
    if len(matches) != 1:
        raise ValueError(
            f"Google Sheet must contain one unambiguous {description} column"
        )
    return matches[0]


def _sheet_export_url(sheet_url):
    parsed = urlsplit(sheet_url)
    match = re.search(r"/spreadsheets/d/([^/]+)", parsed.path)
    if not match:
        raise ValueError("--sheet-url must be a Google Sheets URL")
    query = parse_qs(parsed.query, keep_blank_values=True)
    fragment = parse_qs(parsed.fragment, keep_blank_values=True)
    gid = (query.get("gid") or fragment.get("gid") or [None])[0]
    if not gid:
        raise ValueError("--sheet-url must include the response tab's gid")
    export_query = {"format": "csv", "gid": gid}
    resource_key = (query.get("resourcekey") or [None])[0]
    if resource_key:
        export_query["resourcekey"] = resource_key
    return (
        f"https://docs.google.com/spreadsheets/d/{match.group(1)}/export?"
        f"{urlencode(export_query)}"
    )


def _is_affirmative(value):
    value = _normalize(value)
    return value in {"yes", "y", "true", "checked", "agree", "iagree"} \
        or value.startswith("yes") or "statusok" in value


def _parse_sheet_timestamp(value):
    value = (value or "").strip()
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        pass
    for format_string in (
        "%m/%d/%Y %H:%M:%S",
        "%m/%d/%Y %I:%M:%S %p",
        "%m/%d/%Y %I:%M %p",
        "%d/%m/%Y %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
    ):
        try:
            return datetime.strptime(value, format_string)
        except ValueError:
            pass
    return None


def read_sheet_roster(sheet_url):
    try:
        response = requests.get(_sheet_export_url(sheet_url), timeout=20)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise ValueError(f"could not download the Google Sheet: {type(exc).__name__}") from exc
    if "text/html" in response.headers.get("content-type", "").casefold():
        raise ValueError(
            "Google Sheet did not return CSV; enable viewer access for the organizer"
        )
    try:
        contents = response.content.decode("utf-8-sig")
        rows = list(csv.DictReader(io.StringIO(contents, newline="")))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise ValueError("Google Sheet response is not valid UTF-8 CSV") from exc
    if not rows:
        raise ValueError("Google Sheet has no participant responses")
    headers = list(rows[0])
    name_column = _find_sheet_column(
        headers, "participant name",
        lambda value: value in {
            "name", "name1name2", "participantname", "studentname",
            "fullname", "yourname",
        },
    )
    endpoint_column = _find_sheet_column(
        headers, "public endpoint",
        lambda value: "endpoint" in value or "publicbaseurl" in value,
    )
    health_column = _find_sheet_column(
        headers, "health confirmation",
        lambda value: "health" in value and "status" in value,
    )
    consent_column = _find_sheet_column(
        headers, "consent confirmation",
        lambda value: "consent" in value or "understand" in value,
    )
    timestamp_column = _find_sheet_column(
        headers, "response timestamp", lambda value: "timestamp" in value,
        required=False,
    )
    token_column = _find_sheet_column(
        headers, "API token", lambda value: "token" in value
    )
    submission_column = _find_sheet_column(
        headers, "submission identifier",
        lambda value: "submission" in value and ("identifier" in value or value.endswith("id")),
        required=False,
    )

    identified_rows = []
    timestamps = []
    for index, row in enumerate(rows):
        name = (row.get(name_column) or "").strip()
        if not name:
            continue
        timestamp = _parse_sheet_timestamp(row.get(timestamp_column)) \
            if timestamp_column else None
        identified_rows.append((index, row, _normalize(name), timestamp))
        timestamps.append(timestamp)

    use_timestamps = bool(timestamp_column) and all(
        timestamp is not None for timestamp in timestamps
    )
    latest_by_participant = {}
    for index, row, participant_key, timestamp in identified_rows:
        order = (timestamp, index) if use_timestamps else (index,)
        previous = latest_by_participant.get(participant_key)
        if previous is None or order > previous[0]:
            latest_by_participant[participant_key] = (order, index, row)

    latest_rows = sorted(latest_by_participant.values(), key=lambda item: item[1])
    roster = []
    skipped = len(rows) - len(latest_rows)
    for _, _, row in latest_rows:
        health_answer = (row.get(health_column) or "").strip()
        consent_answer = (row.get(consent_column) or "").strip()
        consent_ok = _is_affirmative(consent_answer) or (
            "understand" in _normalize(consent_answer)
            and "agent" in _normalize(consent_answer)
        )
        if not _is_affirmative(health_answer) or not consent_ok:
            skipped += 1
            continue

        name = (row.get(name_column) or "").strip()
        submission_id = (row.get(submission_column) or "").strip() \
            if submission_column else ""
        display_name = f"{name} ({submission_id})" if submission_id else name
        endpoint = (row.get(endpoint_column) or "").strip().rstrip("/")
        token = (row.get(token_column) or "").strip()
        if not display_name or not endpoint:
            raise ValueError(
                "an eligible Google Sheet response is missing its name or endpoint"
            )
        if endpoint.endswith("/health"):
            endpoint = endpoint[:-len("/health")].rstrip("/")
        if not endpoint.startswith(("http://", "https://")):
            raise ValueError(f"endpoint for {display_name} must begin with http:// or https://")
        roster.append({"name": display_name, "endpoint": endpoint, "token": token})

    return roster, skipped


def attach_missing_tokens(roster, credentials_path):
    credentials_path = Path(credentials_path)
    credentials = {}
    if credentials_path.is_file():
        with credentials_path.open(newline="", encoding="utf-8-sig") as stream:
            reader = csv.DictReader(stream)
            if not reader.fieldnames or not {"name", "token"}.issubset(reader.fieldnames):
                raise ValueError("credentials CSV must have name and token columns")
            for row in reader:
                name = (row.get("name") or "").strip()
                token = (row.get("token") or "").strip()
                if name and token:
                    credentials[name.casefold()] = token

    missing = []
    for entry in roster:
        if credentials.get(entry["name"].casefold()):
            entry["token"] = credentials[entry["name"].casefold()]
        if not entry["token"]:
            missing.append(entry)
    if missing and not sys.stdin.isatty():
        names = ", ".join(entry["name"] for entry in missing)
        raise ValueError(
            "API_TOKEN is missing for " + names
            + f"; fill {credentials_path} (name,token) or run from a terminal to enter tokens"
        )
    for entry in missing:
        entry["token"] = getpass.getpass(f"Private API_TOKEN for {entry['name']}: ").strip()
        if not entry["token"]:
            raise ValueError(f"empty API_TOKEN for {entry['name']}")


def create_share_archive(directory, archive_path, roster, args, tournament_id):
    directory = Path(directory)
    archive_path = Path(archive_path)
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    root = f"tournament_{tournament_id}"
    metadata = {
        "tournament_id": tournament_id,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "team_size": args.size,
        "half_time_cycles": args.half,
        "seed": args.seed,
        "config": Path(args.conf).name,
        "participants": [entry["name"] for entry in roster],
    }
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr(
            f"{root}/README.txt",
            "Tournament standings and match results are in this archive.\n"
            "Replay logs are in replays/*.rcg. To view them from an assignment copy, run:\n"
            "python a3.py watch --logs /path/to/replays\n",
        )
        bundle.writestr(
            f"{root}/run.json",
            json.dumps(metadata, indent=2, ensure_ascii=False) + "\n",
        )
        participants_csv = io.StringIO(newline="")
        writer = csv.writer(participants_csv)
        writer.writerow(("name",))
        writer.writerows((entry["name"],) for entry in roster)
        bundle.writestr(f"{root}/participants.csv", participants_csv.getvalue())

        schedule_path = directory / "schedule.json"
        if schedule_path.is_file():
            schedule = json.loads(schedule_path.read_text(encoding="utf-8"))
            schedule.get("settings", {})["conf"] = Path(args.conf).name
            bundle.writestr(
                f"{root}/schedule.json",
                json.dumps(schedule, indent=2, ensure_ascii=False) + "\n",
            )
        for filename in ("standings.csv", "standings.json"):
            path = directory / filename
            if path.is_file():
                bundle.write(path, f"{root}/{filename}")

        replay_names = set()
        matches_dir = directory / "matches"
        if matches_dir.is_dir():
            for path in sorted(matches_dir.glob("*.json")):
                try:
                    result = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                log_value = result.get("log")
                if log_value:
                    log_path = Path(log_value)
                    if log_path.is_file() and log_path.name not in replay_names:
                        replay_names.add(log_path.name)
                        bundle.write(log_path, f"{root}/replays/{log_path.name}")
                    result["log"] = f"replays/{log_path.name}"
                if isinstance(result.get("problems"), list):
                    result["problems"] = [
                        re.sub(r"https?://\S+", "<endpoint>", item)
                        if isinstance(item, str) else item
                        for item in result["problems"]
                    ]
                bundle.writestr(
                    f"{root}/matches/{path.name}",
                    json.dumps(result, indent=2, ensure_ascii=False) + "\n",
                )
        conf_path = Path(args.conf)
        if conf_path.is_file():
            bundle.write(conf_path, f"{root}/{conf_path.name}")
    return archive_path


def check_endpoints(roster, timeout):
    problems = []
    for entry in roster:
        try:
            response = requests.get(entry["endpoint"] + "/health", timeout=timeout)
            response.raise_for_status()
            health = response.json()
            if health.get("protocol_version") != 1 or health.get("status") != "ok":
                raise ValueError("incompatible health response")
            response = requests.post(
                entry["endpoint"] + "/v1/check",
                json={"protocol_version": 1},
                headers={"Authorization": f"Bearer {entry['token']}"},
                timeout=timeout,
            )
            response.raise_for_status()
        except Exception as exc:
            problems.append(f"{entry['name']}: {type(exc).__name__}: {exc}")
    if problems:
        raise RuntimeError("endpoint checks failed:\n  " + "\n  ".join(problems))


def build_schedule(roster, seed):
    pairs = list(itertools.combinations(range(len(roster)), 2))
    randomizer = random.Random(seed)
    randomizer.shuffle(pairs)
    matches = []
    for number, pair in enumerate(pairs, start=1):
        left, right = pair if randomizer.getrandbits(1) else pair[::-1]
        matches.append({"number": number, "left_index": left, "right_index": right})
    return matches


def load_or_create_schedule(directory, roster, args):
    path = directory / "schedule.json"
    expected = {
        "seed": args.seed,
        "participants": [entry["name"] for entry in roster],
        "team_size": args.size,
        "half_time": args.half,
        "conf": str(Path(args.conf).resolve()),
    }
    if path.exists():
        saved = json.loads(path.read_text(encoding="utf-8"))
        if saved.get("settings") != expected:
            raise ValueError("saved schedule settings differ; choose another --id")
        return saved["matches"]
    matches = build_schedule(roster, args.seed)
    _write_json(path, {"settings": expected, "matches": matches})
    return matches


def run_match(roster, match, args, stamp, port=None):
    left = roster[match["left_index"]]
    right = roster[match["right_index"]]
    left_team = f"T{match['left_index'] + 1:03d}"
    right_team = f"T{match['right_index'] + 1:03d}"
    request_timeout = float(args.request_timeout)
    if not math.isfinite(request_timeout) or request_timeout <= 0:
        raise ValueError("Request timeout must be a positive, finite number")
    # Allow two HTTP attempts (a 409 can require reinitialization), plus overhead.
    bridge_ceiling_ms = request_timeout * 2000.0 + 2000.0
    if not math.isfinite(bridge_ceiling_ms + 3000.0):
        raise ValueError("Request timeout is too large")
    peer_spec = getattr(args, "peer_spec", None)
    environment = dict(os.environ)
    environment.update({
        "TOURNAMENT_MATCH_ID": os.environ["TOURNAMENT_PEER_MATCH_ID"] if peer_spec else stamp,
        "TOURNAMENT_LEFT_ENDPOINT": left["endpoint"],
        "TOURNAMENT_LEFT_TOKEN": "" if peer_spec else left["token"],
        "TOURNAMENT_RIGHT_ENDPOINT": right["endpoint"],
        "TOURNAMENT_RIGHT_TOKEN": "" if peer_spec else right["token"],
        "TOURNAMENT_REQUEST_TIMEOUT": str(request_timeout),
        "TOURNAMENT_BRIDGE_CEILING_MS": str(bridge_ceiling_ms),
        "TOURNAMENT_BRIDGE_HARD_MS": str(bridge_ceiling_ms + 3000.0),
        "TOURNAMENT_NETWORK_MARGIN_MS": str(args.network_margin_ms),
        "TOURNAMENT_DECISION_SAFETY_MS": str(args.decision_safety_ms),
    })
    command = [
        sys.executable,
        str(PROJECT_ROOT / "a3.py"),
        "match",
        left_team,
        right_team,
        "--conf",
        str(Path(args.conf).resolve()),
        "-n",
        str(args.size),
        "-t",
        str(args.half),
        "-p",
        str(args.port if port is None else port),
        "--stamp",
        stamp,
        "--left",
        f"{BRIDGE}:RemoteLeft",
        "--right",
        f"{BRIDGE}:RemoteRight",
        "--no-sandbox",
        "--no-trace",
        "--policy",
        "strip",
    ]
    if peer_spec:
        environment["TOURNAMENT_PEER_SPEC"] = str(peer_spec)
        # The fixed peer bootstrap contains every descendant in one process group;
        # normal a3/start.py deliberately use detached groups for interactive use.
        command[:3] = [sys.executable, "-I", str(HERE / "peer_execution.py"), "--engine", "match"]
    return_code = subprocess.run(command, cwd=PROJECT_ROOT, env=environment).returncode
    log_path = PROJECT_ROOT / "support" / "runtime" / "logs" / f"{stamp}.rcg"
    evaluated = evaluate_match(log_path, args.size)
    for team_name in (left_team, right_team):
        output_path = (
            PROJECT_ROOT / "support" / "runtime" / "runlogs"
            / f"{stamp}_{team_name}.out"
        )
        try:
            output = output_path.read_text(encoding="utf-8", errors="replace")
            ledger_lock = (
                "allocate_sequence" in output and "database is locked" in output
            )
            if "Traceback (most recent call last)" in output and not ledger_lock:
                evaluated["ok"] = False
                evaluated.setdefault("problems", []).append(
                    f"EXCEPTION[{team_name}]"
                )
            if any(marker in output for marker in (
                "BUDGET: decision cut short at the ceiling", "BENCHED:",
                "BUDGET FORFEIT:",
            )):
                evaluated["ok"] = False
                evaluated.setdefault("problems", []).append(
                    f"BRIDGE_DEADLINE[{team_name}]"
                )
        except OSError:
            pass
    evaluated["return_code"] = return_code
    evaluated["log"] = str(log_path)
    evaluated["left_team"] = left_team
    evaluated["right_team"] = right_team
    evaluated["left_name"] = left["name"]
    evaluated["right_name"] = right["name"]
    if evaluated.get("ok") and return_code == 0:
        replay_sides = {evaluated.get("left"), evaluated.get("right")}
        if replay_sides != {left_team, right_team}:
            evaluated["valid"] = False
            evaluated.setdefault("problems", []).append("REPLAY_TEAMS_MISMATCH")
        else:
            side_by_team = {
                evaluated["left"]: "l",
                evaluated["right"]: "r",
            }
            scheduled_left_side = side_by_team[left_team]
            scheduled_right_side = side_by_team[right_team]
            evaluated["valid"] = True
            evaluated["left_score"] = evaluated[f"{scheduled_left_side}score"]
            evaluated["right_score"] = evaluated[f"{scheduled_right_side}score"]
            evaluated["left_cards"] = evaluated["cards"][scheduled_left_side]
            evaluated["right_cards"] = evaluated["cards"][scheduled_right_side]
            evaluated["left_fouls"] = evaluated["fouls"][scheduled_left_side]
            evaluated["right_fouls"] = evaluated["fouls"][scheduled_right_side]
    else:
        evaluated["valid"] = False
        if return_code != 0:
            evaluated.setdefault("problems", []).append(
                f"MATCH_PROCESS_EXIT[{return_code}]"
            )
    # Peer SDK state is fenced by the central lease/status ledger; no permanent
    # bearer token or unauthenticated end_match cleanup may be sent to a peer.
    for entry in (() if peer_spec else (left, right)):
        try:
            requests.post(
                entry["endpoint"] + "/v1/end_match",
                json={"match_id": stamp},
                headers={"Authorization": f"Bearer {entry['token']}"},
                timeout=2,
            )
        except requests.RequestException:
            pass
    return evaluated


def _play_match(roster, match, args, stamp, port):
    number = match["number"]
    left = roster[match["left_index"]]
    right = roster[match["right_index"]]
    try:
        check_endpoints((left, right), args.health_timeout)
    except RuntimeError:
        return {
            "number": number,
            "valid": False,
            "left_name": left["name"],
            "right_name": right["name"],
            "problems": ["ENDPOINT_CHECK_FAILED"],
        }
    result = run_match(roster, match, args, stamp, port)
    result["number"] = number
    return result


def print_standings(rows):
    print("\nStandings")
    print(f"{'#':>2}  {'Team':<24} {'P':>2} {'W':>2} {'D':>2} {'L':>2} "
          f"{'GF':>3} {'GA':>3} {'GD':>3} {'Pts':>3} {'Cards':>7} {'Fouls':>5}")
    for row in rows:
        print(f"{row['rank']:>2}  {row['team']:<24.24} {row['played']:>2} "
              f"{row['wins']:>2} {row['draws']:>2} {row['losses']:>2} "
              f"{row['gf']:>3} {row['ga']:>3} {row['gd']:>3} "
              f"{row['points']:>3} {row['card_weight']:>7.1f} {row['fouls']:>5}")


def _write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n",
                         encoding="utf-8")
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--roster",
        help="use a local CSV instead of scraping the default Google Sheet",
    )
    parser.add_argument("--sheet-url", default=DEFAULT_SHEET_URL)
    parser.add_argument("--credentials", default=str(DEFAULT_CREDENTIALS))
    parser.add_argument("--conf", default=str(DEFAULT_CONF))
    parser.add_argument("--id", dest="tournament_id")
    parser.add_argument("--results-root", default=str(HERE / "runs"))
    parser.add_argument("--seed", type=int, default=20261025)
    parser.add_argument("--size", type=int, default=5)
    parser.add_argument("--half", type=int, default=75)
    parser.add_argument("--port", type=int, default=6200)
    parser.add_argument("--workers", type=int, choices=(1, 2, 3, 4), default=3)
    parser.add_argument("--request-timeout", type=float, default=5.0)
    parser.add_argument("--network-margin-ms", type=float, default=900.0)
    parser.add_argument("--decision-safety-ms", type=float, default=50.0)
    parser.add_argument("--health-timeout", type=float, default=8.0)
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument(
        "--continue-invalid",
        action="store_true",
        help="record invalid matches without points and continue the schedule",
    )
    args = parser.parse_args()

    try:
        if args.roster:
            roster = read_roster(args.roster)
        else:
            roster, skipped = read_sheet_roster(args.sheet_url)
            print(
                f"Loaded {len(roster)} eligible participants from the sheet"
                f" ({skipped} response(s) skipped)."
            )
            print(
                "WARNING: this sheet allows anonymous CSV export; its API_TOKEN "
                "values are readable by anyone with the link. Restrict access and "
                "rotate any exposed tokens."
            )
            if len(roster) < 2:
                raise ValueError(
                    f"the round robin needs at least two eligible responses; found {len(roster)}"
                )
            attach_missing_tokens(roster, args.credentials)
        try:
            check_endpoints(roster, args.health_timeout)
        except RuntimeError as exc:
            if not args.continue_invalid:
                raise
            print(
                "Initial endpoint checks failed; continuing. Failed matches "
                "will be recorded as invalid.",
                file=sys.stderr,
            )
            print(str(exc), file=sys.stderr)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))

    print(f"{len(roster)} endpoints ready")
    if args.check_only:
        return 0

    if args.size < 2:
        parser.error("--size must be at least 2")
    if args.half < 1:
        parser.error("--half must be positive")
    conf = Path(args.conf).resolve()
    if not conf.is_file():
        parser.error(f"match config not found: {conf}")

    if not args.tournament_id:
        args.tournament_id = datetime.now().astimezone().strftime("%Y-%m-%d_%H-%M-%S")
    tournament_id = re.sub(r"[^A-Za-z0-9._-]", "-", args.tournament_id).strip(".-")
    if not tournament_id:
        parser.error("--id must contain letters or digits")
    runs_root = Path(args.results_root).resolve()
    directory = runs_root / tournament_id
    directory.mkdir(parents=True, exist_ok=True)
    archive_path = runs_root / f"{tournament_id}.zip"
    args.conf = str(conf)
    try:
        matches = load_or_create_schedule(directory, roster, args)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    completed = {result["number"]: result
                 for result in load_results(directory, len(matches))}
    finished = set(completed)
    if args.continue_invalid:
        for number in range(1, len(matches) + 1):
            result_path = directory / "matches" / f"{number:04d}.json"
            try:
                result = json.loads(result_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if result.get("number") == number:
                finished.add(number)
    print(f"Tournament {tournament_id}: {len(roster)} teams, "
          f"{len(matches)} round-robin matches")
    try:
        pending = [match for match in matches if match["number"] not in finished]
        active = {}
        active_participants = set()
        available_slots = set(range(args.workers))
        stop_after_invalid = False
        with ThreadPoolExecutor(max_workers=args.workers) as executor:
            while pending or active:
                while pending and available_slots and not stop_after_invalid:
                    candidate_index = next(
                        (index for index, match in enumerate(pending)
                         if match["left_index"] not in active_participants
                         and match["right_index"] not in active_participants),
                        None,
                    )
                    if candidate_index is None:
                        break
                    match = pending.pop(candidate_index)
                    number = match["number"]
                    slot = min(available_slots)
                    available_slots.remove(slot)
                    participants = {match["left_index"], match["right_index"]}
                    active_participants.update(participants)
                    left = roster[match["left_index"]]["name"]
                    right = roster[match["right_index"]]["name"]
                    stamp = f"t_{tournament_id}_{number:04d}"
                    stamp = re.sub(r"[^A-Za-z0-9._-]", "-", stamp)[:70]
                    port = args.port + slot * 10
                    print(f"\nStarting match {number}/{len(matches)}: "
                          f"{left} vs {right} (slot {slot + 1})", flush=True)
                    future = executor.submit(
                        _play_match, roster, match, args, stamp, port
                    )
                    active[future] = (match, slot, participants)

                if not active:
                    break
                done, _ = wait(active, return_when=FIRST_COMPLETED)
                for future in done:
                    match, slot, participants = active.pop(future)
                    active_participants.difference_update(participants)
                    available_slots.add(slot)
                    number = match["number"]
                    try:
                        result = future.result()
                    except Exception as exc:
                        result = {
                            "number": number,
                            "valid": False,
                            "left_name": roster[match["left_index"]]["name"],
                            "right_name": roster[match["right_index"]]["name"],
                            "problems": [f"MATCH_RUNNER_EXCEPTION[{type(exc).__name__}]"],
                        }
                    save_result(directory, number, result)
                    finished.add(number)
                    if result.get("valid"):
                        completed[number] = result
                        print(f"Finished match {number}: {result['left_name']} "
                              f"{result['left_score']}-{result['right_score']} "
                              f"{result['right_name']} ({result['cycles']} cycles)")
                    else:
                        print(f"Match {number} invalid; no standings points awarded.",
                              file=sys.stderr)
                        print("Problems: " + ", ".join(result.get("problems", [])),
                              file=sys.stderr)
                        if not args.continue_invalid:
                            stop_after_invalid = True
                            pending.clear()
                        else:
                            print("Continuing after invalid match.", file=sys.stderr)
                    rows = standings([entry["name"] for entry in roster],
                                     list(completed.values()), args.seed)
                    write_standings(directory, rows)
                    print_standings(rows)
        if stop_after_invalid:
            return 2

        rows = standings([entry["name"] for entry in roster],
                         list(completed.values()), args.seed)
        write_standings(directory, rows)
        invalid_count = len(finished - set(completed))
        if invalid_count:
            print(f"\nFinished with {invalid_count} invalid match(es); results saved under {directory}")
        else:
            print(f"\nFinished. Results saved under {directory}")
        if len(rows) > 32:
            print("Top 32 qualify for the assignment knockout stage.")
        return 0
    finally:
        final_results = load_results(directory, len(matches))
        final_rows = standings([entry["name"] for entry in roster], final_results, args.seed)
        write_standings(directory, final_rows)
        try:
            create_share_archive(directory, archive_path, roster, args, tournament_id)
            print(f"Share archive: {archive_path}")
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            print(f"Could not create share archive: {exc}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
