import base64
import math
import os
import time

import requests
from urllib3.util import Timeout
from src.student.interface import Agent
from src.student.framework.world import _unwrap
from google.protobuf.message import DecodeError
import service_pb2 as pb2


class _RemoteAgent(Agent):
    endpoint_key = ""
    token_key = ""

    def __init__(self):
        self._peer_spec = os.environ.get("TOURNAMENT_PEER_SPEC")
        if self._peer_spec:
            from tournament.peer_wire import public_session
            self.session = public_session()
        else:
            self.session = requests.Session()
        self.initialized = False
        self.sequence = 0
        self._network_margin_ms = max(
            0.0, self._env_float("TOURNAMENT_NETWORK_MARGIN_MS", 900.0)
        )
        self._network_margin_floor_ms = max(
            0.0, self._env_float("TOURNAMENT_NETWORK_MARGIN_FLOOR_MS", 100.0)
        )
        self._decision_safety_ms = max(
            0.0, self._env_float("TOURNAMENT_DECISION_SAFETY_MS", 50.0)
        )

    def on_ball(self, agent) -> None:
        self._call("on_ball", agent)

    def off_ball(self, agent) -> None:
        self._call("off_ball", agent)

    def _call(self, phase, agent):
        endpoint = os.environ.get(self.endpoint_key, "").rstrip("/")
        token = os.environ.get(self.token_key, "")
        if not endpoint or (not token and not self._peer_spec):
            raise RuntimeError(f"missing tournament endpoint settings for {self.endpoint_key}")

        raw = _unwrap(agent)
        wm = raw.wm
        position = None
        try:
            home = raw.strategy.get_position(wm.self.uniform_number, raw)
            position = [home.x(), home.y()] if home is not None else None
        except (AttributeError, KeyError, TypeError):
            pass

        payload = {
            "protocol_version": 1,
            "match_id": os.environ.get("TOURNAMENT_MATCH_ID", "match"),
            "player_id": f"{wm.our_team_name}:{wm.self.uniform_number}",
            "phase": phase,
            "sequence": self.sequence,
            "world_model": self._encode(wm),
            "home_position": position,
            "budget": {
                "match_ms": self._env_float("BUDGET_MATCH_MS", 0.0),
                "ceiling_ms": self._env_float(
                    "TOURNAMENT_BOT_CEILING_MS",
                    self._env_float("BUDGET_CEILING_MS", 1000.0),
                ),
                "hard_ms": self._env_float(
                    "TOURNAMENT_BOT_HARD_MS",
                    self._env_float("BUDGET_HARD_MS", 1500.0),
                ),
                "max_cuts": int(self._env_float("BUDGET_MAX_CUTS", 5.0)),
            },
        }

        if not self.initialized:
            payload["init"] = self._init_payload(raw)

        request_started = time.perf_counter()
        response = self._post_action(endpoint, token, payload, raw)
        if response.status_code == 409 and self.initialized:
            payload["init"] = self._init_payload(raw)
            response = self._post_action(endpoint, token, payload, raw)
        response.raise_for_status()
        result = response.json()
        elapsed_ms = (time.perf_counter() - request_started) * 1000.0
        try:
            remote_wall_ms = float(result["wall_ms"])
        except (KeyError, TypeError, ValueError):
            remote_wall_ms = None
        if remote_wall_ms is not None:
            observed_margin_ms = max(0.0, elapsed_ms - remote_wall_ms)
            adjusted_margin_ms = max(
                observed_margin_ms,
                self._network_margin_ms * 0.65 + observed_margin_ms * 0.35,
            )
            self._network_margin_ms = max(
                self._network_margin_floor_ms, adjusted_margin_ms
            )
        self.initialized = True
        self.sequence += 1
        for encoded in result.get("actions", []):
            try:
                raw.add_action(pb2.PlayerAction.FromString(base64.b64decode(encoded)))
            except (DecodeError, ValueError) as exc:
                raise RuntimeError("tournament endpoint returned an invalid action") from exc

    def _post_action(self, endpoint, token, payload, raw):
        configured_ms = self._env_float("BUDGET_CEILING_MS", 1000.0)
        budget = getattr(raw, "budget", None)
        remaining_ms = getattr(budget, "decision_remaining_ms", configured_ms)
        try:
            remaining_ms = float(remaining_ms)
        except (TypeError, ValueError):
            remaining_ms = configured_ms
        if not math.isfinite(remaining_ms):
            remaining_ms = configured_ms
        timeout = min(
            self._env_float("TOURNAMENT_REQUEST_TIMEOUT", 5.0),
            (remaining_ms - self._decision_safety_ms) / 1000.0,
        )
        if timeout <= 0:
            raise requests.Timeout("Remote bridge decision deadline exhausted")
        payload["budget"]["ceiling_ms"] = max(
            1.0,
            min(
                payload["budget"]["ceiling_ms"],
                remaining_ms - self._network_margin_ms - self._decision_safety_ms,
            ),
        )
        if self._peer_spec:
            return self._post_peer_action(endpoint, payload, raw, timeout)
        return self.session.post(
            endpoint + "/v1/act",
            json=payload,
            headers={"Authorization": f"Bearer {token}"},
            timeout=Timeout(total=timeout, connect=timeout, read=timeout),
            allow_redirects=False,
        )

    def _post_peer_action(self, endpoint, payload, raw, timeout):
        from tournament import peer_protocol as protocol, peer_wire as wire
        from tournament.peer_execution import allocate_sequence
        from tournament.peer_live_runner import _read_json

        spec = _read_json(self._peer_spec)
        assignment = spec["assignment"]
        index = 0 if self.endpoint_key == "TOURNAMENT_LEFT_ENDPOINT" else 1
        team = assignment["manifest"]["teams"][index]
        if endpoint != team["endpoint"]:
            raise RuntimeError("peer endpoint does not match fixed assignment")
        key = wire.load_private(spec["private_key"])
        token = assignment["grants"][index]["capability"]
        sequence = allocate_sequence(self._peer_spec + ".sqlite3", token)
        body = wire.canonical(payload)
        if len(body) > 2 * 1024 * 1024:
            raise RuntimeError("peer action exceeds byte limit")
        proof = protocol.sign_request(key, token, method="POST", target="/v1/act",
                                      sequence=sequence, body=body, now=int(time.time()))
        headers = {"Content-Type": "application/json", "Peer-Capability": token,
                   "Peer-Proof": proof, "Peer-Runner-Key": wire.public_b64(key.public_key())}
        started = time.monotonic()
        # One exact wire retry: receiver's durable ledger returns a cached result,
        # never a second student decision. No bearer fallback, even on errors.
        for attempt in range(2):
            remaining = timeout - (time.monotonic() - started)
            if remaining <= 0:
                raise requests.Timeout("Peer bridge decision deadline exhausted")
            try:
                response = self.session.post(
                    endpoint + "/v1/act", data=body, headers=headers,
                    timeout=Timeout(total=remaining, connect=remaining, read=remaining),
                    allow_redirects=False, stream=True,
                )
                with response:
                    data = bytearray()
                    for chunk in response.iter_content(4096):
                        data.extend(chunk)
                        if len(data) > 256 * 1024:
                            raise RuntimeError("peer action response exceeds byte limit")
                        if time.monotonic() - started >= timeout:
                            raise requests.Timeout("Peer bridge response deadline exhausted")
                    response._content = bytes(data)
                    response._content_consumed = True
                return response
            except (requests.ConnectionError, requests.Timeout):
                if attempt:
                    raise

    def _init_payload(self, raw):
        return {
            "server_params": self._encode(raw.server_params),
            "player_params": self._encode(raw.player_params),
            "player_types": {
                str(key): self._encode(value)
                for key, value in raw.player_types.items()
            },
            "memory": {
                "dash_distance_tables": {
                    str(key): list(value)
                    for key, value in raw.memory.dash_distance_tables.items()
                }
            },
        }

    @staticmethod
    def _encode(message):
        return base64.b64encode(message.SerializeToString()).decode("ascii")

    @staticmethod
    def _env_float(name, default):
        try:
            value = float(os.environ.get(name, default))
            return value if math.isfinite(value) else float(default)
        except (TypeError, ValueError):
            return float(default)


class RemoteLeft(_RemoteAgent):
    endpoint_key = "TOURNAMENT_LEFT_ENDPOINT"
    token_key = "TOURNAMENT_LEFT_TOKEN"


class RemoteRight(_RemoteAgent):
    endpoint_key = "TOURNAMENT_RIGHT_ENDPOINT"
    token_key = "TOURNAMENT_RIGHT_TOKEN"
