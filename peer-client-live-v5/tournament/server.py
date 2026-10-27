"""Participant upgrade: normal bearer bot plus explicitly opt-in peer hosting.

The normal runtime is loaded unchanged from tournament/normal_server.py in a
bundle, or clients/normal/tournament/server.py in a source checkout. No student
implementation is bundled or duplicated here.
"""

import argparse
import hashlib
import importlib.util
import os
from pathlib import Path
import sys
import threading


HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
SOURCE_NORMAL = HERE.parents[1] / "normal" / "tournament" / "server.py"
if SOURCE_NORMAL.is_file():
    PROJECT_ROOT = HERE.parents[2]
for path in (PROJECT_ROOT / "support" / "runtime", PROJECT_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from tournament import peer_protocol
from tournament import peer_sdk
from tournament import peer_wire


def load_normal_server():
    path = HERE / "normal_server.py"
    if not path.is_file():
        path = SOURCE_NORMAL
    if not path.is_file():
        raise RuntimeError("unchanged normal_server.py is required in the participant bundle")
    spec = importlib.util.spec_from_file_location("tournament_peer_normal_server", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def attach_normal(normal, *, token, state_dir, central_url=peer_sdk.DEFAULT_CENTRAL_URL, **kwargs):
    """Reuse the normal Agent/session handler and verify protobuf identity too."""
    normal.app.config["API_TOKEN"] = token

    def validate(payload):
        world = normal._decode(payload["world_model"], normal.pb2.WorldModel)
        if f"{world.our_team_name}:{world.self.uniform_number}" != payload["player_id"]:
            raise ValueError("world/player identity mismatch")

    return peer_sdk.attach(normal.app, token=token, state_dir=state_dir,
                           central_url=central_url, payload_validator=validate, **kwargs)


def engine_identity(root, expected=None):
    """Fingerprint the trusted local bundle; runner verifies every entry later."""
    root = Path(root).expanduser().resolve()
    path = root / "engine-manifest.json"
    if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("a local public engine bundle with engine-manifest.json is required")
    manifest = peer_sdk._json(path.read_bytes())
    digest = hashlib.sha256(peer_wire.canonical(manifest)).hexdigest()
    client_path = root / "client-manifest.json"
    if client_path.is_file():
        if client_path.stat().st_size > 64 * 1024:
            raise ValueError("invalid local client manifest size")
        client = peer_sdk._json(client_path.read_bytes())
        if client.get("protocol_version") != 1 or client.get("engine_root") != ".":
            raise ValueError("unsupported local client manifest")
        pinned = client.get("engine_sha256")
        peer_protocol._digest(pinned, "engine_sha256")
        if pinned != digest:
            raise ValueError("public client/engine fingerprint mismatch")
        expected = expected or pinned
    if expected is not None and expected != digest:
        raise ValueError("local engine fingerprint mismatch")
    return root, digest


def start_peer(state, *, central_url, team, token, engine_root, engine_sha256,
               local_max_matches, stop_event):
    """Enroll after the HTTP listener starts; independent runner owns polling."""
    from tournament.peer_live_runner import start_runner

    while not stop_event.is_set():
        try:
            enrollment = state.enroll_runner(
                central_url=central_url, team=team, token=token,
                engine_sha256=engine_sha256, local_max_matches=local_max_matches,
            )
            handle = start_runner(
                enrollment, state.runner_key(), central_url=central_url,
                engine_root=engine_root, engine_sha256=engine_sha256,
                local_max_matches=local_max_matches, work_root=state.directory / "matches",
                stop_event=stop_event,
            )
            return handle
        except peer_protocol.ProtocolError as exc:
            # Protocol errors are fixed codes (no URLs, bodies, or credentials).
            print(f"Peer enrollment/start unavailable: {exc}.", flush=True)
        except Exception:
            # Other errors may contain HTTP bodies, URLs or credentials.
            print("Peer enrollment/start unavailable; retrying.", flush=True)
        if stop_event.wait(10):
            break
    return None


def argument_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", default="src/student/agent.py")
    parser.add_argument("--class", dest="agent_class", default="Agent1")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--token")
    parser.add_argument("--team")
    parser.add_argument("--peer", action="store_true", help="explicitly enable independent Custom peer hosting")
    parser.add_argument("--central-url", default=peer_sdk.DEFAULT_CENTRAL_URL)
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--engine-root", type=Path, default=PROJECT_ROOT)
    parser.add_argument("--engine-sha256")
    parser.add_argument("--local-max-matches", type=int, default=None,
                        help="your final local ceiling (1..16; saved choice, otherwise 3)")
    return parser


def main(argv=None):
    parser = argument_parser()
    args = parser.parse_args(argv)
    if args.local_max_matches is not None and not 1 <= args.local_max_matches <= 16:
        parser.error("local maximum must be between 1 and 16")
    if not 1 <= args.port <= 65535:
        parser.error("invalid HTTP port")
    central = peer_sdk._https_url(args.central_url.rstrip("/"))
    root, digest = None, None
    if args.peer:
        try:
            root, digest = engine_identity(args.engine_root, args.engine_sha256)
        except ValueError as exc:
            parser.error(str(exc))
    path = Path(args.agent).expanduser()
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    path = path.resolve()
    if not path.is_file():
        parser.error("configured agent file not found")
    state = peer_sdk.ParticipantState(args.state_dir)
    args.local_max_matches = state.local_limit(args.local_max_matches)
    team, token = state.credentials(team=args.team, token=args.token)
    normal = load_normal_server()
    normal.agent_path = path
    normal.agent_class_name = args.agent_class
    os.environ["SANDBOX"] = "1"
    normal.arm([str(path)])
    attach_normal(normal, token=token, state_dir=state.directory, central_url=central)
    stop = threading.Event()
    handles = []
    worker = None
    if args.peer:
        def bootstrap():
            handle = start_peer(state, central_url=central, team=team, token=token,
                                engine_root=root, engine_sha256=digest,
                                local_max_matches=args.local_max_matches, stop_event=stop)
            if handle is not None:
                handles.append(handle)
                if stop.is_set():
                    handle.close()
        worker = threading.Thread(target=bootstrap, name="peer-bootstrap", daemon=True)
        worker.start()
    print("Bot wrapper ready; credentials stored privately (never printed).", flush=True)
    print("Peer hosting enabled." if args.peer else "Central bearer mode; peer hosting disabled.", flush=True)
    try:
        normal.app.run(host=args.host, port=args.port, threaded=True, use_reloader=False)
    finally:
        stop.set()
        if worker is not None:
            worker.join(timeout=20)
        for handle in handles:
            handle.close()


if __name__ == "__main__":
    main()
