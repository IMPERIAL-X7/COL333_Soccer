"""Live outbound peer executor. No assignment can select executable code.

SDK API: start_runner(enrollment_dict, persisted_Ed25519_key, *, central_url,
engine_root, engine_sha256, local_max_matches=3, work_root, stop_event=None).
The returned handle has stop()/close() (cancel, kill, reap, join) and status().
engine_root is a locally installed public bundle, not a download URL. Its digest
is SHA256(canonical(engine-manifest.json)), also published in client-manifest.json.
Only Linux x86_64 is supported natively; use the distributed Linux Docker image
recipe on other hosts. Identity persistence/enrollment belongs to the SDK wrapper.
"""

import ctypes
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

import requests
from urllib3.util import Timeout

from tournament import peer_protocol as protocol
from tournament import peer_wire as wire
from tournament.peer_client import AdmissionError, PeerClient, PeerLease


POLL_SECONDS = 5
HEARTBEAT_LOSS_SECONDS = 25
MAX_CONTROL_BYTES = 128 * 1024
MANIFEST_FIELDS = (
    "protocol_version", "match_id", "lease_id", "runner_key_id", "teams",
    "team_size", "half_time", "request_timeout", "budget", "engine_sha256",
    "issued_at", "execution_deadline", "upload_deadline",
)
FIXED_BUDGET = {"match_ms": 75000, "ceiling_ms": 1000, "hard_ms": 1500, "max_cuts": 5}
FAILURE_CODES = {"invalid_assignment", "admission_rejected", "execution_failed",
                 "execution_timeout", "lease_fenced", "control_unavailable",
                 "runner_stopped", "invalid_replay", "upload_failed"}


class RunnerFailure(Exception):
    def __init__(self, code):
        self.code = code if code in FAILURE_CODES else "execution_failed"
        super().__init__(self.code)


def _read_json(path, maximum=MAX_CONTROL_BYTES):
    with Path(path).open("rb") as stream:
        data = stream.read(maximum + 1)
    if len(data) > maximum:
        raise protocol.ProtocolError("local JSON exceeds limit")
    return json.loads(data, object_pairs_hook=protocol._unique_object)


def _write_private(path, value):
    with Path(path).open("xb") as stream:
        os.chmod(path, 0o600)
        stream.write(wire.canonical(value))


def verify_engine(root, expected):
    """Hash every packaged source/runtime file; reject links and path traversal."""
    root = Path(root).resolve()
    protocol._digest(expected, "engine_sha256")
    manifest = _read_json(root / "engine-manifest.json", 1024 * 1024)
    protocol._keys(manifest, ("format", "platform", "files"))
    if (manifest["format"] != 1 or manifest["platform"] != "linux-x86_64"
            or not isinstance(manifest["files"], dict) or not manifest["files"]):
        raise protocol.ProtocolError("unsupported engine manifest")
    if hashlib.sha256(wire.canonical(manifest)).hexdigest() != expected:
        raise protocol.ProtocolError("engine manifest digest mismatch")
    for name, info in manifest["files"].items():
        part = PurePosixPath(name)
        if (not isinstance(name, str) or part.is_absolute() or ".." in part.parts
                or str(part) != name or "\\" in name):
            raise protocol.ProtocolError("invalid engine member")
        protocol._keys(info, ("sha256", "executable"))
        protocol._digest(info["sha256"], "file digest")
        if type(info["executable"]) is not bool:
            raise protocol.ProtocolError("invalid executable bit")
        path = root / name
        if (not path.is_file() or any(p.is_symlink() for p in (path, *path.parents))
                or not path.resolve().is_relative_to(root)):
            raise protocol.ProtocolError("engine files must be local regular files")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != info["sha256"]:
            raise protocol.ProtocolError("engine file digest mismatch")
        # Zip extractors often drop Unix executable bits (Python's zipfile
        # applies the process umask). The bytes are the identity; repair the
        # bit in place so enrollment does not depend on how the archive was
        # unpacked. Staging still applies a private mode before execution.
        mode = path.stat().st_mode
        if bool(mode & 0o111) != info["executable"]:
            repaired = (mode | 0o111) if info["executable"] else (mode & ~0o111)
            try:
                path.chmod(repaired)
            except OSError as exc:
                raise protocol.ProtocolError("engine file executable bit mismatch") from exc
            if bool(path.stat().st_mode & 0o111) != info["executable"]:
                raise protocol.ProtocolError("engine file executable bit mismatch")
    for required in ("tournament/peer_execution.py", "tournament/run.py", "a3.py"):
        if required not in manifest["files"]:
            raise protocol.ProtocolError("engine entrypoint missing")
    return manifest


def validate_assignment(assignment, *, issuer_key, issuer, runner_key,
                        engine_sha256, central_url, now=None, resolve_endpoints=True):
    now = int(time.time()) if now is None else now
    protocol._keys(assignment, ("manifest", "grants", "upload_capability"))
    manifest = assignment["manifest"]
    protocol._keys(manifest, MANIFEST_FIELDS)
    for name in ("match_id", "lease_id"):
        protocol._identifier(manifest[name], name)
    key_id = protocol.key_id(runner_key)
    if manifest["runner_key_id"] != key_id or manifest["engine_sha256"] != engine_sha256:
        raise protocol.ProtocolError("runner or engine mismatch")
    for field, expected in (("protocol_version", 1), ("team_size", 5),
                            ("half_time", 75), ("request_timeout", 5)):
        protocol._integer(manifest[field], field, expected, expected)
    protocol._keys(manifest["budget"], FIXED_BUDGET)
    for field, expected in FIXED_BUDGET.items():
        protocol._integer(manifest["budget"][field], field, expected, expected)
    for field in ("issued_at", "execution_deadline", "upload_deadline"):
        protocol._integer(manifest[field], field, 0, 2**53 - 1)
    if not (manifest["issued_at"] <= now < manifest["execution_deadline"]
            <= manifest["issued_at"] + protocol.MAX_EXECUTION_SECONDS
            and manifest["execution_deadline"] < manifest["upload_deadline"]
            <= manifest["execution_deadline"] + protocol.MAX_UPLOAD_GRACE_SECONDS):
        raise protocol.ProtocolError("invalid assignment deadlines")
    teams, grants = manifest["teams"], assignment["grants"]
    if not isinstance(teams, list) or len(teams) != 2 or not isinstance(grants, list) or len(grants) != 2:
        raise protocol.ProtocolError("two ordered teams and grants required")
    digest = hashlib.sha256(wire.canonical(manifest)).hexdigest()
    for number, (team, grant) in enumerate(zip(teams, grants), 1):
        protocol._keys(team, ("id", "name", "endpoint", "alias"))
        protocol._identifier(team["id"], "bot_id")
        if team["id"] == "replay" or team["alias"] != f"T{number:03d}":
            raise protocol.ProtocolError("invalid fixed team alias")
        if not isinstance(team["name"], str) or not 1 <= len(team["name"]) <= 256:
            raise protocol.ProtocolError("invalid team name")
        endpoint = team["endpoint"]
        if not isinstance(endpoint, str) or len(endpoint) > 256 or endpoint.endswith("/"):
            raise protocol.ProtocolError("noncanonical endpoint")
        parsed = urlsplit(endpoint)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.port not in (None, 443)):
            raise protocol.ProtocolError("public HTTPS endpoint required")
        if resolve_endpoints:
            wire.public_url(endpoint)
        protocol._keys(grant, ("capability", "runner_public_key"))
        if grant["runner_public_key"] != wire.public_b64(runner_key):
            raise protocol.ProtocolError("grant runner mismatch")
        binding = protocol.Binding(manifest["match_id"], manifest["lease_id"],
                                   team["id"], team["endpoint"], key_id, digest)
        capability = protocol.verify_capability(
            issuer_key, grant["capability"], issuer=issuer, binding=binding,
            scope=protocol.BOT_ACT, now=now,
            enrollment=protocol.Enrollment(team["id"], team["endpoint"], issuer,
                                           protocol.key_id(issuer_key)),
        )
        if capability.expires_at < manifest["execution_deadline"]:
            raise protocol.ProtocolError("action grant expires before execution")
    if teams[0]["id"] == teams[1]["id"] or teams[0]["endpoint"] == teams[1]["endpoint"]:
        raise protocol.ProtocolError("distinct teams required")
    binding = protocol.Binding(manifest["match_id"], manifest["lease_id"], "replay",
                               issuer, key_id, digest)
    capability = protocol.verify_capability(
        issuer_key, assignment["upload_capability"], issuer=issuer, binding=binding,
        scope=protocol.REPLAY_UPLOAD, now=now,
    )
    if capability.expires_at < manifest["upload_deadline"] or issuer != central_url:
        raise protocol.ProtocolError("invalid upload destination or lifetime")
    return digest, capability


def _enable_subreaper():
    if platform.system() != "Linux" or platform.machine() not in ("x86_64", "AMD64"):
        raise RuntimeError("peer execution needs Linux x86_64 (or the supplied Docker recipe)")
    # Reap orphaned grandchildren in this match's group, not unrelated SDK children.
    if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) != 0:
        raise RuntimeError("could not enable peer process cleanup")


def stop_process_group(process):
    """Kill the complete contained group, including children of an exited leader."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass
        if sig == signal.SIGTERM:
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
    # Do not release the slot while a SIGKILLed child is still waiting in the
    # kernel. All contained descendants are adopted by our Linux subreaper.
    process.wait()
    while True:
        try:
            os.waitpid(-process.pid, 0)
        except ChildProcessError:
            return


class LiveRunner:
    def __init__(self, enrollment, private_key, *, central_url, engine_root,
                 engine_sha256, local_max_matches=3, work_root, stop_event=None):
        self.key = wire.load_private(private_key) if isinstance(private_key, str) else private_key
        self.runner_key = self.key.public_key()
        self.issuer_key = wire.load_public(enrollment["issuer_public_key"])
        self.issuer = enrollment["issuer"]
        self.token = enrollment["control_token"]
        protocol._identifier(enrollment["runner_id"], "runner_id")
        if not isinstance(self.token, str) or not 1 <= len(self.token) <= 4096:
            raise protocol.ProtocolError("invalid control credential")
        self.central = central_url.rstrip("/")
        wire.public_url(self.central)
        if self.issuer != self.central or urlsplit(self.central).path not in ("", "/"):
            raise protocol.ProtocolError("central issuer pin mismatch")
        self.root = Path(engine_root).resolve()
        self.digest = engine_sha256
        self.engine_manifest = verify_engine(self.root, self.digest)
        _enable_subreaper()
        self.stop_event = stop_event or threading.Event()
        private_root = Path(work_root).expanduser().absolute()
        private_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = private_root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError("peer workspace must be a private owned directory")
        private_root.chmod(0o700)
        self.client = PeerClient(issuer_public_key=self.issuer_key, issuer=self.issuer,
                                 runner_key_id=protocol.key_id(self.runner_key),
                                 work_root=private_root, local_max_matches=local_max_matches)
        self.lock = threading.Lock()
        self.active = {}
        self.failure_thread = None
        self.last_heartbeat = time.monotonic()
        self.thread = threading.Thread(target=self._loop, name="peer-control", daemon=True)
        self.thread.start()

    def status(self):
        return self.client.status()

    def stop(self):
        self.stop_event.set()
        with self.lock:
            for state in self.active.values():
                state["cancel"].set()
        if threading.current_thread() is not self.thread:
            self.thread.join()
        self.client.close()
        if self.failure_thread is not None:
            self.failure_thread.join()

    close = stop

    def _request(self, method, path, *, body, headers, maximum=MAX_CONTROL_BYTES):
        started = time.monotonic()
        with wire.public_session() as session:
            response = session.request(
                method, self.central + path, data=body, headers=headers,
                timeout=Timeout(total=4, connect=2, read=4),
                allow_redirects=False, stream=True,
            )
            with response:
                if not 200 <= response.status_code < 300:
                    raise requests.HTTPError("peer control request rejected", response=response)
                data = bytearray()
                for chunk in response.iter_content(1):
                    data.extend(chunk)
                    if len(data) > maximum:
                        raise protocol.ProtocolError("control response too large")
                    if time.monotonic() - started >= 4:
                        raise requests.Timeout("peer control response deadline exhausted")
                return json.loads(data, object_pairs_hook=protocol._unique_object)

    def _control(self, path, payload):
        body = wire.canonical(payload)
        headers = wire.control_headers(self.key, self.token, "POST", path, body)
        headers["Content-Type"] = "application/json"
        return self._request("POST", path, body=body, headers=headers)

    def _fail(self, lease_id, reason):
        try:
            reason = {"execution_timeout": "deadline", "lease_fenced": "cancelled",
                      "control_unavailable": "cancelled", "runner_stopped": "runner_shutdown",
                      "invalid_replay": "execution_failed"}.get(reason, reason)
            self._control("/api/peer/fail", {"lease_id": lease_id,
                                           "reason": reason if reason in {
                                               "execution_failed", "cancelled", "deadline",
                                               "invalid_assignment", "upload_failed",
                                               "admission_rejected", "runner_shutdown",
                                           } else "execution_failed"})
        except Exception:
            pass

    def _defer_fail(self, lease_id, reason):
        # One failure notification at a time, no queue. A central lease expires
        # if reporting is unavailable; bot networking must never block polling.
        with self.lock:
            if self.failure_thread is not None and self.failure_thread.is_alive():
                return
            self.failure_thread = threading.Thread(target=self._fail, args=(lease_id, reason),
                                                   name="peer-failure", daemon=True)
            self.failure_thread.start()

    def poll_once(self):
        with self.lock:
            active_ids = list(self.active)
        reply = self._control("/api/peer/poll", {"active_leases": active_ids,
                                                "engine_sha256": self.digest})
        protocol._keys(reply, ("policy", "assignment", "active_leases"))
        # Verify the signed TTL before applying the hot revision to PeerClient.
        policy = protocol.verify_runner_policy(
            self.issuer_key, reply["policy"], issuer=self.issuer,
            runner_key_id=protocol.key_id(self.runner_key), now=int(time.time()),
        )
        if policy.expires_at - policy.issued_at > 120:
            raise protocol.ProtocolError("policy TTL too large")
        leases = reply["active_leases"]
        if not isinstance(leases, list) or len(leases) > 16 or len(set(leases)) != len(leases):
            raise protocol.ProtocolError("invalid heartbeat leases")
        for lease_id in leases:
            protocol._identifier(lease_id, "lease_id")
        self.client.apply_policy(reply["policy"])
        self.last_heartbeat = time.monotonic()
        with self.lock:
            for lease_id, state in self.active.items():
                if lease_id in active_ids and lease_id not in leases:
                    state["reason"] = "lease_fenced"
                    state["cancel"].set()
        if reply["assignment"] is not None:
            self._accept(reply["assignment"])

    def _loop(self):
        try:
            while not self.stop_event.is_set():
                started = time.monotonic()
                try:
                    self.poll_once()
                except Exception:
                    # No exception text: HTTP failures may contain credentials/URLs.
                    pass
                self.stop_event.wait(max(0, POLL_SECONDS - (time.monotonic() - started)))
        finally:
            with self.lock:
                for state in self.active.values():
                    state["cancel"].set()

    def _accept(self, assignment):
        lease_id = None
        try:
            digest, upload = validate_assignment(
                assignment, issuer_key=self.issuer_key, issuer=self.issuer,
                runner_key=self.runner_key, engine_sha256=self.digest, central_url=self.central,
                resolve_endpoints=False,
            )
            manifest = assignment["manifest"]
            lease_id = manifest["lease_id"]
            lease = PeerLease(manifest["match_id"], lease_id,
                              tuple(team["id"] for team in manifest["teams"]),
                              manifest["execution_deadline"])
            state = {"cancel": threading.Event(), "reason": "runner_stopped",
                     "execution_monotonic": time.monotonic() + manifest["execution_deadline"] - time.time(),
                     "upload_monotonic": time.monotonic() + manifest["upload_deadline"] - time.time()}
            with self.lock:
                if lease_id in self.active:
                    return  # A repeated delivery never starts a second process.
                self.active[lease_id] = state
            try:
                self.client.submit(lease, lambda lease, workspace: self._execute(
                    assignment, digest, upload, workspace, state))
            except BaseException:
                with self.lock:
                    self.active.pop(lease_id, None)
                raise
        except Exception as exc:
            if lease_id is None:
                try:
                    lease_id = assignment["manifest"]["lease_id"]
                    protocol._identifier(lease_id, "lease_id")
                except Exception:
                    return
            self._defer_fail(lease_id, "admission_rejected" if isinstance(exc, AdmissionError)
                             else "invalid_assignment")

    def _check_live(self, manifest, state, *, uploading=False):
        if self.stop_event.is_set() or state["cancel"].is_set():
            raise RunnerFailure(state["reason"])
        if time.monotonic() - self.last_heartbeat >= HEARTBEAT_LOSS_SECONDS:
            raise RunnerFailure("control_unavailable")
        deadline = manifest["upload_deadline" if uploading else "execution_deadline"]
        monotonic_deadline = state["upload_monotonic" if uploading else "execution_monotonic"]
        if time.time() >= deadline or time.monotonic() >= monotonic_deadline:
            raise RunnerFailure("upload_failed" if uploading else "execution_timeout")

    def _stage(self, directory):
        # Verify original bytes again before copying; never copy unknown files,
        # symlinks, logs, .env, credentials or participant implementations.
        manifest = verify_engine(self.root, self.digest)
        destination = directory / "engine"
        destination.mkdir(mode=0o700)
        for name, info in manifest["files"].items():
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copyfile(self.root / name, target)
            target.chmod(0o700 if info["executable"] else 0o600)
        _write_private(destination / "engine-manifest.json", manifest)
        verify_engine(destination, self.digest)
        return destination

    def _execute(self, assignment, digest, upload, workspace, state):
        manifest = assignment["manifest"]
        process = None
        try:
            self._check_live(manifest, state)
            # Bot DNS/grant checks belong to the bounded execution worker, never
            # the independent heartbeat thread. The HTTPS adapter pins DNS again
            # for the actual direct action connection.
            validate_assignment(assignment, issuer_key=self.issuer_key, issuer=self.issuer,
                                runner_key=self.runner_key, engine_sha256=self.digest,
                                central_url=self.central)
            root = self._stage(workspace.directory)
            spec = workspace.directory / "execution.json"
            _write_private(spec, {"assignment": assignment, "private_key": wire.private_b64(self.key)})
            # Do not propagate bot bearer tokens, user proxy vars, Python hooks or
            # inherited secrets into the trusted engine process.
            environment = {"PATH": os.defpath, "HOME": str(workspace.directory),
                           "LANG": "C.UTF-8", "OPENBLAS_NUM_THREADS": "1",
                           "OMP_NUM_THREADS": "1"}
            self._check_live(manifest, state)
            process = subprocess.Popen(
                [sys.executable, "-I", str(root / "tournament" / "peer_execution.py"),
                 "--spec", str(spec), "--port", str(workspace.port)],
                cwd=root, env=environment, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            while process.poll() is None:
                self._check_live(manifest, state)
                state["cancel"].wait(0.2)
            stop_process_group(process)
            process = None
            self._check_live(manifest, state)
            result = _read_json(workspace.directory / "result.json")
            protocol._keys(result, ("valid", "score_team1", "score_team2"))
            if result["valid"] is not True:
                raise RunnerFailure("execution_failed")
            replay_path = root / "support" / "runtime" / "logs" / "peer.rcg"
            if replay_path.is_symlink() or not replay_path.is_file():
                raise RunnerFailure("invalid_replay")
            with replay_path.open("rb") as stream:
                replay = stream.read(protocol.MAX_REPLAY_BYTES + 1)
            metadata = {
                "protocol_version": 1, "match_id": manifest["match_id"],
                "lease_id": manifest["lease_id"], "manifest_sha256": digest,
                "replay_sha256": hashlib.sha256(replay).hexdigest(), "replay_bytes": len(replay),
                "score_team1": result["score_team1"], "score_team2": result["score_team2"],
            }
            protocol.validate_replay_metadata(metadata, replay, binding=upload.binding,
                                              max_bytes=upload.limits.max_request_bytes)
            self._upload(assignment["upload_capability"], replay, metadata, manifest, state)
        except Exception as exc:
            if process is not None:
                stop_process_group(process)
            self._fail(manifest["lease_id"], exc.code if isinstance(exc, RunnerFailure)
                       else "execution_failed")
        finally:
            with self.lock:
                self.active.pop(manifest["lease_id"], None)
            # Keep only a non-secret workspace tombstone: restart must not replay
            # accepted work, and finished matches must not grow a hidden backlog.
            shutil.rmtree(workspace.directory / "engine", ignore_errors=True)
            for name in ("execution.json", "result.json", "execution.json.sqlite3",
                         "execution.json.sqlite3-journal"):
                (workspace.directory / name).unlink(missing_ok=True)

    def _upload(self, token, replay, metadata, manifest, state):
        for attempt in range(3):
            self._check_live(manifest, state, uploading=True)
            proof = protocol.sign_request(self.key, token, method="PUT", target="/v1/peer/replay",
                                          sequence=0, body=replay, now=int(time.time()))
            try:
                self._request("PUT", "/v1/peer/replay", body=replay, headers={
                    "Peer-Capability": token, "Peer-Proof": proof,
                    "Peer-Runner-Key": wire.public_b64(self.runner_key),
                    "Content-Type": "application/octet-stream",
                })
                break
            except requests.RequestException:
                if attempt == 2:
                    raise RunnerFailure("upload_failed") from None
                state["cancel"].wait(0.5)
        for attempt in range(3):
            self._check_live(manifest, state, uploading=True)
            try:
                self._control("/api/peer/complete", metadata)
                return
            except requests.RequestException:
                if attempt == 2:
                    raise RunnerFailure("upload_failed") from None
                state["cancel"].wait(0.5)


def start_runner(enrollment, private_key, *, central_url, engine_root, engine_sha256,
                 local_max_matches=3, work_root, stop_event=None):
    """Start independent control polling immediately; never enqueue local work."""
    return LiveRunner(enrollment, private_key, central_url=central_url,
                      engine_root=engine_root, engine_sha256=engine_sha256,
                      local_max_matches=local_max_matches, work_root=work_root,
                      stop_event=stop_event)
