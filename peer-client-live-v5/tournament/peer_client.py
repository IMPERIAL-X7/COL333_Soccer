"""Offline peer-client admission/runtime; no live dispatch or simulator adapter.

The control adapter calls apply_policy from authenticated poll/heartbeat replies,
independently of match workers. The execution callback owns manifest/grant checks,
its subprocess group, liveness, replay upload and completion before returning.
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
from pathlib import Path
import threading
import time

from tournament import peer_protocol as protocol


class AdmissionError(ValueError):
    """Do not execute this assignment; report it to the control adapter."""


@dataclass(frozen=True)
class PeerLease:
    match_id: str
    lease_id: str
    bot_ids: tuple
    expires_at: int
    mode: str = "custom"


@dataclass(frozen=True)
class MatchWorkspace:
    directory: Path
    port: int


class PeerClient:
    """Bounded parallel executor with authenticated, hot-reloaded admission.

    A server cap of zero drains, never kills, accepted work. Policy expiry and
    shutdown also stop admissions, not running callbacks. No local assignment
    backlog: stale work must not silently start later after its lease expires.
    This is one process's guard, not central fencing, durable identity, bot-wide
    locks across runners, simulator sandboxing, or subprocess supervision.
    """

    def __init__(self, *, issuer_public_key, issuer, runner_key_id, work_root,
                 local_max_matches=3, base_port=6200, clock=time.time,
                 monotonic=time.monotonic):
        protocol._integer(local_max_matches, "local_max_matches", 1, 16)
        protocol._integer(base_port, "base_port", 1024,
                          65535 - (local_max_matches - 1) * 10 - 2)
        protocol.key_id(issuer_public_key)
        protocol._identifier(issuer, "issuer")
        protocol._digest(runner_key_id, "runner_key_id")
        self._issuer_key = issuer_public_key
        self._issuer = issuer
        self._runner_key_id = runner_key_id
        self._root = Path(work_root).resolve()
        self._root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._local_max = local_max_matches
        self._base_port = base_port
        self._clock = clock
        self._monotonic = monotonic
        self._policy = None
        self._policy_deadline = 0
        self._active = {}
        self._closed = False
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(
            max_workers=local_max_matches, thread_name_prefix="peer-match",
        )

    def apply_policy(self, token):
        """Apply a signed server revision without rebuilding the executor.

        Identical retries are harmless; old revisions cannot undo a drain. The
        remaining lifetime is also bounded by monotonic time, so setting the
        client's wall clock back cannot prolong admission permission. Replaying
        the same revision does not refresh this deadline.
        """
        with self._lock:
            if self._closed:
                raise AdmissionError("client is closed")
            now = int(self._clock())
            policy = protocol.verify_runner_policy(
                self._issuer_key, token, issuer=self._issuer,
                runner_key_id=self._runner_key_id, now=now,
            )
            if self._policy is not None:
                if policy.revision < self._policy.revision:
                    return False
                if policy.revision == self._policy.revision:
                    if policy != self._policy:
                        raise protocol.ProtocolError("conflicting runner policy revision")
                    return False
            self._policy = policy
            self._policy_deadline = self._monotonic() + policy.expires_at - now
            return True

    def _limit(self):
        now = int(self._clock())
        if (self._closed or self._policy is None
                or not self._policy.issued_at <= now < self._policy.expires_at
                or self._monotonic() >= self._policy_deadline):
            return 0
        return min(self._local_max, self._policy.max_parallel_matches)

    def status(self):
        """Safe capacity advertisement; no capabilities or bot credentials."""
        with self._lock:
            limit = self._limit()
            return {
                "policy_revision": self._policy.revision if self._policy else None,
                "server_max_matches": self._policy.max_parallel_matches if self._policy else None,
                "local_max_matches": self._local_max,
                "effective_max_matches": limit,
                "active_matches": len(self._active),
                "available_slots": max(0, limit - len(self._active)),
            }

    def submit(self, lease, execute):
        """Accept immediately or reject; callback returns after completion/upload.

        The caller must not hold a control-plane lock while waiting on the Future.
        It must heartbeat independently, including when the effective cap is zero.
        """
        if not isinstance(lease, PeerLease) or lease.mode != "custom":
            raise AdmissionError("only peer Custom leases are supported")
        protocol._identifier(lease.match_id, "match_id")
        protocol._identifier(lease.lease_id, "lease_id")
        protocol._integer(lease.expires_at, "expires_at", 0, 2**53 - 1)
        if (not isinstance(lease.bot_ids, tuple) or len(lease.bot_ids) != 2
                or lease.bot_ids[0] == lease.bot_ids[1]):
            raise AdmissionError("lease needs two distinct bot IDs")
        for bot_id in lease.bot_ids:
            protocol._identifier(bot_id, "bot_id")
            if bot_id == "replay":
                raise AdmissionError("reserved bot ID")
        if not callable(execute):
            raise AdmissionError("execution callback required")
        with self._lock:
            if lease.expires_at <= int(self._clock()):
                raise AdmissionError("lease expired")
            if len(self._active) >= self._limit():
                raise AdmissionError("no available match capacity")
            for active, _ in self._active.values():
                if (active.match_id == lease.match_id or active.lease_id == lease.lease_id
                        or set(active.bot_ids).intersection(lease.bot_ids)):
                    raise AdmissionError("match, lease or bot is already active")
            occupied = {slot for _, slot in self._active.values()}
            slot = next(slot for slot in range(self._local_max) if slot not in occupied)
            directory = self._root / hashlib.sha256(lease.lease_id.encode("ascii")).hexdigest()
            try:
                directory.mkdir(mode=0o700)
            except FileExistsError:
                raise AdmissionError("lease workspace already exists") from None
            workspace = MatchWorkspace(directory, self._base_port + slot * 10)
            self._active[lease.lease_id] = (lease, slot)
            try:
                future = self._executor.submit(self._execute, lease, workspace, execute)
            except BaseException:
                self._active.pop(lease.lease_id)
                raise
        # An already-finished Future invokes callbacks inline; do not hold the
        # admission mutex here, since the completion handler takes it too.
        future.add_done_callback(
            lambda result: self._release(lease.lease_id) if result.cancelled() else None
        )
        return future

    def _execute(self, lease, workspace, execute):
        try:
            # A lease can expire between submission and thread startup.
            if lease.expires_at <= int(self._clock()):
                raise AdmissionError("lease expired before execution")
            return execute(lease, workspace)
        finally:
            self._release(lease.lease_id)

    def _release(self, lease_id):
        with self._lock:
            self._active.pop(lease_id, None)

    def close(self):
        """Drain all accepted work; never kill matches when lowering capacity."""
        with self._lock:
            self._closed = True
        self._executor.shutdown(wait=True)
