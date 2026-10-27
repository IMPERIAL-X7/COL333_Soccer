"""Shared, bounded wire helpers for the live peer transport."""

import hashlib
import ipaddress
import json
import secrets
import socket
import ssl
import time
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3 import HTTPSConnectionPool
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from tournament import peer_protocol as protocol


CONTROL_DOMAIN = b"football-peer-control/v1\x00"


def canonical(value):
    return protocol._canonical(value)


def public_b64(key):
    return protocol._b64(key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))


def private_b64(key):
    return protocol._b64(key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()))


def load_public(value):
    return Ed25519PublicKey.from_public_bytes(protocol._unb64(value))


def load_private(value):
    return Ed25519PrivateKey.from_private_bytes(protocol._unb64(value))


def control_headers(key, token, method, target, body, now=None):
    claims = {
        "method": method, "target": target,
        "body_sha256": hashlib.sha256(body).hexdigest(),
        "issued_at": int(time.time()) if now is None else now,
        "nonce": secrets.token_hex(16),
    }
    payload = canonical(claims)
    proof = protocol._b64(payload) + "." + protocol._b64(key.sign(CONTROL_DOMAIN + payload))
    return {"Authorization": "Peer " + token, "Peer-Control": proof}


def verify_control(key, proof, method, target, body, now=None):
    if not isinstance(proof, str) or len(proof) > 4096:
        raise protocol.ProtocolError("invalid control proof")
    try:
        encoded, signature = proof.split(".")
        payload = protocol._unb64(encoded)
        key.verify(protocol._unb64(signature), CONTROL_DOMAIN + payload)
        claims = json.loads(payload, object_pairs_hook=protocol._unique_object)
        protocol._keys(claims, ("method", "target", "body_sha256", "issued_at", "nonce"))
        if canonical(claims) != payload:
            raise ValueError("noncanonical proof")
        clock = int(time.time()) if now is None else now
        protocol._integer(claims["issued_at"], "issued_at", max(0, clock - 30), clock)
        nonce = claims["nonce"]
        if not isinstance(nonce, str) or len(nonce) != 32 or any(c not in "0123456789abcdef" for c in nonce):
            raise ValueError("invalid nonce")
        if (claims["method"] != method or claims["target"] != target
                or claims["body_sha256"] != hashlib.sha256(body).hexdigest()):
            raise ValueError("control request mismatch")
        return nonce
    except Exception as exc:
        raise protocol.ProtocolError("invalid control proof") from exc


def verify_action_proof(key, token, proof, *, method, target, body, issued_at, now=None):
    """Verify proof only; receiver MUST persist quota, replay and response state.

    Live SDK sequences may arrive concurrently out of order. A durable unique
    (capability, sequence) ledger replaces the prototype's in-memory ordered gate.
    """
    clock = int(time.time()) if now is None else now
    claims = protocol._verify(key, "request", proof)
    protocol._keys(claims, ("capability_sha256", "method", "target", "sequence", "body_sha256", "issued_at"))
    expected = protocol._request_claims(token, method, target, claims["sequence"], body, claims["issued_at"])
    if claims != expected or not max(issued_at, clock - 30) <= claims["issued_at"] <= clock:
        raise protocol.ProtocolError("invalid request proof binding or time")
    return claims["sequence"]


def public_url(value):
    """Validate a fixed public HTTPS endpoint, never credentials or URL fragments."""
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.port not in (None, 443)):
        raise protocol.ProtocolError("peer endpoints require public HTTPS on port 443")
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(parsed.hostname, 443, type=socket.SOCK_STREAM)}
    except OSError as exc:
        raise protocol.ProtocolError("peer endpoint DNS unavailable") from exc
    if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise protocol.ProtocolError("peer endpoint must resolve only to public addresses")
    return parsed.hostname, sorted(addresses)[0]


class PublicHTTPSAdapter(HTTPAdapter):
    """Pin approved DNS results to TLS connections, retaining SNI/hostname checks.

    No proxy/environment override, redirect, or second unvalidated DNS lookup is
    involved. Each Session is short-lived (one control loop or match).
    """

    def __init__(self):
        super().__init__(max_retries=0)
        self._peer_pools = {}

    def get_connection(self, url, proxies=None):
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.port not in (None, 443)):
            raise protocol.ProtocolError("invalid peer HTTPS destination")
        hostname = parsed.hostname
        if hostname not in self._peer_pools:
            host, address = public_url(url)
            self._peer_pools[host] = HTTPSConnectionPool(
                address, port=443, server_hostname=host, assert_hostname=host,
                ssl_context=ssl.create_default_context(), maxsize=32, block=True,
            )
        return self._peer_pools[hostname]

    def get_connection_with_tls_context(self, request, verify, proxies=None, cert=None):
        return self.get_connection(request.url)

    def add_headers(self, request, **kwargs):
        request.headers["Host"] = urlsplit(request.url).hostname

    def close(self):
        for pool in self._peer_pools.values():
            pool.close()
        super().close()


class RejectHTTPAdapter(HTTPAdapter):
    def send(self, request, **kwargs):
        raise protocol.ProtocolError("peer transport requires HTTPS")


def public_session():
    session = requests.Session()
    session.trust_env = False
    session.mount("http://", RejectHTTPAdapter())
    session.mount("https://", PublicHTTPSAdapter())
    return session
