import base64
import os
import time

import requests
from src.student.interface import Agent
from src.student.framework.world import _unwrap
from google.protobuf.message import DecodeError
import service_pb2 as pb2


class _RemoteAgent(Agent):
    endpoint_key = ""
    token_key = ""

    def __init__(self):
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
        if not endpoint or not token:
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
                "ceiling_ms": self._env_float("BUDGET_CEILING_MS", 1000.0),
                "hard_ms": self._env_float("BUDGET_HARD_MS", 1500.0),
                "max_cuts": int(self._env_float("BUDGET_MAX_CUTS", 5.0)),
            },
        }

        if not self.initialized:
            payload["init"] = self._init_payload(raw)

        # the engine's ceiling is raised for slow tunnels (network slack); the
        # thinking time a bot is told stays at the usual 1 s
        configured_ceiling_ms = max(
            1.0, min(self._env_float("BUDGET_CEILING_MS", 1000.0),
                     self._env_float("TOURNAMENT_BOT_CEILING_MS", 1000.0))
        )
        budget = getattr(raw, "budget", None)
        remaining_ms = getattr(budget, "decision_remaining_ms", configured_ceiling_ms)
        try:
            remaining_ms = float(remaining_ms)
        except (TypeError, ValueError):
            remaining_ms = configured_ceiling_ms
        payload["budget"]["ceiling_ms"] = max(
            1.0,
            min(
                configured_ceiling_ms,
                remaining_ms - self._network_margin_ms - self._decision_safety_ms,
            ),
        )

        request_started = time.perf_counter()
        response = self.session.post(
            endpoint + "/v1/act",
            json=payload,
            headers={"Authorization": f"Bearer {token}"},
            timeout=self._env_float("TOURNAMENT_REQUEST_TIMEOUT", 1.2),
        )
        if response.status_code == 409 and self.initialized:
            payload["init"] = self._init_payload(raw)
            response = self.session.post(
                endpoint + "/v1/act",
                json=payload,
                headers={"Authorization": f"Bearer {token}"},
                timeout=self._env_float("TOURNAMENT_REQUEST_TIMEOUT", 1.2),
            )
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
            return float(os.environ.get(name, default))
        except (TypeError, ValueError):
            return float(default)


class RemoteLeft(_RemoteAgent):
    endpoint_key = "TOURNAMENT_LEFT_ENDPOINT"
    token_key = "TOURNAMENT_LEFT_TOKEN"


class RemoteRight(_RemoteAgent):
    endpoint_key = "TOURNAMENT_RIGHT_ENDPOINT"
    token_key = "TOURNAMENT_RIGHT_TOKEN"
