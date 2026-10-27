"""Offline peer-match capability/policy prototype; not used by live dispatch.

Requires cryptography (Ed25519); there is deliberately no unsigned fallback.
See docs/peer-hosted-matches.md for enrollment and the missing transport/storage
adapters. No long-lived bot tokens belong in this module's inputs or outputs.
"""

import base64
import binascii
from dataclasses import asdict, dataclass
import hashlib
import json
import re
import secrets
import threading

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)


PROTOCOL_VERSION = 1
BOT_ACT = "bot:act"
REPLAY_UPLOAD = "replay:upload"
# A full 1,500-cycle game with a slow remote bot needs about 13 minutes of
# play, plus staging. v3's 420s cap killed the simulator before a score existed.
MAX_EXECUTION_SECONDS = 1020
MAX_UPLOAD_GRACE_SECONDS = 120
MAX_TTL_SECONDS = 1200
MAX_TOKEN_BYTES = 8192
PROOF_WINDOW_SECONDS = 30
MAX_REPLAY_BYTES = 32 * 1024 * 1024
_DOMAINS = {
    "capability": b"football-peer-capability/v1\x00",
    "request": b"football-peer-request/v1\x00",
    "runner-policy": b"football-peer-runner-policy/v1\x00",
}
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,255}\Z")


class ProtocolError(ValueError):
    """Reject a credential, request, or submission without retrying unsigned."""


@dataclass(frozen=True)
class Binding:
    match_id: str
    lease_id: str
    bot_id: str
    audience: str
    runner_key_id: str
    manifest_sha256: str


@dataclass(frozen=True)
class Limits:
    max_requests: int
    max_request_bytes: int
    max_total_bytes: int


@dataclass(frozen=True)
class Enrollment:
    """Out-of-band SDK enrollment; never accept these pins from a request."""

    bot_id: str
    audience: str
    issuer: str
    issuer_key_id: str
    protocol_version: int = PROTOCOL_VERSION


@dataclass(frozen=True)
class Capability:
    issuer: str
    issuer_key_id: str
    capability_id: str
    binding: Binding
    scope: str
    issued_at: int
    expires_at: int
    limits: Limits
    protocol_version: int = PROTOCOL_VERSION


@dataclass(frozen=True)
class RunnerPolicy:
    issuer: str
    issuer_key_id: str
    runner_key_id: str
    revision: int
    max_parallel_matches: int
    issued_at: int
    expires_at: int
    protocol_version: int = PROTOCOL_VERSION


@dataclass(frozen=True)
class Acceptance:
    sequence: int
    is_retry: bool


def _integer(value, name, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ProtocolError(f"invalid {name}")


def _identifier(value, name):
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ProtocolError(f"invalid {name}")


def _digest(value, name):
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise ProtocolError(f"invalid {name}")


def _keys(value, expected):
    if not isinstance(value, dict) or set(value) != set(expected):
        raise ProtocolError("unexpected schema fields")


def _canonical(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ProtocolError("duplicate JSON field")
        result[key] = value
    return result


def _b64(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _unb64(value):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ProtocolError("invalid envelope encoding")
    decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if _b64(decoded) != value:
        raise ProtocolError("noncanonical envelope encoding")
    return decoded


def key_id(public_key):
    if not isinstance(public_key, Ed25519PublicKey):
        raise ProtocolError("Ed25519 public key required")
    raw = public_key.public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw,
    )
    return hashlib.sha256(raw).hexdigest()


def _sign(private_key, kind, claims):
    if not isinstance(private_key, Ed25519PrivateKey):
        raise ProtocolError("Ed25519 private key required")
    payload = _canonical(claims)
    signature = private_key.sign(_DOMAINS[kind] + payload)
    token = _b64(payload) + "." + _b64(signature)
    if len(token) > MAX_TOKEN_BYTES:
        raise ProtocolError("envelope too large")
    return token


def _verify(public_key, kind, token):
    if not isinstance(public_key, Ed25519PublicKey):
        raise ProtocolError("Ed25519 public key required")
    if not isinstance(token, str) or len(token) > MAX_TOKEN_BYTES:
        raise ProtocolError("invalid envelope size")
    try:
        payload_part, signature_part = token.split(".")
        payload = _unb64(payload_part)
        signature = _unb64(signature_part)
        public_key.verify(signature, _DOMAINS[kind] + payload)
        claims = json.loads(payload, object_pairs_hook=_unique_object)
        if _canonical(claims) != payload:
            raise ProtocolError("noncanonical JSON")
        return claims
    except (InvalidSignature, ValueError, TypeError, UnicodeError,
            binascii.Error, RecursionError) as exc:
        raise ProtocolError("invalid signed envelope") from exc


def _validate_binding(binding):
    for name in ("match_id", "lease_id", "bot_id", "audience"):
        _identifier(getattr(binding, name), name)
    _digest(binding.runner_key_id, "runner_key_id")
    _digest(binding.manifest_sha256, "manifest_sha256")


def _validate_limits(scope, limits):
    if scope == BOT_ACT:
        ceilings = (100_000, 2 * 1024 * 1024, 256 * 1024 * 1024)
    elif scope == REPLAY_UPLOAD:
        ceilings = (1, MAX_REPLAY_BYTES, MAX_REPLAY_BYTES)
    else:
        raise ProtocolError("unsupported scope")
    for name, maximum in zip(
        ("max_requests", "max_request_bytes", "max_total_bytes"), ceilings,
    ):
        _integer(getattr(limits, name), name, 1, maximum)
    if limits.max_request_bytes > limits.max_total_bytes:
        raise ProtocolError("per-request limit exceeds total limit")


def _validate_capability(capability):
    if type(capability.protocol_version) is not int or capability.protocol_version != PROTOCOL_VERSION:
        raise ProtocolError("unsupported protocol version")
    _identifier(capability.issuer, "issuer")
    _identifier(capability.capability_id, "capability_id")
    _digest(capability.issuer_key_id, "issuer_key_id")
    _validate_binding(capability.binding)
    _validate_limits(capability.scope, capability.limits)
    _integer(capability.issued_at, "issued_at", 0, 2**53 - 1)
    _integer(capability.expires_at, "expires_at", 0, 2**53 - 1)
    if not 0 < capability.expires_at - capability.issued_at <= MAX_TTL_SECONDS:
        raise ProtocolError("invalid capability lifetime")
    if capability.scope == REPLAY_UPLOAD and capability.binding.bot_id != "replay":
        raise ProtocolError("upload requires reserved replay subject")
    if capability.scope == BOT_ACT and capability.binding.bot_id == "replay":
        raise ProtocolError("reserved replay subject")


def _check_enrollment(enrollment, capability):
    if capability.scope != BOT_ACT:
        return
    expected = Enrollment(
        bot_id=capability.binding.bot_id,
        audience=capability.binding.audience,
        issuer=capability.issuer,
        issuer_key_id=capability.issuer_key_id,
    )
    if enrollment != expected or type(enrollment.protocol_version) is not int:
        raise ProtocolError("explicit matching bot SDK enrollment required")


def issue_capability(private_key, *, issuer, binding, scope, limits, now, ttl,
                     enrollment=None):
    """Central-only operation; caller must authorize the lease before issuing."""
    if not isinstance(private_key, Ed25519PrivateKey):
        raise ProtocolError("Ed25519 private key required")
    _integer(now, "now", 0, 2**53 - 1)
    _integer(ttl, "ttl", 1, MAX_TTL_SECONDS)
    capability = Capability(
        issuer=issuer,
        issuer_key_id=key_id(private_key.public_key()),
        capability_id="cap-" + secrets.token_urlsafe(24),
        binding=binding,
        scope=scope,
        issued_at=now,
        expires_at=now + ttl,
        limits=limits,
    )
    _validate_capability(capability)
    _check_enrollment(enrollment, capability)
    return _sign(private_key, "capability", asdict(capability))


def verify_capability(public_key, token, *, issuer, binding, scope, now,
                      enrollment=None):
    """Verify with a pinned key and locally configured expected resource IDs."""
    claims = _verify(public_key, "capability", token)
    _keys(claims, Capability.__dataclass_fields__)
    _keys(claims["binding"], Binding.__dataclass_fields__)
    _keys(claims["limits"], Limits.__dataclass_fields__)
    capability = Capability(**{
        **claims,
        "binding": Binding(**claims["binding"]),
        "limits": Limits(**claims["limits"]),
    })
    _validate_capability(capability)
    if capability.issuer != issuer or capability.issuer_key_id != key_id(public_key):
        raise ProtocolError("issuer pin mismatch")
    if capability.binding != binding or capability.scope != scope:
        raise ProtocolError("capability binding or scope mismatch")
    _check_enrollment(enrollment, capability)
    _check_time(capability, now)
    return capability


def _check_time(capability, now):
    _integer(now, "now", 0, 2**53 - 1)
    if not capability.issued_at <= now < capability.expires_at:
        raise ProtocolError("capability not yet valid or expired")


def _validate_runner_policy(policy, now):
    if type(policy.protocol_version) is not int or policy.protocol_version != PROTOCOL_VERSION:
        raise ProtocolError("unsupported runner policy version")
    _identifier(policy.issuer, "issuer")
    _digest(policy.issuer_key_id, "issuer_key_id")
    _digest(policy.runner_key_id, "runner_key_id")
    _integer(policy.revision, "revision", 1, 2**53 - 1)
    _integer(policy.max_parallel_matches, "max_parallel_matches", 0, 16)
    _integer(policy.issued_at, "issued_at", 0, 2**53 - 1)
    _integer(policy.expires_at, "expires_at", 0, 2**53 - 1)
    if not 0 < policy.expires_at - policy.issued_at <= MAX_TTL_SECONDS:
        raise ProtocolError("invalid runner policy lifetime")
    _integer(now, "now", 0, 2**53 - 1)
    if not policy.issued_at <= now < policy.expires_at:
        raise ProtocolError("runner policy not yet valid or expired")


def issue_runner_policy(private_key, *, issuer, runner_key_id, revision,
                        max_parallel_matches, now, ttl):
    """Central-only config grant; authorization/storage remain adapter duties."""
    if not isinstance(private_key, Ed25519PrivateKey):
        raise ProtocolError("Ed25519 private key required")
    _integer(ttl, "ttl", 1, MAX_TTL_SECONDS)
    _integer(now, "now", 0, 2**53 - 1)
    policy = RunnerPolicy(
        issuer=issuer, issuer_key_id=key_id(private_key.public_key()),
        runner_key_id=runner_key_id, revision=revision,
        max_parallel_matches=max_parallel_matches,
        issued_at=now, expires_at=now + ttl,
    )
    _validate_runner_policy(policy, now)
    return _sign(private_key, "runner-policy", asdict(policy))


def verify_runner_policy(public_key, token, *, issuer, runner_key_id, now):
    claims = _verify(public_key, "runner-policy", token)
    _keys(claims, RunnerPolicy.__dataclass_fields__)
    policy = RunnerPolicy(**claims)
    _validate_runner_policy(policy, now)
    if policy.issuer != issuer or policy.issuer_key_id != key_id(public_key):
        raise ProtocolError("runner policy issuer pin mismatch")
    if policy.runner_key_id != runner_key_id:
        raise ProtocolError("runner policy key mismatch")
    return policy


def _request_claims(token, method, target, sequence, body, now):
    _integer(sequence, "sequence", 0, 100_000)
    _integer(now, "now", 0, 2**53 - 1)
    if method not in ("POST", "PUT"):
        raise ProtocolError("unsupported method")
    if not isinstance(target, str) or not target.startswith("/") or len(target) > 512:
        raise ProtocolError("invalid request target")
    if not isinstance(body, bytes):
        raise ProtocolError("body must be exact wire bytes")
    return {
        "capability_sha256": hashlib.sha256(token.encode("ascii")).hexdigest(),
        "method": method,
        "target": target,
        "sequence": sequence,
        "body_sha256": hashlib.sha256(body).hexdigest(),
        "issued_at": now,
    }


def sign_request(private_key, token, *, method, target, sequence, body, now):
    """Runner PoP over exact body bytes, request target, and capability digest."""
    return _sign(private_key, "request", _request_claims(
        token, method, target, sequence, body, now,
    ))


class CapabilityGate:
    """In-memory receiver policy, NOT a durable/distributed quota store.

    A retry is authorized only for an identical method/target/body/sequence.
    The adapter must return its cached response, not execute the operation again.
    Use one gate per capability, persist counters/results before real deployment,
    and rate-limit all wire attempts separately (including rejected/retried ones).
    """

    def __init__(self, issuer_public_key, runner_public_key, token, *, issuer,
                 binding, scope, now, enrollment=None):
        self.capability = verify_capability(
            issuer_public_key, token, issuer=issuer, binding=binding, scope=scope,
            now=now, enrollment=enrollment,
        )
        if key_id(runner_public_key) != binding.runner_key_id:
            raise ProtocolError("runner key mismatch")
        self._token = token
        self._runner_public_key = runner_public_key
        self._requests = {}
        self._total_bytes = 0
        self._closed = False
        self._lock = threading.Lock()

    def close(self):
        """Local cancellation; transport must deliver authenticated revocations."""
        with self._lock:
            self._closed = True

    def authorize(self, proof, *, method, target, body, now):
        with self._lock:
            return self._authorize(proof, method=method, target=target, body=body, now=now)

    def _authorize(self, proof, *, method, target, body, now):
        if self._closed:
            raise ProtocolError("capability closed")
        _check_time(self.capability, now)
        expected_route = {
            BOT_ACT: ("POST", "/v1/act"),
            REPLAY_UPLOAD: ("PUT", "/v1/peer/replay"),
        }[self.capability.scope]
        if (method, target) != expected_route:
            raise ProtocolError("scope does not authorize this route")
        limits = self.capability.limits
        if not isinstance(body, bytes) or len(body) > limits.max_request_bytes:
            raise ProtocolError("request byte limit exceeded")
        claims = _verify(self._runner_public_key, "request", proof)
        _keys(claims, (
            "capability_sha256", "method", "target", "sequence", "body_sha256", "issued_at",
        ))
        expected = _request_claims(
            self._token, method, target, claims["sequence"], body, claims["issued_at"],
        )
        if claims != expected:
            raise ProtocolError("request proof binding mismatch")
        if not self.capability.issued_at <= claims["issued_at"] <= now:
            raise ProtocolError("request proof not yet valid")
        if now - claims["issued_at"] > PROOF_WINDOW_SECONDS:
            raise ProtocolError("stale request proof")
        sequence = claims["sequence"]
        fingerprint = (method, target, claims["body_sha256"])
        if sequence in self._requests:
            if self._requests[sequence] != fingerprint:
                raise ProtocolError("conflicting retry")
            return Acceptance(sequence=sequence, is_retry=True)
        if sequence != len(self._requests):
            raise ProtocolError("out-of-order sequence")
        if len(self._requests) >= limits.max_requests:
            raise ProtocolError("request count limit exceeded")
        if self._total_bytes + len(body) > limits.max_total_bytes:
            raise ProtocolError("total byte limit exceeded")
        self._requests[sequence] = fingerprint
        self._total_bytes += len(body)
        return Acceptance(sequence=sequence, is_retry=False)


def validate_replay_metadata(metadata, artifact, *, binding, max_bytes):
    """Validate bounded opaque replay bytes and a claimed result, NOT fairness.

    No simulator, deserializer, decompressor, filesystem path, or replay parser
    is invoked. A production adapter must enforce streaming limits BEFORE buffering.
    """
    _integer(max_bytes, "max_bytes", 1, MAX_REPLAY_BYTES)
    _validate_binding(binding)
    _keys(metadata, (
        "protocol_version", "match_id", "lease_id", "manifest_sha256",
        "replay_sha256", "replay_bytes", "score_team1", "score_team2",
    ))
    if type(metadata["protocol_version"]) is not int or metadata["protocol_version"] != PROTOCOL_VERSION:
        raise ProtocolError("unsupported replay metadata version")
    for name in ("match_id", "lease_id", "manifest_sha256"):
        if metadata[name] != getattr(binding, name):
            raise ProtocolError("replay binding mismatch")
    _digest(metadata["replay_sha256"], "replay_sha256")
    _integer(metadata["replay_bytes"], "replay_bytes", 1, max_bytes)
    for name in ("score_team1", "score_team2"):
        _integer(metadata[name], name, 0, 10_000)
    if not isinstance(artifact, bytes) or len(artifact) != metadata["replay_bytes"]:
        raise ProtocolError("replay size mismatch")
    if hashlib.sha256(artifact).hexdigest() != metadata["replay_sha256"]:
        raise ProtocolError("replay digest mismatch")
    return dict(metadata)
