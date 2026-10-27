import csv
import importlib.util
import io
import json
import os
import random
import re
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import requests
from flask import Flask, jsonify, redirect, render_template, request, send_from_directory, session


ROOT = Path(__file__).resolve().parent
INSTANCE = ROOT / "instance"
DATABASE = INSTANCE / "football_engine.sqlite3"
REPLAY_DIR = INSTANCE / "replays"
MATCH_LOG_DIR = INSTANCE / "matchlogs"
DEFAULT_SHEET_URL = (
    "https://docs.google.com/spreadsheets/d/"
    "1WRUMQuO6HcR-MlgqF50rdITxZdE9FtSGBsaUp8KOQwI/"
    "edit?resourcekey=&gid=70347293#gid=70347293"
)
SHEET_URL = os.environ.get("BOT_SHEET_URL", DEFAULT_SHEET_URL)
PROTOCOL_VERSION = 1
# The shared sign-in password. Set SITE_PASSWORD; without it a random one is
# generated and printed at startup (never a fixed default on a public URL).
DUMMY_LOGIN_PASSWORD = os.environ.get("SITE_PASSWORD") or secrets.token_urlsafe(9)
if not os.environ.get("SITE_PASSWORD"):
    print(f"Site password (generated, set SITE_PASSWORD to fix it): {DUMMY_LOGIN_PASSWORD}", flush=True)
# A local CSV file can replace the Google Sheet as the participant registry.
REGISTRY_CSV = os.environ.get("BOT_REGISTRY_CSV")
REGISTRY_HEADERS = ["Timestamp", "NAME1_NAME2", "Submission identifier",
                    "Health status OK", "Consent", "Public endpoint", "API token"]
registry_lock = threading.Lock()
ENTRY_PAIR_PATTERN = re.compile(r"^([^_]+)_([^_]+)$")
HEALTH_TIMEOUT = 3
CATALOG_REFRESH_SECONDS = 60
STATUS_REFRESH_SECONDS = 60
# The automatic Elo leaderboard track is off unless ELO_ENABLED=1.
ELO_ENABLED = os.environ.get("ELO_ENABLED", "0") == "1"
MATCH_SLOTS = ("custom", "elo") if ELO_ENABLED else ("custom",)
# Custom matches run in parallel lanes (each with its own simulator ports);
# a bot still only ever plays one match at a time.
CUSTOM_LANES = max(1, int(os.environ.get("CUSTOM_LANES", "3")))
LANE_PORT_STEP = 50     # each match uses port..port+2, and its proxies port+32
CUSTOM_QUEUE_LIMIT = 100
REPLAY_PAGE_SIZE = 20

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", secrets.token_hex(32))
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")
state_lock = threading.RLock()
background_lock = threading.Lock()
background_threads = {}
catalog = []
bot_statuses = {}
catalog_state = "loading"
catalog_message = "Reading the participant sheet"
catalog_checked_at = None
last_status_refresh = 0
matches_recovered = False
match_workers = {}
next_elo_pair_attempt = 0
MATCH_MAX_SECONDS = int(os.environ.get("MATCH_MAX_SECONDS", "420"))


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def normalize(value):
    return re.sub(r"[^a-z0-9]+", "", str(value).casefold())


def entry_pair_key(value):
    match = ENTRY_PAIR_PATTERN.fullmatch(str(value).strip())
    if match:
        first, second = sorted(normalize(part.strip()) for part in match.groups())
        if first and second:
            return f"team:{first}_{second}"
    return f"participant:{normalize(value)}"


def sheet_export_url(sheet_url):
    parsed = urlsplit(sheet_url)
    match = re.search(r"/spreadsheets/d/([^/]+)", parsed.path)
    if not match:
        raise ValueError("BOT_SHEET_URL must be a Google Sheets URL")
    query = parse_qs(parsed.query, keep_blank_values=True)
    fragment = parse_qs(parsed.fragment, keep_blank_values=True)
    gid = (query.get("gid") or fragment.get("gid") or [None])[0]
    if not gid:
        raise ValueError("BOT_SHEET_URL must include a sheet tab gid")
    params = {"format": "csv", "gid": gid}
    resource_key = (query.get("resourcekey") or [None])[0]
    if resource_key:
        params["resourcekey"] = resource_key
    return (
        f"https://docs.google.com/spreadsheets/d/{match.group(1)}/export?"
        f"{urlencode(params)}"
    )


def sheet_location():
    parsed = urlsplit(SHEET_URL)
    match = re.search(r"/spreadsheets/d/([^/]+)", parsed.path)
    sheet_id = os.environ.get("BOT_SHEET_ID") or (match.group(1) if match else None)
    query = parse_qs(parsed.query, keep_blank_values=True)
    fragment = parse_qs(parsed.fragment, keep_blank_values=True)
    gid = os.environ.get("BOT_SHEET_GID") or (query.get("gid") or fragment.get("gid") or [None])[0]
    if not sheet_id or not gid:
        raise ValueError("Set BOT_SHEET_URL or both BOT_SHEET_ID and BOT_SHEET_GID")
    return sheet_id, str(gid)


def find_column(headers, predicate, description, required=True):
    matches = [header for header in headers if predicate(normalize(header))]
    if not matches and not required:
        return None
    if len(matches) != 1:
        raise ValueError(f"Sheet needs one unambiguous {description} column")
    return matches[0]


def parse_timestamp(value):
    value = (value or "").strip()
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).astimezone()
    except ValueError:
        pass
    for fmt in (
        "%m/%d/%Y %H:%M:%S",
        "%m/%d/%Y %I:%M:%S %p",
        "%m/%d/%Y %I:%M %p",
        "%d/%m/%Y %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
    ):
        try:
            return datetime.strptime(value, fmt).astimezone()
        except ValueError:
            continue
    return None


def affirmative(value):
    value = normalize(value)
    return (
        value in {"yes", "y", "true", "checked", "agree", "iagree"}
        or value.startswith("yes")
        or "statusok" in value
    )


def read_registry_rows():
    """The local CSV registry, created with the expected headers if missing."""
    path = Path(REGISTRY_CSV).expanduser()
    with registry_lock:
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "w", newline="", encoding="utf-8") as fh:
                csv.writer(fh).writerow(REGISTRY_HEADERS)
        with open(path, newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh)
            rows = list(reader)
            return list(reader.fieldnames or REGISTRY_HEADERS), rows


def read_sheet_rows():
    if REGISTRY_CSV:
        return read_registry_rows()
    credential_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if credential_path:
        try:
            from google.auth.transport.requests import AuthorizedSession
            from google.oauth2 import service_account
        except ImportError as exc:
            raise ValueError("Install requirements to use private Google Sheets access") from exc
        sheet_id, gid = sheet_location()
        credentials = service_account.Credentials.from_service_account_file(
            credential_path,
            scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"],
        )
        session = AuthorizedSession(credentials)
        base = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}"
        metadata = session.get(base, params={"fields": "sheets.properties(sheetId,title)"}, timeout=15)
        if metadata.status_code in {401, 403}:
            raise ValueError("Google Sheets access denied; share the sheet with the service account as Editor")
        metadata.raise_for_status()
        sheet = next(
            (entry["properties"] for entry in metadata.json().get("sheets", [])
             if str(entry.get("properties", {}).get("sheetId")) == gid),
            None,
        )
        if sheet is None:
            raise ValueError("The configured Google Sheet tab was not found")
        range_name = quote(f"'{sheet['title']}'", safe="")
        values_response = session.get(
            f"{base}/values/{range_name}",
            params={"valueRenderOption": "FORMATTED_VALUE"},
            timeout=15,
        )
        if values_response.status_code in {401, 403}:
            raise ValueError("Google Sheets access denied; share the sheet with the service account as Editor")
        values_response.raise_for_status()
        values = values_response.json().get("values", [])
        if not values:
            return [], []
        headers = values[0]
        rows = [
            {header: row[index] if index < len(row) else "" for index, header in enumerate(headers)}
            for row in values[1:]
        ]
        return headers, rows

    try:
        response = requests.get(sheet_export_url(SHEET_URL), timeout=15)
    except requests.RequestException:
        raise
    if response.status_code in {401, 403}:
        raise ValueError(
            "The Sheet is private. Set GOOGLE_APPLICATION_CREDENTIALS and share it with that service account as Editor."
        )
    response.raise_for_status()
    if "text/html" in response.headers.get("content-type", "").casefold():
        raise ValueError("The participant sheet is not available as CSV")
    content = response.content.decode("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(content, newline="")))
    return list(rows[0]) if rows else [], rows


def read_sheet_catalog():
    headers, rows = read_sheet_rows()
    if not rows:
        raise ValueError("The participant sheet has no responses")

    name_column = find_column(
        headers,
        lambda value: value in {
            "name", "name1name2", "participantname", "studentname",
            "fullname", "yourname",
        },
        "participant name",
    )
    endpoint_column = find_column(
        headers,
        lambda value: "endpoint" in value or "publicbaseurl" in value,
        "public endpoint",
    )
    health_column = find_column(
        headers,
        lambda value: "health" in value and "status" in value,
        "health confirmation",
    )
    consent_column = find_column(
        headers,
        lambda value: "consent" in value or "understand" in value,
        "consent confirmation",
    )
    timestamp_column = find_column(
        headers,
        lambda value: "timestamp" in value,
        "response timestamp",
        required=False,
    )
    token_column = find_column(
        headers,
        lambda value: "token" in value,
        "API token",
    )
    submission_column = find_column(
        headers,
        lambda value: "submission" in value
        and ("identifier" in value or value.endswith("id")),
        "submission identifier",
        required=False,
    )

    identified = []
    timestamps = []
    for index, row in enumerate(rows):
        name = (row.get(name_column) or "").strip()
        if not name:
            continue
        timestamp = parse_timestamp(row.get(timestamp_column)) if timestamp_column else None
        identified.append((index, row, entry_pair_key(name), timestamp))
        timestamps.append(timestamp)

    use_timestamps = bool(timestamp_column) and all(item is not None for item in timestamps)
    latest = {}
    for index, row, key, timestamp in identified:
        order = (timestamp, index) if use_timestamps else (index,)
        previous = latest.get(key)
        if previous is None or order > previous[0]:
            latest[key] = (order, row, key)

    bots = []
    for _, row, participant_key in sorted(latest.values(), key=lambda item: item[1].get(name_column, "").casefold()):
        health_answer = (row.get(health_column) or "").strip()
        consent_answer = (row.get(consent_column) or "").strip()
        consent_ok = affirmative(consent_answer) or (
            "understand" in normalize(consent_answer)
            and "agent" in normalize(consent_answer)
        )
        if not affirmative(health_answer) or not consent_ok:
            continue
        name = (row.get(name_column) or "").strip()
        endpoint = (row.get(endpoint_column) or "").strip().rstrip("/")
        token = (row.get(token_column) or "").strip()
        submission_id = (row.get(submission_column) or "").strip() if submission_column else ""
        if endpoint.endswith("/health"):
            endpoint = endpoint[:-len("/health")].rstrip("/")
        if not endpoint.startswith(("https://", "http://")):
            continue
        bot_id = participant_key
        display_name = f"{name} ({submission_id})" if submission_id else name
        bots.append({
            "id": bot_id,
            "name": display_name,
            "endpoint": endpoint,
            "token": token,
        })
    return bots


def column_name(number):
    result = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        result = chr(65 + remainder) + result
    return result


def append_sheet_entry(username, submission_id, endpoint, token):
    credential_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if not credential_path and not REGISTRY_CSV:
        raise ValueError("Set BOT_REGISTRY_CSV, or GOOGLE_APPLICATION_CREDENTIALS to a service-account key")
    headers, _ = read_sheet_rows()
    name_column = find_column(
        headers,
        lambda value: value in {"name", "name1name2", "participantname", "studentname", "fullname", "yourname"},
        "participant name",
    )
    endpoint_column = find_column(
        headers,
        lambda value: "endpoint" in value or "publicbaseurl" in value,
        "public endpoint",
    )
    health_column = find_column(
        headers,
        lambda value: "health" in value and "status" in value,
        "health confirmation",
    )
    consent_column = find_column(
        headers,
        lambda value: "consent" in value or "understand" in value,
        "consent confirmation",
    )
    timestamp_column = find_column(
        headers,
        lambda value: "timestamp" in value,
        "response timestamp",
        required=False,
    )
    token_column = find_column(headers, lambda value: "token" in value, "API token")
    submission_column = find_column(
        headers,
        lambda value: "submission" in value
        and ("identifier" in value or value.endswith("id")),
        "submission identifier",
        required=False,
    )
    values = {
        name_column: username,
        endpoint_column: endpoint,
        health_column: "Yes",
        consent_column: "Yes, I understand my agent will play remotely from my machine, and tournament standings and replay logs may be shared with participants",
        token_column: token,
    }
    if timestamp_column:
        values[timestamp_column] = datetime.now().astimezone().isoformat(timespec="seconds")
    if submission_column:
        values[submission_column] = submission_id
    row = [values.get(header, "") for header in headers]

    if REGISTRY_CSV:
        with registry_lock, open(Path(REGISTRY_CSV).expanduser(), "a", newline="",
                                 encoding="utf-8") as fh:
            csv.writer(fh).writerow(row)
        return
    try:
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2 import service_account
    except ImportError as exc:
        raise ValueError("Install requirements to submit Sheet entries") from exc
    sheet_id, gid = sheet_location()
    credentials = service_account.Credentials.from_service_account_file(
        credential_path,
        scopes=["https://www.googleapis.com/auth/spreadsheets"],
    )
    session_client = AuthorizedSession(credentials)
    base = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}"
    metadata = session_client.get(base, params={"fields": "sheets.properties(sheetId,title)"}, timeout=15)
    if metadata.status_code in {401, 403}:
        raise ValueError("Google Sheets write access denied; share the sheet with the service account as Editor")
    metadata.raise_for_status()
    sheet = next(
        (entry["properties"] for entry in metadata.json().get("sheets", [])
         if str(entry.get("properties", {}).get("sheetId")) == gid),
        None,
    )
    if sheet is None:
        raise ValueError("The configured Google Sheet tab was not found")
    last_column = column_name(len(headers))
    range_name = quote(f"'{sheet['title']}'!A:{last_column}", safe="")
    response = session_client.post(
        f"{base}/values/{range_name}:append",
        params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
        json={"values": [row]},
        timeout=20,
    )
    if response.status_code in {401, 403}:
        raise ValueError("Google Sheets write access denied; share the sheet with the service account as Editor")
    response.raise_for_status()


def parse_entry_username(username):
    match = ENTRY_PAIR_PATTERN.fullmatch((username or "").strip())
    if not match:
        return None
    name1, name2 = (part.strip() for part in match.groups())
    if not normalize(name1) or not normalize(name2) or normalize(name1) == normalize(name2):
        return None
    return name1, name2


def is_logged_in():
    return bool(session.get("username"))


def connect_db():
    INSTANCE.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DATABASE, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute(
        """CREATE TABLE IF NOT EXISTS bot_ratings (
            bot_id TEXT PRIMARY KEY,
            rating REAL NOT NULL DEFAULT 1000,
            wins INTEGER NOT NULL DEFAULT 0,
            draws INTEGER NOT NULL DEFAULT 0,
            losses INTEGER NOT NULL DEFAULT 0
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS matches (
            queue_order INTEGER PRIMARY KEY AUTOINCREMENT,
            id TEXT NOT NULL UNIQUE,
            slot TEXT NOT NULL,
            mode TEXT NOT NULL,
            team1_id TEXT NOT NULL,
            team1_name TEXT NOT NULL,
            team2_id TEXT NOT NULL,
            team2_name TEXT NOT NULL,
            status TEXT NOT NULL,
            accepted_at TEXT NOT NULL,
            started_at TEXT,
            ended_at TEXT,
            score1 INTEGER,
            score2 INTEGER,
            rated INTEGER NOT NULL DEFAULT 0,
            rating_before1 REAL,
            rating_before2 REAL,
            rating_delta1 REAL,
            rating_delta2 REAL,
            replay_path TEXT,
            log_path TEXT,
            error TEXT
        )"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS match_requesters (
            match_id TEXT PRIMARY KEY,
            bot_id TEXT NOT NULL
        )"""
    )
    db.execute("CREATE INDEX IF NOT EXISTS match_requesters_bot ON match_requesters (bot_id)")
    db.execute(
        """CREATE TABLE IF NOT EXISTS slots (
            name TEXT PRIMARY KEY,
            match_id TEXT
        )"""
    )
    db.executemany(
        "INSERT OR IGNORE INTO slots (name, match_id) VALUES (?, NULL)",
        [("custom",), ("elo",)],
    )
    db.commit()
    return db


@contextmanager
def database():
    db = connect_db()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def ensure_rating_rows(bots):
    with database() as db:
        db.executemany(
            "INSERT OR IGNORE INTO bot_ratings (bot_id) VALUES (?)",
            [(bot["id"],) for bot in bots],
        )


def probe_health(bot):
    bot_id, health, _, _ = check_bot_for_match(bot)
    return bot_id, health


def refresh_catalog():
    global catalog, catalog_state, catalog_message, catalog_checked_at
    try:
        bots = read_sheet_catalog()
        ensure_rating_rows(bots)
        with state_lock:
            old_statuses = bot_statuses.copy()
            old_bots = {bot["id"]: bot for bot in catalog}
            catalog = bots
            catalog_state = "ready"
            catalog_message = "Participant catalog is current"
            catalog_checked_at = now_iso()
            bot_statuses.clear()
            for bot in bots:
                previous = old_bots.get(bot["id"], {})
                unchanged = all(previous.get(key) == bot.get(key) for key in ("endpoint", "token"))
                bot_statuses[bot["id"]] = (
                    old_statuses.get(bot["id"], {"status": "checking", "checked_at": None})
                    if unchanged else {"status": "checking", "checked_at": None}
                )
    except Exception as exc:
        with state_lock:
            catalog_state = "error" if not catalog else "stale"
            catalog_message = str(exc) if isinstance(exc, ValueError) else (
                f"Could not refresh participant catalog ({type(exc).__name__})"
            )
            catalog_checked_at = now_iso()


def refresh_statuses():
    global last_status_refresh
    with state_lock:
        bots = list(catalog)
    if not bots:
        return
    with ThreadPoolExecutor(max_workers=min(12, len(bots))) as pool:
        futures = {pool.submit(probe_health, bot): bot for bot in bots}
        results = []
        for future in as_completed(futures):
            try:
                results.append(future.result())
            except Exception as exc:
                app.logger.warning("Bot check failed (%s); will retry", type(exc).__name__)
                results.append((futures[future]["id"], {
                    "status": "incompatible", "checked_at": now_iso(),
                }))
    with state_lock:
        current = {bot["id"]: bot for bot in catalog}
        checked = {bot["id"]: bot for bot in bots}
        for bot_id, status in results:
            if bot_id in current and all(
                current[bot_id].get(key) == checked[bot_id].get(key)
                for key in ("endpoint", "token")
            ):
                bot_statuses[bot_id] = status
        last_status_refresh = time.time()


def background_worker(refresh, interval):
    while True:
        try:
            refresh()
        except Exception as exc:
            app.logger.warning("Background refresh failed (%s); will retry", type(exc).__name__)
        time.sleep(interval)


def start_background_worker():
    with background_lock:
        for name, refresh, interval in (
            ("sheet-catalog", refresh_catalog, CATALOG_REFRESH_SECONDS),
            ("bot-status", refresh_statuses, STATUS_REFRESH_SECONDS),
        ):
            thread = background_threads.get(name)
            if thread is not None and thread.is_alive():
                continue
            thread = threading.Thread(
                target=background_worker, args=(refresh, interval), name=name, daemon=True,
            )
            thread.start()
            background_threads[name] = thread


def engine_config():
    root_value = os.environ.get("FOOTBALL_ENGINE_ROOT")
    if not root_value:
        return None, "Set FOOTBALL_ENGINE_ROOT to the round-robin engine checkout"
    root = Path(root_value).expanduser().resolve()
    required = (
        root / "a3.py",
        root / "tournament" / "run.py",
        root / "tournament" / "remote_agent.py",
        root / "tournament" / "tournament.conf",
    )
    if not all(path.is_file() for path in required):
        return None, "The configured match engine checkout is incomplete"
    server_candidates = (
        root / "scripts" / "rcssserver" / "rcssserver",
        root / "scripts" / "rcssserver" / "squashfs-root" / "AppRun",
    )
    proxy_candidates = (
        root / "scripts" / "proxy" / "sample_player",
        root / "scripts" / "proxy" / "sample_player.AppImage",
    )
    if not any(path.is_file() for path in server_candidates) or not any(
        path.exists() for path in proxy_candidates
    ):
        return None, "The configured match engine binaries are missing"
    python_value = os.environ.get("FOOTBALL_ENGINE_PYTHON")
    if python_value:
        # Keep the virtualenv's bin path intact. Resolving its python symlink
        # points at the base interpreter and drops the virtualenv packages.
        python = Path(python_value).expanduser().absolute()
    else:
        candidates = (root / ".venv" / "bin" / "python", root / ".venv" / "Scripts" / "python.exe")
        python = next((path for path in candidates if path.is_file()), Path(sys.executable))
    if not python.is_file():
        return None, "The configured match engine Python interpreter is missing"
    try:
        base_port = int(os.environ.get("MATCH_PORT", "6200"))
        ports = {
            "custom": int(os.environ.get("MATCH_CUSTOM_PORT", str(base_port))),
            "elo": int(os.environ.get("MATCH_ELO_PORT", str(base_port + 10))),
        }
    except ValueError:
        return None, "Match track ports must be integers"
    if any(port < 1 or port > 65533 for port in ports.values()):
        return None, "Each match track needs a base port between 1 and 65533"
    if abs(ports["custom"] - ports["elo"]) < 3:
        return None, "Custom and Elo match tracks need non-overlapping three-port ranges"
    return {
        "root": root,
        "python": python,
        "config": Path(os.environ.get("FOOTBALL_ENGINE_CONF", required[3])).expanduser().resolve(),
        "team_size": int(os.environ.get("MATCH_TEAM_SIZE", "5")),
        "half_time": int(os.environ.get("MATCH_HALF_TIME", "75")),
        "timeout": MATCH_MAX_SECONDS,
        "ports": ports,
    }, "Round-robin match engine ready"


def replay_for_match(row):
    # timed-out matches keep their partial replay
    if row["status"] not in ("completed", "timed_out") or not row["replay_path"]:
        return None
    replay = Path(row["replay_path"]).resolve()
    if replay.parent != REPLAY_DIR.resolve() or not replay.is_file():
        return None
    return replay


def match_public_view(row):
    replay_available = replay_for_match(row) is not None
    return {
        "id": row["id"],
        "mode": row["mode"],
        "team1": row["team1_name"],
        "team2": row["team2_name"],
        "status": row["status"],
        "accepted_at": row["accepted_at"],
        "started_at": row["started_at"],
        "ended_at": row["ended_at"],
        "score1": row["score1"],
        "score2": row["score2"],
        "rated": bool(row["rated"]),
        "rating_delta1": row["rating_delta1"],
        "rating_delta2": row["rating_delta2"],
        "replay_url": f"/replays/{row['id']}" if replay_available else None,
        "error": row["error"],
    }


def public_state():
    with state_lock:
        bots = list(catalog)
        statuses = dict(bot_statuses)
        sheet_state = {
            "status": catalog_state,
            "message": catalog_message,
            "checked_at": catalog_checked_at,
        }
    engine, engine_message = engine_config()
    with database() as db:
        busy = busy_bot_ids(db)
        ratings = {
            row["bot_id"]: dict(row)
            for row in db.execute("SELECT * FROM bot_ratings")
        }
        slots = {}
        for slot in db.execute("SELECT name, match_id FROM slots"):
            match = db.execute(
                """SELECT * FROM matches WHERE slot = ? AND status IN ('queued', 'running')
                ORDER BY CASE status WHEN 'running' THEN 0 ELSE 1 END, queue_order LIMIT 1""",
                (slot["name"],),
            ).fetchone()
            slots[slot["name"]] = {
                "state": match["status"] if match else "free",
                "match": match_public_view(match) if match else None,
            }
        queued_rows = db.execute(
            "SELECT * FROM matches WHERE status = 'queued' ORDER BY queue_order"
        ).fetchall()
        running_rows = db.execute(
            "SELECT * FROM matches WHERE slot = 'custom' AND status = 'running' ORDER BY started_at"
        ).fetchall()
        recent_rows = db.execute(
            "SELECT * FROM matches ORDER BY queue_order DESC LIMIT 12"
        ).fetchall()
    safe_bots = []
    for bot in bots:
        rating = ratings.get(bot["id"], {})
        health = statuses.get(bot["id"], {"status": "checking", "checked_at": None})
        safe_bots.append({
            "id": bot["id"],
            "name": bot["name"],
            "status": health["status"],
            "busy": bot["id"] in busy,
            "checked_at": health["checked_at"],
            "rating": round(float(rating.get("rating", 1000))),
            "wins": int(rating.get("wins", 0)),
            "draws": int(rating.get("draws", 0)),
            "losses": int(rating.get("losses", 0)),
        })
    safe_bots.sort(key=lambda bot: (-bot["rating"], bot["name"].casefold()))
    queue = []
    custom_position = 0
    for row in queued_rows:
        match = match_public_view(row)
        if row["slot"] == "custom":
            custom_position += 1
            match["queue_position"] = custom_position
        queue.append(match)
    return {
        "catalog": sheet_state,
        "bots": safe_bots,
        "engine": {
            "available": engine is not None,
            "message": engine_message,
        },
        "slots": slots,
        "running": [match_public_view(row) for row in running_rows],
        "lanes": CUSTOM_LANES,
        "queue": queue,
        "matches": [match_public_view(row) for row in recent_rows],
    }


def busy_bot_ids(db, running_only=False):
    statuses = "status = 'running'" if running_only else "status IN ('queued', 'running')"
    rows = db.execute(f"SELECT team1_id, team2_id FROM matches WHERE {statuses}").fetchall()
    return {row["team1_id"] for row in rows} | {row["team2_id"] for row in rows}


def reserve_match(mode, first, second, requester=None):
    match_id = uuid.uuid4().hex
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        slot = db.execute("SELECT match_id FROM slots WHERE name = ?", (mode,)).fetchone()
        if slot is None:
            return None, "Choose a valid match track."
        if mode == "custom":
            queued = db.execute("SELECT count(*) FROM matches WHERE slot = 'custom' AND status = 'queued'").fetchone()[0]
            if queued >= CUSTOM_QUEUE_LIMIT:
                return None, "The Custom queue is full. Try again after a match finishes."
        else:
            if slot["match_id"]:
                return None, "This match slot is occupied. Try again when it is free."
            busy = busy_bot_ids(db)
            if first["id"] in busy or second["id"] in busy:
                return None, "A selected bot is already reserved for a queued or running match. Choose two idle bots."
        db.execute(
            """INSERT INTO matches (
                id, slot, mode, team1_id, team1_name, team2_id, team2_name,
                status, accepted_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?)""",
            (match_id, mode, mode, first["id"], first["name"], second["id"], second["name"], now_iso()),
        )
        if requester:
            db.execute("INSERT INTO match_requesters (match_id, bot_id) VALUES (?, ?)", (match_id, requester))
        db.execute("UPDATE slots SET match_id = COALESCE(match_id, ?) WHERE name = ?", (match_id, mode))
    return match_id, None


def pair_next_elo_match():
    global next_elo_pair_attempt
    now = time.monotonic()
    if now < next_elo_pair_attempt:
        return None

    engine, _ = engine_config()
    if engine is None:
        next_elo_pair_attempt = now + 5
        return None

    with state_lock:
        eligible = [
            dict(bot) for bot in catalog
            if bot_statuses.get(bot["id"], {}).get("status") == "reachable"
        ]
    if len(eligible) < 2:
        next_elo_pair_attempt = now + 5
        return None

    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        slot = db.execute("SELECT match_id FROM slots WHERE name = 'elo'").fetchone()
        if not slot or slot["match_id"]:
            return None
        busy = busy_bot_ids(db)
        eligible = [bot for bot in eligible if bot["id"] not in busy]
    if len(eligible) < 2:
        next_elo_pair_attempt = now + 5
        return None

    first, second = random.sample(eligible, 2)
    next_elo_pair_attempt = now + 5
    for bot in (first, second):
        bot_id, health, ready, reason = check_bot_for_match(bot)
        with state_lock:
            bot_statuses[bot_id] = health
        if not ready:
            return None

    match_id, _ = reserve_match("elo", first, second)
    return match_id


def check_bot_for_match(bot):
    health = {"status": "incompatible", "checked_at": now_iso()}
    token = bot.get("token")
    if not isinstance(token, str) or not token.strip():
        return bot["id"], health, False, "token_missing"
    headers = {"Authorization": f"Bearer {token}"}
    checks = ((requests.get, "/health", HEALTH_TIMEOUT), (requests.post, "/v1/check", 5))
    for method, path, timeout in checks:
        kwargs = {"headers": headers, "timeout": timeout, "allow_redirects": False}
        if path == "/v1/check":
            kwargs["json"] = {"protocol_version": PROTOCOL_VERSION}
        try:
            response = method(bot["endpoint"] + path, **kwargs)
            if response.status_code in {401, 403}:
                return bot["id"], health, False, "token_rejected"
            response.raise_for_status()
            payload = response.json()
            if (
                response.status_code != 200
                or not isinstance(payload, dict)
                or payload.get("status") != "ok"
                or int(payload.get("protocol_version", -1)) != PROTOCOL_VERSION
            ):
                return bot["id"], health, False, "protocol_check_failed"
        except (ValueError, TypeError):
            return bot["id"], health, False, "protocol_check_failed"
        except requests.RequestException:
            health["status"] = "unreachable"
            reason = "health_unavailable" if path == "/health" else "protocol_check_failed"
            return bot["id"], health, False, reason
    health["status"] = "reachable"
    return bot["id"], health, True, None


def match_check_error_message(bot_name, health, reason):
    if reason == "token_missing":
        return f"{bot_name} has no API token in its latest Sheet entry. Update it with the bot server's current token."
    if reason == "token_rejected":
        return f"{bot_name}'s API token in the latest Sheet entry was rejected. Update it to match the bot server's current token."
    if reason == "health_unavailable":
        return f"{bot_name} health endpoint is {health['status']}."
    return f"{bot_name} did not pass its authenticated protocol check."


def recover_running_matches():
    with database() as db:
        running = db.execute("SELECT id FROM matches WHERE status = 'running'").fetchall()
        if running:
            ids = [row["id"] for row in running]
            db.executemany(
                "UPDATE matches SET status = 'interrupted', ended_at = ?, error = ? WHERE id = ?",
                [(now_iso(), "Site restarted while this match was running", match_id) for match_id in ids],
            )
            db.executemany(
                "UPDATE slots SET match_id = NULL WHERE match_id = ?",
                [(match_id,) for match_id in ids],
            )


def replay_team_name(name):
    """A bot's display name as a single rcg token, e.g. 'imperial_dense-dense'."""
    name = re.sub(r"\s*\(([^)]*)\)\s*$", r"-\1", str(name).strip())
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name)[:40] or "team"


def copy_replay_with_names(source, destination, team_map):
    """Copy an .rcg, putting the bots' names in place of T001/T002."""
    names = {key: replay_team_name(value) for key, value in (team_map or {}).items()}
    if len(set(names.values())) < len(names):
        names = {}
    with open(source, encoding="utf-8", errors="replace") as fh:
        lines = fh.readlines()
    for i, line in enumerate(lines):
        if names and line.startswith(("(team ", "(msg ")):
            for key, value in names.items():
                line = re.sub(rf"\b{key}\b", value, line)
            lines[i] = line
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = destination.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.writelines(lines)
    os.replace(tmp, destination)


def parse_team_map(output):
    line = next((l[len("TEAM_MAP:"):] for l in (output or "").splitlines()
                 if l.startswith("TEAM_MAP:")), None)
    try:
        return json.loads(line) if line else None
    except ValueError:
        return None


def launch_engine_match(match, lane=0):
    engine, message = engine_config()
    if engine is None:
        raise RuntimeError(message)
    with state_lock:
        by_id = {bot["id"]: bot for bot in catalog}
    team1 = by_id.get(match["team1_id"])
    team2 = by_id.get(match["team2_id"])
    if team1 is None or team2 is None:
        raise RuntimeError("A selected bot is no longer in the catalog")

    log_path = MATCH_LOG_DIR / f"{match['id']}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ)
    environment.pop("GOOGLE_APPLICATION_CREDENTIALS", None)
    environment.update({
        "FOOTBALL_ENGINE_ROOT": str(engine["root"]),
        "FOOTBALL_ENGINE_CONF": str(engine["config"]),
        "MATCH_ID": match["id"],
        "MATCH_MODE": match["mode"],
        "MATCH_TEAM1_ID": team1["id"],
        "MATCH_TEAM1_NAME": team1["name"],
        "MATCH_TEAM1_ENDPOINT": team1["endpoint"],
        "MATCH_TEAM1_TOKEN": team1["token"],
        "MATCH_TEAM2_ID": team2["id"],
        "MATCH_TEAM2_NAME": team2["name"],
        "MATCH_TEAM2_ENDPOINT": team2["endpoint"],
        "MATCH_TEAM2_TOKEN": team2["token"],
        "MATCH_TEAM_SIZE": str(engine["team_size"]),
        "MATCH_HALF_TIME": str(engine["half_time"]),
        "MATCH_PORT": str(engine["ports"][match["slot"]] + LANE_PORT_STEP * lane),
    })
    process = subprocess.Popen(
        [str(engine["python"]), str(ROOT / "engine_runner.py")],
        cwd=ROOT,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    timed_out = False
    try:
        output, _ = process.communicate(timeout=engine["timeout"])
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(process.pid, signal.SIGTERM)
            output, _ = process.communicate(timeout=10)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            output, _ = process.communicate()
    log_path.write_text(output or "", encoding="utf-8")
    if timed_out:
        # keep whatever was played: the simulator writes the replay as it goes
        partial = engine["root"] / "support" / "runtime" / "logs" / f"{match['id']}.rcg"
        kept = None
        if partial.is_file():
            kept = REPLAY_DIR / f"{match['id']}.rcg"
            copy_replay_with_names(partial, kept, parse_team_map(output))
        raise TimeoutError(str(log_path), str(kept) if kept else None)
    result_line = next(
        (line[len("RESULT_JSON:"):] for line in reversed((output or "").splitlines())
         if line.startswith("RESULT_JSON:")),
        None,
    )
    if not result_line:
        raise RuntimeError("Match engine did not return a result")
    result = json.loads(result_line)
    if process.returncode != 0 or not result.get("valid"):
        raise RuntimeError("Match engine reported an invalid match")
    source = Path(result.get("replay_path", "")).resolve()
    if not source.is_file():
        raise RuntimeError("Match engine did not create a replay")
    replay_path = REPLAY_DIR / f"{match['id']}.rcg"
    copy_replay_with_names(source, replay_path, parse_team_map(output))
    return result, str(replay_path), str(log_path)


def release_match_slot(db, match):
    db.execute(
        """UPDATE slots SET match_id = (
            SELECT id FROM matches WHERE slot = ? AND status = 'queued' ORDER BY queue_order LIMIT 1
        ) WHERE name = ? AND match_id = ?""",
        (match["slot"], match["slot"], match["id"]),
    )


def complete_match(match, result, replay_path, log_path):
    score1 = int(result["score_team1"])
    score2 = int(result["score_team2"])
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        rating_delta1 = None
        rating_delta2 = None
        rating_before1 = None
        rating_before2 = None
        if match["mode"] == "elo":
            first = db.execute("SELECT rating FROM bot_ratings WHERE bot_id = ?", (match["team1_id"],)).fetchone()
            second = db.execute("SELECT rating FROM bot_ratings WHERE bot_id = ?", (match["team2_id"],)).fetchone()
            rating_before1 = float(first["rating"] if first else 1000)
            rating_before2 = float(second["rating"] if second else 1000)
            expected1 = 1 / (1 + 10 ** ((rating_before2 - rating_before1) / 400))
            actual1 = 1 if score1 > score2 else 0.5 if score1 == score2 else 0
            actual2 = 1 - actual1
            rating_delta1 = 32 * (actual1 - expected1)
            rating_delta2 = 32 * (actual2 - (1 - expected1))
            db.execute(
                """UPDATE bot_ratings SET rating = rating + ?, wins = wins + ?, draws = draws + ?, losses = losses + ?
                WHERE bot_id = ?""",
                (rating_delta1, int(actual1 == 1), int(actual1 == 0.5), int(actual1 == 0), match["team1_id"]),
            )
            db.execute(
                """UPDATE bot_ratings SET rating = rating + ?, wins = wins + ?, draws = draws + ?, losses = losses + ?
                WHERE bot_id = ?""",
                (rating_delta2, int(actual2 == 1), int(actual2 == 0.5), int(actual2 == 0), match["team2_id"]),
            )
        db.execute(
            """UPDATE matches SET status = 'completed', ended_at = ?, score1 = ?, score2 = ?,
            rated = ?, rating_before1 = ?, rating_before2 = ?, rating_delta1 = ?, rating_delta2 = ?,
            replay_path = ?, log_path = ?, error = NULL WHERE id = ?""",
            (now_iso(), score1, score2, int(match["mode"] == "elo"), rating_before1, rating_before2,
             rating_delta1, rating_delta2, replay_path, log_path, match["id"]),
        )
        release_match_slot(db, match)


def fail_match(match, status, error, log_path=None, replay_path=None):
    with database() as db:
        db.execute(
            "UPDATE matches SET status = ?, ended_at = ?, error = ?, log_path = ?, replay_path = ? WHERE id = ?",
            (status, now_iso(), error, log_path, replay_path, match["id"]),
        )
        release_match_slot(db, match)


def claim_next_match(slot):
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        lanes = CUSTOM_LANES if slot == "custom" else 1
        running = db.execute(
            "SELECT count(*) FROM matches WHERE slot = ? AND status = 'running'", (slot,),
        ).fetchone()[0]
        if running >= lanes:
            return None
        # the earliest queued match whose two bots are both idle (a bot never
        # plays two matches at once, also across the Custom and Elo tracks)
        busy = busy_bot_ids(db, running_only=True)
        row = next((r for r in db.execute(
            "SELECT * FROM matches WHERE slot = ? AND status = 'queued' ORDER BY queue_order",
            (slot,),
        ).fetchall() if r["team1_id"] not in busy and r["team2_id"] not in busy), None)
        if row is None:
            return None
        started_at = now_iso()
        db.execute(
            "UPDATE matches SET status = 'running', started_at = ? WHERE id = ?",
            (started_at, row["id"]),
        )
        db.execute("UPDATE slots SET match_id = ? WHERE name = ?", (row["id"], slot))
        return {**dict(row), "status": "running", "started_at": started_at}


def check_queued_match(match):
    with state_lock:
        bots = {bot["id"]: dict(bot) for bot in catalog}
    for bot_id in (match["team1_id"], match["team2_id"]):
        bot = bots.get(bot_id)
        if bot is None:
            return "A selected bot is no longer in the catalog"
        _, health, ready, reason = check_bot_for_match(bot)
        with state_lock:
            current = next((item for item in catalog if item["id"] == bot_id), None)
            if current and all(current.get(key) == bot.get(key) for key in ("endpoint", "token")):
                bot_statuses[bot_id] = health
        if not ready:
            return match_check_error_message(bot["name"], health, reason)
    return None


def match_worker_loop(slot, lane=0):
    while True:
        with state_lock:
            catalog_loaded = catalog_state != "loading"
        if not catalog_loaded:
            time.sleep(0.5)
            continue
        try:
            match = claim_next_match(slot)
        except sqlite3.OperationalError:
            app.logger.warning("Match track database busy; will retry")
            time.sleep(1)
            continue
        if match is None:
            if slot == "elo":
                pair_next_elo_match()
            time.sleep(0.5)
            continue
        try:
            error = check_queued_match(match)
            if error:
                fail_match(match, "failed", error)
                continue
            result, replay_path, log_path = launch_engine_match(match, lane)
            complete_match(match, result, replay_path, log_path)
        except TimeoutError as exc:
            log_path, partial = (list(exc.args) + [None, None])[:2]
            fail_match(match, "timed_out", "Match exceeded the maximum runtime", log_path, partial)
        except Exception as exc:
            failure_log = MATCH_LOG_DIR / f"{match['id']}.log"
            fail_match(match, "failed", f"Match runner failed ({type(exc).__name__})", str(failure_log))


def start_match_worker():
    global matches_recovered
    with background_lock:
        if not matches_recovered:
            recover_running_matches()
            matches_recovered = True
        for slot in MATCH_SLOTS:
            for lane in range(CUSTOM_LANES if slot == "custom" else 1):
                key = f"{slot}#{lane}"
                thread = match_workers.get(key)
                if thread is not None and thread.is_alive():
                    continue
                thread = threading.Thread(
                    target=match_worker_loop, args=(slot, lane), name=f"match-{key}", daemon=True,
                )
                thread.start()
                match_workers[key] = thread


@app.get("/")
def home():
    return render_template("index.html", elo_enabled=ELO_ENABLED)


@app.get("/api/state")
def api_state():
    if not is_logged_in():
        return jsonify({"error": "Sign in to continue"}), 401
    start_background_worker()
    start_match_worker()
    return jsonify(public_state())


@app.get("/api/auth/session")
def auth_session():
    return jsonify({
        "authenticated": is_logged_in(),
        "username": session.get("username"),
        "name1": session.get("name1"),
        "name2": session.get("name2"),
    })


@app.post("/api/auth/login")
def auth_login():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    names = parse_entry_username(username)
    if not names or not secrets.compare_digest(password, DUMMY_LOGIN_PASSWORD):
        return jsonify({"error": "Use name1_name2 from the participant sheet and the site password"}), 401
    session.clear()
    session["username"] = username
    session["name1"], session["name2"] = names
    return jsonify({"authenticated": True, "username": username})


@app.post("/api/auth/logout")
def auth_logout():
    session.clear()
    return jsonify({"authenticated": False})


@app.post("/api/bot-status/refresh")
def refresh_bot_status_api():
    if not is_logged_in():
        return jsonify({"error": "Sign in to continue"}), 401
    refresh_catalog()
    refresh_statuses()
    return jsonify(public_state())


@app.post("/api/entries")
def submit_entry():
    if not is_logged_in():
        return jsonify({"error": "Sign in to continue"}), 401
    data = request.get_json(silent=True) or {}
    name1 = str(data.get("name1", "")).strip()
    name2 = str(data.get("name2", "")).strip()
    if (name1, name2) != (session.get("name1"), session.get("name2")):
        return jsonify({"error": "Names must match the signed-in team"}), 403
    if not data.get("health_confirmation") or not data.get("consent"):
        return jsonify({"error": "Confirm endpoint health and replay sharing consent"}), 400
    submission_id = str(data.get("submission_id", "")).strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,23}", submission_id):
        return jsonify({"error": "Use a short version label such as v1 or v2"}), 400
    endpoint = str(data.get("endpoint", "")).strip().rstrip("/")
    token = str(data.get("token", "")).strip()
    parsed_endpoint = urlsplit(endpoint)
    if parsed_endpoint.scheme not in {"http", "https"} or not parsed_endpoint.netloc or parsed_endpoint.username or parsed_endpoint.password:
        return jsonify({"error": "Enter a valid public HTTP or HTTPS endpoint"}), 400
    if endpoint.endswith("/health"):
        endpoint = endpoint[:-len("/health")].rstrip("/")
    if not token:
        return jsonify({"error": "API token is required"}), 400
    username = session["username"]
    candidate = {
        "id": entry_pair_key(username),
        "name": username,
        "endpoint": endpoint,
        "token": token,
    }
    _, health, ready, reason = check_bot_for_match(candidate)
    if not ready:
        with state_lock:
            bot_statuses[candidate["id"]] = health
        return jsonify({"error": match_check_error_message(candidate["name"], health, reason)}), 409
    try:
        append_sheet_entry(username, submission_id, endpoint, token)
    except (OSError, requests.RequestException, ValueError) as exc:
        return jsonify({"error": str(exc) if isinstance(exc, ValueError) else "Could not write the participant sheet"}), 503
    refresh_catalog()
    with state_lock:
        bot_statuses[candidate["id"]] = health
    return jsonify({
        "message": "Entry submitted. This is now the latest endpoint for your team pair.",
        "bot_id": candidate["id"],
    }), 201


@app.post("/api/matches")
def submit_match():
    if not is_logged_in():
        return jsonify({"error": "Sign in to continue"}), 401
    data = request.get_json(silent=True) or {}
    mode = data.get("mode")
    if mode == "elo":
        return jsonify({"error": "Leaderboard matches are selected automatically by the server."}), 409
    if mode != "custom":
        return jsonify({"error": "Choose a valid match slot"}), 400
    team1_id = data.get("team1")
    team2_id = data.get("team2")
    if not team1_id or not team2_id or team1_id == team2_id:
        return jsonify({"error": "Choose two different bots"}), 400
    engine, engine_message = engine_config()
    if engine is None:
        return jsonify({"error": engine_message}), 503
    with state_lock:
        by_id = {bot["id"]: bot for bot in catalog}
    first = by_id.get(team1_id)
    second = by_id.get(team2_id)
    if first is None or second is None:
        return jsonify({"error": "A selected bot is no longer in the catalog"}), 400
    results = [check_bot_for_match(first), check_bot_for_match(second)]
    with state_lock:
        for bot_id, status, _, _ in results:
            bot_statuses[bot_id] = status
    failed = [result for result in results if not result[2]]
    if failed:
        reasons = [
            match_check_error_message(by_id[bot_id]["name"], status, reason)
            for bot_id, status, _, reason in failed
        ]
        return jsonify({
            "error": " ".join(reasons),
            "unavailable_bots": [bot_id for bot_id, _, _, _ in failed],
        }), 409
    match_id, error = reserve_match(mode, first, second, entry_pair_key(session["username"]))
    if error:
        return jsonify({"error": error}), 409
    with database() as db:
        position = db.execute(
            """SELECT count(*) FROM matches WHERE slot = 'custom' AND status = 'queued'
            AND queue_order <= (SELECT queue_order FROM matches WHERE id = ?)""",
            (match_id,),
        ).fetchone()[0]
    start_match_worker()
    return jsonify({"match_id": match_id, "status": "queued", "queue_position": position or None}), 202


@app.get("/api/replays")
def replay_history():
    if not is_logged_in():
        return jsonify({"error": "Sign in to continue"}), 401
    scope = request.args.get("scope", "mine")
    try:
        page = int(request.args.get("page", "1"))
    except ValueError:
        return jsonify({"error": "Choose a valid replay page"}), 400
    if scope not in {"mine", "all"} or not 1 <= page <= 1000000:
        return jsonify({"error": "Choose a valid replay scope and page"}), 400
    filters = "m.status IN ('completed', 'timed_out') AND m.replay_path IS NOT NULL"
    parameters = []
    if scope == "mine":
        bot_id = entry_pair_key(session["username"])
        filters += " AND (m.team1_id = ? OR m.team2_id = ? OR r.bot_id = ?)"
        parameters.extend([bot_id, bot_id, bot_id])
    with database() as db:
        rows = db.execute(
            f"""SELECT m.* FROM matches m LEFT JOIN match_requesters r ON r.match_id = m.id
            WHERE {filters} ORDER BY m.queue_order DESC LIMIT ? OFFSET ?""",
            [*parameters, REPLAY_PAGE_SIZE + 1, (page - 1) * REPLAY_PAGE_SIZE],
        ).fetchall()
    return jsonify({
        "matches": [match_public_view(row) for row in rows[:REPLAY_PAGE_SIZE]],
        "page": page,
        "has_more": len(rows) > REPLAY_PAGE_SIZE,
        "scope": scope,
    })


VIEWER_DIR = INSTANCE / "viewer"          # a working copy of gibbs + converted replays
viewer_lock = threading.Lock()
_a3_runtime = None


def a3_runtime():
    """The runtime's a3.py, for its rcg -> gibbs replay converter."""
    global _a3_runtime
    if _a3_runtime is None:
        spec = importlib.util.spec_from_file_location(
            "league_a3_runtime", ROOT / "support" / "runtime" / "a3.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _a3_runtime = module
    return _a3_runtime


@app.get("/watch/<match_id>")
def watch_replay(match_id):
    """Convert a match's .rcg for the gibbs viewer (once) and open it."""
    if not is_logged_in():
        return redirect("/")
    if not re.fullmatch(r"[0-9a-f]{32}", match_id):
        return jsonify({"error": "Replay not available"}), 404
    with database() as db:
        row = db.execute(
            "SELECT replay_path, status FROM matches WHERE id = ?", (match_id,)
        ).fetchone()
    replay = replay_for_match(row) if row else None
    if replay is None:
        return jsonify({"error": "Replay not available"}), 404
    a3 = a3_runtime()
    with viewer_lock:
        if not (VIEWER_DIR / "play.php").exists():
            shutil.copytree(ROOT / "gibbs", VIEWER_DIR, dirs_exist_ok=True)
            a3.patch_player_js(str(VIEWER_DIR))
        replays = VIEWER_DIR / "replays"
        replays.mkdir(exist_ok=True)
        out = replays / f"{match_id}.replay"
        if not out.exists() or out.stat().st_mtime < replay.stat().st_mtime:
            tmp = replays / f".{match_id}.converting"
            a3.to_replay(str(replay), str(tmp))
            os.replace(tmp, out)
            a3.write_index(str(VIEWER_DIR))
    return redirect(f"/viewer/play.html?f=./replays/{match_id}.replay")


@app.get("/viewer/<path:filename>")
def viewer_file(filename):
    if not is_logged_in():
        return redirect("/")
    return send_from_directory(VIEWER_DIR, filename)


@app.get("/replays/<match_id>")
def download_replay(match_id):
    if not is_logged_in():
        return jsonify({"error": "Sign in to continue"}), 401
    with database() as db:
        row = db.execute(
            "SELECT replay_path, status FROM matches WHERE id = ?", (match_id,)
        ).fetchone()
    replay = replay_for_match(row) if row else None
    if replay is None:
        return jsonify({"error": "Replay not available"}), 404
    return send_from_directory(REPLAY_DIR, replay.name, as_attachment=True, mimetype="application/octet-stream")


start_background_worker()
start_match_worker()


if __name__ == "__main__":
    app.run(
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "5000")),
        debug=False,
    )
