"""Opt-in Flask adapter for direct peer decisions and participant bootstrap.

The existing protocol-v1 bearer handler remains the only student/session runtime.
Peer authorization happens before invoking it, using a private request context;
no permanent credential is returned to a runner. SQLite commits a pending record
and quota before student code, so an interrupted operation can never run twice.
"""

from contextlib import contextmanager
import getpass
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import threading
import time
from urllib.parse import urlsplit

from flask import jsonify, request
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tournament import peer_protocol as protocol
from tournament import peer_wire as wire


DEFAULT_CENTRAL_URL = "https://ai-tournament.fenilpatel.me"
MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_RESPONSE_BYTES = 256 * 1024
MAX_CACHE_BYTES = 32 * 1024 * 1024
MAX_SDK_CACHE_BYTES = 64 * 1024 * 1024
MAX_INFLIGHT = 16
MAX_GRANT_INFLIGHT = 5
MAX_STATUS_BYTES = 64 * 1024
FIXED_BUDGET = {"match_ms": 75000, "ceiling_ms": 1000, "hard_ms": 1500, "max_cuts": 5}
# Central stamps valid_until = its clock + 15s. Allow a few seconds of skew so
# a bot slightly behind the server is not told every decision is stale.
STATUS_CLOCK_SKEW_SECONDS = 5


def _https_url(value):
    if not isinstance(value, str) or len(value) > 256:
        raise protocol.ProtocolError("invalid HTTPS URL")
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username
                or parsed.password or parsed.query or parsed.fragment
                or parsed.port not in (None, 443) or value.endswith("/")):
            raise ValueError()
        try:
            address = ipaddress.ip_address(parsed.hostname)
        except ValueError:
            address = None
        if address is not None and not address.is_global:
            raise ValueError()
    except ValueError as exc:
        raise protocol.ProtocolError("invalid HTTPS URL") from exc
    return value


def owner_directory(path):
    """Create private state storage, refusing links and another user's objects."""
    path = Path(path).expanduser().absolute()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError("state directory must be owned by the current user")
    path.chmod(0o700)
    return path


def _private_file(path):
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError("state file must be a private regular file")
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


def _json(raw):
    try:
        value = json.loads(raw, object_pairs_hook=protocol._unique_object,
                           parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if not isinstance(value, dict):
            raise ValueError()
        return value
    except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
        raise protocol.ProtocolError("invalid JSON object") from exc


def _response_json(response, maximum):
    """Bound response reads before JSON decoding, including streamed responses."""
    response.raise_for_status()
    raw = bytearray()
    for chunk in response.iter_content(chunk_size=4096):
        raw.extend(chunk)
        if len(raw) > maximum:
            raise protocol.ProtocolError("central response too large")
    return _json(bytes(raw))


class PeerSDK:
    def __init__(self, app, *, token, state_dir, central_url=DEFAULT_CENTRAL_URL,
                 clock=time.time, monotonic=time.monotonic, status_fetcher=None,
                 payload_validator=None):
        if not isinstance(token, str) or not token:
            raise ValueError("normal bearer token required")
        self.app = app
        self._token = token
        self.central_url = _https_url(central_url.rstrip("/"))
        self.state_dir = owner_directory(state_dir)
        self.database = self.state_dir / "sdk.sqlite3"
        _private_file(self.database)
        self._clock = clock
        self._monotonic = monotonic
        self._status_fetcher = status_fetcher or self._fetch_status
        self._payload_validator = payload_validator
        self._boot = secrets.token_hex(16)
        self._slots = threading.BoundedSemaphore(MAX_INFLIGHT)
        self._inflight_lock = threading.Lock()
        self._inflight = {}
        self._status_lock = threading.Lock()
        self._status = None
        self._status_deadline = 0
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS grants (
                    digest TEXT PRIMARY KEY, token TEXT NOT NULL, runner_key TEXT NOT NULL,
                    manifest TEXT NOT NULL, expires_at INTEGER NOT NULL,
                    requests INTEGER NOT NULL DEFAULT 0, bytes INTEGER NOT NULL DEFAULT 0,
                    cache_bytes INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS operations (
                    grant_id TEXT NOT NULL, sequence INTEGER NOT NULL,
                    body_sha256 TEXT NOT NULL, state TEXT NOT NULL,
                    response BLOB, status INTEGER,
                    PRIMARY KEY (grant_id, sequence)
                );
                CREATE TABLE IF NOT EXISTS players (
                    lease_id TEXT NOT NULL, player_id TEXT NOT NULL,
                    boot TEXT NOT NULL, failed INTEGER NOT NULL DEFAULT 0,
                    next_sequence INTEGER NOT NULL DEFAULT 0, busy INTEGER NOT NULL DEFAULT 0,
                    expires_at INTEGER NOT NULL,
                    last_response BLOB, last_status INTEGER,
                    PRIMARY KEY (lease_id, player_id)
                );
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(players)")}
            if "last_response" not in columns:
                db.execute("ALTER TABLE players ADD COLUMN last_response BLOB")
                db.execute("ALTER TABLE players ADD COLUMN last_status INTEGER")
        self._act = None

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def _bearer(self):
        return secrets.compare_digest(request.headers.get("Authorization", "").encode("utf-8"),
                                      ("Bearer " + self._token).encode("utf-8"))

    def _pin(self, db):
        row = db.execute("SELECT value FROM settings WHERE name='pin'").fetchone()
        if row is None:
            raise protocol.ProtocolError("SDK enrollment required")
        pin = _json(row[0])
        if pin["central_url"] != self.central_url:
            raise protocol.ProtocolError("configured central differs from enrollment")
        return pin

    def enrollment(self):
        """Return public enrollment only (no bot or runner credentials)."""
        with self._db() as db:
            return self._pin(db)

    def enroll(self, body):
        protocol._keys(body, ("bot_id", "audience", "issuer", "issuer_public_key", "central_url"))
        protocol._identifier(body["bot_id"], "bot_id")
        _https_url(body["audience"])
        if body["central_url"] != self.central_url or body["issuer"] != self.central_url:
            raise protocol.ProtocolError("central pin mismatch")
        wire.load_public(body["issuer_public_key"])
        encoded = wire.canonical(body).decode("ascii")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value FROM settings WHERE name='pin'").fetchone()
            if row is not None and row[0] != encoded:
                raise protocol.ProtocolError("enrollment pin replacement refused")
            db.execute("INSERT OR IGNORE INTO settings VALUES ('pin', ?)", (encoded,))
        return {"status": "ok", "protocol_version": 1}

    def check(self, body):
        protocol._keys(body, ("bot_id", "audience"))
        with self._db() as db:
            pin = self._pin(db)
        if any(body[field] != pin[field] for field in ("bot_id", "audience")):
            raise protocol.ProtocolError("SDK registration mismatch")
        return {"status": "ok", "protocol_version": 1}

    def _manifest(self, manifest, pin, now):
        protocol._keys(manifest, (
            "protocol_version", "match_id", "lease_id", "runner_key_id", "teams",
            "team_size", "half_time", "request_timeout", "budget", "engine_sha256",
            "issued_at", "execution_deadline", "upload_deadline",
        ))
        protocol._integer(manifest["protocol_version"], "protocol_version", 1, 1)
        for field in ("match_id", "lease_id"):
            protocol._identifier(manifest[field], field)
        for field in ("runner_key_id", "engine_sha256"):
            protocol._digest(manifest[field], field)
        for field, expected in (("team_size", 5), ("half_time", 75), ("request_timeout", 5)):
            protocol._integer(manifest[field], field, expected, expected)
        protocol._keys(manifest["budget"], FIXED_BUDGET)
        for field, expected in FIXED_BUDGET.items():
            protocol._integer(manifest["budget"][field], field, expected, expected)
        for field in ("issued_at", "execution_deadline", "upload_deadline"):
            protocol._integer(manifest[field], field, 0, 2**53 - 1)
        issued, deadline, upload = (manifest[field] for field in
                                   ("issued_at", "execution_deadline", "upload_deadline"))
        if not issued <= now < deadline or not 0 < deadline - issued <= protocol.MAX_EXECUTION_SECONDS or not 0 <= upload - deadline <= protocol.MAX_UPLOAD_GRACE_SECONDS:
            raise protocol.ProtocolError("invalid manifest deadline")
        teams = manifest["teams"]
        if not isinstance(teams, list) or len(teams) != 2:
            raise protocol.ProtocolError("invalid manifest teams")
        selected = None
        for index, team in enumerate(teams):
            protocol._keys(team, ("id", "name", "endpoint", "alias"))
            protocol._identifier(team["id"], "bot_id")
            if not isinstance(team["name"], str) or not 1 <= len(team["name"]) <= 256:
                raise protocol.ProtocolError("invalid team name")
            _https_url(team["endpoint"])
            if team["alias"] != ("T001", "T002")[index]:
                raise protocol.ProtocolError("invalid team alias")
            if team["id"] == pin["bot_id"]:
                if team["endpoint"] != pin["audience"]:
                    raise protocol.ProtocolError("manifest audience mismatch")
                selected = team
        if teams[0]["id"] == teams[1]["id"] or selected is None:
            raise protocol.ProtocolError("manifest bot mismatch")
        return selected

    def _capability(self, token, runner_key, manifest, pin, now):
        self._manifest(manifest, pin, now)
        binding = protocol.Binding(
            match_id=manifest["match_id"], lease_id=manifest["lease_id"],
            bot_id=pin["bot_id"], audience=pin["audience"],
            runner_key_id=manifest["runner_key_id"],
            manifest_sha256=hashlib.sha256(wire.canonical(manifest)).hexdigest(),
        )
        issuer_key = wire.load_public(pin["issuer_public_key"])
        if protocol.key_id(wire.load_public(runner_key)) != binding.runner_key_id:
            raise protocol.ProtocolError("runner key mismatch")
        enrollment = protocol.Enrollment(pin["bot_id"], pin["audience"], pin["issuer"],
                                         protocol.key_id(issuer_key))
        return protocol.verify_capability(
            issuer_key, token, issuer=pin["issuer"], binding=binding,
            scope=protocol.BOT_ACT, now=now, enrollment=enrollment,
        )

    def install_grant(self, body):
        protocol._keys(body, ("capability", "runner_public_key", "manifest"))
        now = int(self._clock())
        with self._db() as db:
            pin = self._pin(db)
            cap = self._capability(body["capability"], body["runner_public_key"], body["manifest"], pin, now)
            digest = hashlib.sha256(body["capability"].encode("ascii")).hexdigest()
            manifest = wire.canonical(body["manifest"]).decode("ascii")
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM grants WHERE digest=?", (digest,)).fetchone()
            if row is not None:
                if row["manifest"] != manifest or row["runner_key"] != body["runner_public_key"]:
                    raise protocol.ProtocolError("conflicting grant installation")
                return {"status": "ok"}
            # Expired capabilities cannot be reinstalled, so their tombstones can
            # be collected without reopening any action or replay window.
            expired = [row[0] for row in db.execute("SELECT digest FROM grants WHERE expires_at < ?", (now - 60,))]
            for item in expired:
                db.execute("DELETE FROM operations WHERE grant_id=?", (item,))
                db.execute("DELETE FROM grants WHERE digest=?", (item,))
            db.execute("DELETE FROM players WHERE expires_at < ?", (now - 60,))
            if db.execute("SELECT COUNT(*) FROM grants").fetchone()[0] >= 256:
                raise protocol.ProtocolError("grant storage full")
            db.execute("INSERT INTO grants(digest,token,runner_key,manifest,expires_at) VALUES (?,?,?,?,?)",
                       (digest, body["capability"], body["runner_public_key"], manifest, cap.expires_at))
        return {"status": "ok"}

    def _fetch_status(self, bot_id):
        with wire.public_session() as session:
            response = session.post(
                self.central_url + "/api/peer/bot-status",
                data=wire.canonical({"bot_id": bot_id}),
                headers={"Authorization": "Bearer " + self._token,
                         "Content-Type": "application/json"},
                timeout=3, allow_redirects=False, stream=True,
            )
            try:
                return _response_json(response, MAX_STATUS_BYTES)
            finally:
                response.close()

    def _active(self, pin, lease_id):
        with self._status_lock:
            now = self._clock()
            mono = self._monotonic()
            if self._status is None or mono >= self._status_deadline or now >= self._status["valid_until"]:
                self._status = None
                start = self._monotonic()
                status = self._status_fetcher(pin["bot_id"])
                protocol._keys(status, ("active_leases", "valid_until"))
                until = status["valid_until"]
                protocol._integer(until, "valid_until", 0, 2**53 - 1)
                now = self._clock()
                leases = status["active_leases"]
                skew = STATUS_CLOCK_SKEW_SECONDS
                if not isinstance(leases, list) or len(leases) > 256 or not now - skew < until <= now + 15 + skew:
                    raise protocol.ProtocolError("stale or invalid revocation status")
                for item in leases:
                    protocol._identifier(item, "lease_id")
                self._status = status
                # A bot clock a few seconds ahead can make a just-issued status
                # look already expired. Keep it long enough for this decision.
                remaining = max(1, until - now)
                self._status_deadline = min(start + 15, self._monotonic() + remaining)
            if self._monotonic() >= self._status_deadline or lease_id not in self._status["active_leases"]:
                raise protocol.ProtocolError("lease revoked or status unavailable")

    def _payload(self, raw, manifest, pin):
        payload = _json(raw)
        protocol._integer(payload.get("protocol_version"), "protocol_version", 1, 1)
        team = next(team for team in manifest["teams"] if team["id"] == pin["bot_id"])
        if payload.get("match_id") != manifest["match_id"] or payload.get("phase") not in ("on_ball", "off_ball"):
            raise protocol.ProtocolError("action match or phase mismatch")
        if payload.get("player_id") not in [f'{team["alias"]}:{number}' for number in range(1, manifest["team_size"] + 1)]:
            raise protocol.ProtocolError("action player mismatch")
        protocol._integer(payload.get("sequence"), "sequence", 0, 100_000)
        budget = payload.get("budget")
        protocol._keys(budget, FIXED_BUDGET)
        for field, maximum in FIXED_BUDGET.items():
            value = budget[field]
            if (type(value) not in (int, float) or not math.isfinite(value)
                    or value <= 0 or value > maximum):
                raise protocol.ProtocolError("action budget exceeds manifest")
        # These are total-accounting/bench limits, not adjustable per-decision
        # deadlines. Allow only a smaller soft ceiling from the network bridge.
        if any(budget[field] != FIXED_BUDGET[field] for field in ("match_ms", "hard_ms", "max_cuts")):
            raise protocol.ProtocolError("action budget mismatch")
        if not isinstance(payload.get("world_model"), str):
            raise protocol.ProtocolError("world model required")
        if self._payload_validator is not None:
            self._payload_validator(payload)
        return payload

    def _reserve(self, digest, sequence, fingerprint, raw, payload, cap):
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            operation = db.execute("SELECT * FROM operations WHERE grant_id=? AND sequence=?", (digest, sequence)).fetchone()
            if operation is not None:
                if operation["body_sha256"] != fingerprint:
                    raise protocol.ProtocolError("conflicting retry")
                if operation["state"] != "done":
                    raise protocol.ProtocolError("operation pending; retry cannot execute")
                return self.app.response_class(operation["response"], status=operation["status"], mimetype="application/json")
            player = db.execute("SELECT * FROM players WHERE lease_id=? AND player_id=?",
                                (cap.binding.lease_id, payload["player_id"])).fetchone()
            if player is not None and (player["boot"] != self._boot or player["failed"] or player["busy"]):
                raise protocol.ProtocolError("player session lost or busy; retry cannot execute")
            expected_sequence = player["next_sequence"] if player else 0
            # A timed-out decision is still applied here, but the runner keeps
            # the old per-player sequence and sends the next world with it.
            # Replay the stored action instead of wedging that player on 403.
            if player is not None and payload["sequence"] < expected_sequence:
                if player["last_status"] == 200 and player["last_response"] is not None:
                    return self.app.response_class(player["last_response"], status=200, mimetype="application/json")
                raise protocol.ProtocolError("player sequence mismatch")
            if payload["sequence"] != expected_sequence:
                raise protocol.ProtocolError("player sequence mismatch")
            grant = db.execute("SELECT * FROM grants WHERE digest=?", (digest,)).fetchone()
            if (grant["requests"] >= cap.limits.max_requests
                    or grant["bytes"] + len(raw) > cap.limits.max_total_bytes
                    or grant["cache_bytes"] >= MAX_CACHE_BYTES
                    or db.execute("SELECT COALESCE(SUM(cache_bytes),0) FROM grants").fetchone()[0] >= MAX_SDK_CACHE_BYTES):
                raise protocol.ProtocolError("capability quota exhausted")
            if player is None:
                if not isinstance(payload.get("init"), dict):
                    raise protocol.ProtocolError("session initialization required")
                db.execute("INSERT INTO players(lease_id,player_id,boot,expires_at) VALUES (?,?,?,?)",
                           (cap.binding.lease_id, payload["player_id"], self._boot, cap.expires_at))
            db.execute("UPDATE players SET next_sequence=next_sequence+1, busy=1, expires_at=MAX(expires_at,?) WHERE lease_id=? AND player_id=?",
                       (cap.expires_at, cap.binding.lease_id, payload["player_id"]))
            db.execute("UPDATE grants SET requests=requests+1, bytes=bytes+? WHERE digest=?", (len(raw), digest))
            db.execute("INSERT INTO operations VALUES (?,?,?,'pending',NULL,NULL)", (digest, sequence, fingerprint))
        return None

    def act(self):
        # Flask has already accepted the HTTP connection, but expensive auth,
        # status fetches and student callbacks never queue unbounded work here.
        if not self._slots.acquire(blocking=False):
            return jsonify(error="peer receiver busy"), 429
        digest = None
        admitted = False
        try:
            token = request.headers.get("Peer-Capability", "")
            if not 1 <= len(token) <= protocol.MAX_TOKEN_BYTES or not token.isascii():
                return jsonify(error="peer authorization rejected"), 403
            digest = hashlib.sha256(token.encode("ascii")).hexdigest()
            with self._inflight_lock:
                count = self._inflight.get(digest, 0)
                if count >= MAX_GRANT_INFLIGHT:
                    return jsonify(error="peer grant busy"), 429
                self._inflight[digest] = count + 1
                admitted = True
            return self._peer_act()
        finally:
            if admitted:
                with self._inflight_lock:
                    count = self._inflight[digest] - 1
                    if count:
                        self._inflight[digest] = count
                    else:
                        del self._inflight[digest]
            self._slots.release()

    def _peer_act(self):
        try:
            if request.query_string:
                raise protocol.ProtocolError("unexpected query")
            token = request.headers.get("Peer-Capability", "")
            if not isinstance(token, str) or not 1 <= len(token) <= protocol.MAX_TOKEN_BYTES:
                raise protocol.ProtocolError("capability required")
            if (request.content_length or 0) > MAX_BODY_BYTES:
                raise protocol.ProtocolError("request too large")
            raw = request.stream.read(MAX_BODY_BYTES + 1)
            if len(raw) > MAX_BODY_BYTES:
                raise protocol.ProtocolError("request too large")
            digest = hashlib.sha256(token.encode("ascii")).hexdigest()
            with self._db() as db:
                pin = self._pin(db)
                grant = db.execute("SELECT * FROM grants WHERE digest=?", (digest,)).fetchone()
            if grant is None or grant["token"] != token:
                raise protocol.ProtocolError("grant not installed")
            if request.headers.get("Peer-Runner-Key", grant["runner_key"]) != grant["runner_key"]:
                raise protocol.ProtocolError("request runner key mismatch")
            manifest = _json(grant["manifest"])
            cap = self._capability(token, grant["runner_key"], manifest, pin, int(self._clock()))
            if len(raw) > cap.limits.max_request_bytes:
                raise protocol.ProtocolError("request byte limit exceeded")
            sequence = wire.verify_action_proof(
                wire.load_public(grant["runner_key"]), token, request.headers.get("Peer-Proof", ""),
                method="POST", target="/v1/act", body=raw, issued_at=cap.issued_at,
                now=int(self._clock()),
            )
            payload = self._payload(raw, manifest, pin)
            self._active(pin, cap.binding.lease_id)
            cached = self._reserve(digest, sequence, hashlib.sha256(raw).hexdigest(), raw, payload, cap)
            if cached is not None:
                return cached
            # Reservation can wait behind another database writer. Recheck both
            # deadlines and freshness before actually entering student code.
            self._capability(token, grant["runner_key"], manifest, pin, int(self._clock()))
            self._active(pin, cap.binding.lease_id)
        except Exception:
            return jsonify(error="peer authorization rejected"), 403

        # No database transaction is held while student code runs. Any exception
        # before final commit leaves a permanent pending record, never a rerun.
        internal = dict(payload)
        internal["match_id"] = "peer:" + cap.binding.lease_id + ":" + cap.binding.match_id
        try:
            with self.app.test_request_context(
                "/v1/act", method="POST", data=wire.canonical(internal),
                content_type="application/json", headers={"Authorization": "Bearer " + self._token},
            ):
                response = self.app.make_response(self._act())
                data, status = response.get_data(), response.status_code
            if len(data) > MAX_RESPONSE_BYTES:
                data, status = b'{"error":"peer response too large"}', 502
            with self._db() as db:
                db.execute("BEGIN IMMEDIATE")
                total = db.execute("SELECT cache_bytes FROM grants WHERE digest=?", (digest,)).fetchone()[0]
                global_total = db.execute("SELECT COALESCE(SUM(cache_bytes),0) FROM grants").fetchone()[0]
                if total + len(data) > MAX_CACHE_BYTES or global_total + len(data) > MAX_SDK_CACHE_BYTES:
                    # Empty cached failures still close the dedup record without
                    # exceeding either byte ceiling during concurrent completion.
                    data, status = b"", 503
                db.execute("UPDATE operations SET state='done',response=?,status=? WHERE grant_id=? AND sequence=?",
                           (data, status, digest, sequence))
                db.execute("UPDATE grants SET cache_bytes=cache_bytes+? WHERE digest=?", (len(data), digest))
                db.execute("UPDATE players SET busy=0, failed=?, last_response=?, last_status=? WHERE lease_id=? AND player_id=?",
                           (int(status >= 400), data, status, cap.binding.lease_id, payload["player_id"]))
            return self.app.response_class(data, status=status, mimetype="application/json")
        except Exception:
            return jsonify(error="peer operation interrupted; new lease required"), 503


def attach(app, *, token, state_dir, central_url=DEFAULT_CENTRAL_URL, **kwargs):
    """Attach to an existing normal Flask wrapper before serving requests.

    Returns PeerSDK. The app must already expose POST /v1/act; its bearer view is
    reused unchanged. status_fetcher/clock/monotonic are injectable for tests.
    """
    if "peer_sdk" in app.extensions:
        raise ValueError("SDK already attached")
    sdk = PeerSDK(app, token=token, state_dir=state_dir, central_url=central_url, **kwargs)
    routes = [rule for rule in app.url_map.iter_rules() if rule.rule == "/v1/act" and "POST" in rule.methods]
    if len(routes) != 1:
        raise ValueError("normal /v1/act handler required")
    endpoint = routes[0].endpoint
    sdk._act = app.view_functions[endpoint]

    def act():
        if any(name in request.headers for name in ("Peer-Capability", "Peer-Proof", "Peer-Runner-Key")):
            return sdk.act()
        return sdk._act()

    def route(handler):
        def view():
            if not sdk._bearer():
                return jsonify(error="unauthorized"), 401
            try:
                if request.query_string or (request.content_length or 0) > MAX_BODY_BYTES:
                    raise protocol.ProtocolError("invalid request size or target")
                raw = request.stream.read(MAX_BODY_BYTES + 1)
                if len(raw) > MAX_BODY_BYTES:
                    raise protocol.ProtocolError("request too large")
                return jsonify(handler(_json(raw)))
            except Exception:
                return jsonify(error="peer enrollment or grant rejected"), 403
        return view

    app.view_functions[endpoint] = act
    app.add_url_rule("/v2/peer/enroll", "peer_enroll", route(sdk.enroll), methods=["POST"])
    app.add_url_rule("/v2/peer/grants", "peer_grants", route(sdk.install_grant), methods=["POST"])
    app.add_url_rule("/v2/peer/check", "peer_check", route(sdk.check), methods=["POST"])
    app.extensions["peer_sdk"] = sdk
    return sdk


class ParticipantState:
    """Owner-only participant identity; secrets are never printed by bootstrap."""
    def __init__(self, directory=None):
        self.directory = owner_directory(directory or Path.home() / ".config" / "football-peer")
        self.path = self.directory / "participant.sqlite3"
        _private_file(self.path)
        with self._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL)")

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def get(self, name, default=None):
        with self._db() as db:
            row = db.execute("SELECT value FROM settings WHERE name=?", (name,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, name, value):
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (name, json.dumps(value)))

    def runner_key(self):
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value FROM settings WHERE name='runner_private_key'").fetchone()
            if row:
                return wire.load_private(json.loads(row[0]))
            key = Ed25519PrivateKey.generate()
            db.execute("INSERT INTO settings VALUES ('runner_private_key', ?)", (json.dumps(wire.private_b64(key)),))
        return key

    def credentials(self, *, team=None, token=None, prompt=input, secret_prompt=getpass.getpass):
        team = team or self.get("team") or prompt("Registered team (NAME1_NAME2): ").strip()
        if not isinstance(team, str) or not team or len(team) > 256:
            raise ValueError("registered team required")
        token = token or self.get("token")
        if not token:
            token = secret_prompt("Current registered bot token (hidden; Enter for a new local token): ")
            token = token or secrets.token_urlsafe(32)
        if not isinstance(token, str) or not token or len(token) > 4096 or any(c in token for c in "\r\n"):
            raise ValueError("invalid bot token")
        self.set("team", team)
        self.set("token", token)
        return team, token

    def local_limit(self, value=None):
        """The owner's persisted ceiling is never replaced by remote policy."""
        value = self.get("local_max_matches", 3) if value is None else value
        protocol._integer(value, "local_max_matches", 1, 16)
        self.set("local_max_matches", value)
        return value

    def enroll_runner(self, *, central_url, team, token, engine_sha256, local_max_matches=None):
        central_url = _https_url(central_url.rstrip("/"))
        protocol._digest(engine_sha256, "engine_sha256")
        local_max_matches = self.local_limit(local_max_matches)
        key = self.runner_key()
        body = wire.canonical({"username": team, "token": token,
                               "runner_public_key": wire.public_b64(key.public_key()),
                               "local_max_matches": local_max_matches, "engine_sha256": engine_sha256})
        headers = wire.control_headers(key, "", "POST", "/api/peer/enroll", body)
        headers["Content-Type"] = "application/json"
        with wire.public_session() as session:
            response = session.post(central_url + "/api/peer/enroll", data=body,
                                    headers=headers, timeout=15, allow_redirects=False, stream=True)
            try:
                result = _response_json(response, MAX_STATUS_BYTES)
            finally:
                response.close()
        protocol._keys(result, ("runner_id", "control_token", "bot_id", "audience", "issuer", "issuer_public_key"))
        for field in ("runner_id", "bot_id"):
            protocol._identifier(result[field], field)
        if not isinstance(result["control_token"], str) or not 1 <= len(result["control_token"]) <= 4096:
            raise protocol.ProtocolError("invalid control token")
        if result["issuer"] != central_url:
            raise protocol.ProtocolError("central issuer mismatch")
        _https_url(result["audience"])
        wire.load_public(result["issuer_public_key"])
        previous = self.get("enrollment")
        if previous and any(previous[field] != result[field] for field in ("bot_id", "audience", "issuer", "issuer_public_key")):
            raise protocol.ProtocolError("runner enrollment pin replacement refused")
        self.set("enrollment", result)
        return result
