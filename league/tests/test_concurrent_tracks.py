import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

# Never start service workers or open the live database during test imports.
with patch("threading.Thread.start"), patch("sqlite3.connect"):
    import app


engine_config = app.engine_config
start_match_worker = app.start_match_worker


class MatchTestCase(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(directory)
        self.bots = [
            {"id": name, "name": name.upper(), "endpoint": f"https://{name}.example", "token": "test-token"}
            for name in ("a", "b", "c", "d")
        ]
        for name, value in (
            ("INSTANCE", self.root), ("DATABASE", self.root / "matches.sqlite3"),
            ("MATCH_LOG_DIR", self.root / "logs"), ("REPLAY_DIR", self.root / "replays"),
            ("catalog", self.bots), ("catalog_state", "ready"),
            ("bot_statuses", {bot["id"]: {"status": "reachable", "checked_at": "now"} for bot in self.bots}),
            ("next_elo_pair_attempt", 0), ("matches_recovered", False), ("match_workers", {}),
        ):
            self.enterContext(patch.object(app, name, value))
        self.engine = {
            "root": self.root, "python": Path(app.sys.executable), "config": self.root / "tournament.conf",
            "team_size": 5, "half_time": 75, "timeout": 420,
            "ports": {"custom": 6200, "elo": 6210},
        }
        self.enterContext(patch.object(app, "engine_config", return_value=(self.engine, "ready")))
        self.check = self.enterContext(patch.object(app, "check_bot_for_match", side_effect=self.healthy))
        self.enterContext(patch.object(app.random, "sample", side_effect=lambda values, count: list(values)[:count]))
        self.enterContext(patch.object(app, "start_match_worker"))
        app.ensure_rating_rows(self.bots)

    def healthy(self, bot):
        return bot["id"], {"status": "reachable", "checked_at": "now"}, True, None

    def queue(self, match_id, slot, first="a", second="b", status="queued"):
        with app.database() as db:
            db.execute(
                """INSERT INTO matches (
                    id, slot, mode, team1_id, team1_name, team2_id, team2_name, status, accepted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (match_id, slot, slot, first, first.upper(), second, second.upper(), status, app.now_iso()),
            )
            db.execute("UPDATE slots SET match_id = ? WHERE name = ?", (match_id, slot))

    def custom(self, first="a", second="b"):
        with app.app.test_client() as client:
            with client.session_transaction() as session:
                session["username"] = "tester_pair"
            return client.post("/api/matches", json={"mode": "custom", "team1": first, "team2": second})

    def active(self):
        with app.database() as db:
            return [dict(row) for row in db.execute("SELECT * FROM matches WHERE status IN ('queued', 'running')")]


class ConcurrentTrackTests(MatchTestCase):
    def test_disjoint_custom_and_elo_can_both_run(self):
        self.assertEqual(self.custom().status_code, 202)
        self.assertIsNotNone(app.pair_next_elo_match())
        with ThreadPoolExecutor(max_workers=2) as pool:
            matches = list(pool.map(app.claim_next_match, app.MATCH_SLOTS))
        self.assertEqual({match["slot"] for match in matches}, {"custom", "elo"})
        self.assertEqual(len([match for match in self.active() if match["status"] == "running"]), 2)
        self.assertEqual(
            {matches[0]["team1_id"], matches[0]["team2_id"]}
            & {matches[1]["team1_id"], matches[1]["team2_id"]}, set(),
        )

    def test_custom_queues_for_bot_reserved_on_either_side_of_elo(self):
        for status in ("queued", "running"):
            for bot_id in ("a", "b"):
                with self.subTest(status=status, bot_id=bot_id):
                    with app.database() as db:
                        db.execute("DELETE FROM matches")
                        db.execute("UPDATE slots SET match_id = NULL")
                    self.queue("ranked", "elo", status=status)
                    response = self.custom(bot_id, "c")
                    self.assertEqual(response.status_code, 202)
                    if status == "queued":
                        app.claim_next_match("elo")
                    self.assertIsNone(app.claim_next_match("custom"))
                    self.assertEqual(len(self.active()), 2)

    def test_elo_excludes_custom_reservations(self):
        for status in ("queued", "running"):
            with self.subTest(status=status):
                with app.database() as db:
                    db.execute("DELETE FROM matches")
                    db.execute("UPDATE slots SET match_id = NULL")
                app.next_elo_pair_attempt = 0
                self.queue("custom", "custom", status=status)
                match_id = app.pair_next_elo_match()
                self.assertIsNotNone(match_id)
                ranked = next(match for match in self.active() if match["id"] == match_id)
                self.assertEqual({ranked["team1_id"], ranked["team2_id"]}, {"c", "d"})

    def test_elo_waits_when_fewer_than_two_bots_are_idle(self):
        app.catalog = self.bots[:3]
        self.queue("custom", "custom")
        self.assertIsNone(app.pair_next_elo_match())
        self.check.assert_not_called()

    def test_racing_custom_and_elo_cannot_run_the_same_bot(self):
        checks_started = threading.Barrier(2)

        def check(bot):
            if bot["id"] == "a":
                checks_started.wait(timeout=5)
            return self.healthy(bot)

        self.check.side_effect = check
        with ThreadPoolExecutor(max_workers=2) as pool:
            custom = pool.submit(self.custom)
            ranked = pool.submit(app.pair_next_elo_match)
            response = custom.result(timeout=10)
            ranked.result(timeout=10)
        self.assertEqual(response.status_code, 202)
        with ThreadPoolExecutor(max_workers=2) as pool:
            claims = list(pool.map(app.claim_next_match, app.MATCH_SLOTS))
        self.assertEqual(sum(match is not None for match in claims), 1)
        running = [match for match in self.active() if match["status"] == "running"]
        self.assertEqual(len(running), 1)

    def test_racing_custom_requests_queue_but_only_one_can_run(self):
        checks_started = threading.Barrier(2)

        def check(bot):
            if bot["id"] in {"a", "c"}:
                checks_started.wait(timeout=5)
            return self.healthy(bot)

        self.check.side_effect = check
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda pair: self.custom(*pair), [("a", "b"), ("c", "d")]))
        self.assertEqual([response.status_code for response in responses], [202, 202])
        self.assertEqual(len(self.active()), 2)
        self.assertIsNotNone(app.claim_next_match("custom"))
        self.assertIsNone(app.claim_next_match("custom"))

    def test_track_cannot_claim_the_other_tracks_match(self):
        self.queue("ranked-first", "elo")
        self.assertIsNone(app.claim_next_match("custom"))
        self.assertEqual(app.claim_next_match("elo")["id"], "ranked-first")

    def test_legacy_overlapping_queue_waits_until_other_track_finishes(self):
        self.queue("ranked", "elo")
        self.queue("custom", "custom", "a", "c")
        ranked = app.claim_next_match("elo")
        self.assertIsNone(app.claim_next_match("custom"))
        app.fail_match(ranked, "failed", "test cleanup")
        self.assertEqual(app.claim_next_match("custom")["id"], "custom")

    def test_racing_legacy_overlaps_never_run_together(self):
        self.queue("ranked", "elo")
        self.queue("custom", "custom", "a", "c")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(app.claim_next_match, app.MATCH_SLOTS))
        self.assertEqual(sum(match is not None for match in results), 1)

    def test_same_track_cannot_run_a_second_legacy_queued_match(self):
        self.queue("custom-running", "custom", status="running")
        self.queue("custom-queued", "custom", "c", "d")
        self.assertIsNone(app.claim_next_match("custom"))

    def test_two_workers_do_not_claim_the_same_queued_match(self):
        self.queue("custom", "custom")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(app.claim_next_match, ["custom", "custom"]))
        self.assertEqual(sum(match is not None for match in results), 1)

    def test_public_state_marks_reserved_bots_without_exposing_credentials(self):
        self.queue("ranked", "elo")
        state = app.public_state()
        self.assertEqual({bot["id"] for bot in state["bots"] if bot["busy"]}, {"a", "b"})
        for bot in state["bots"]:
            self.assertNotIn("endpoint", bot)
            self.assertNotIn("token", bot)

    def test_match_completion_releases_only_its_track_and_reservations(self):
        self.queue("ranked", "elo")
        self.queue("custom", "custom", "c", "d")
        ranked = app.claim_next_match("elo")
        custom = app.claim_next_match("custom")
        app.complete_match(custom, {"score_team1": 2, "score_team2": 1}, "custom.rcg", "custom.log")
        with app.database() as db:
            self.assertEqual(app.busy_bot_ids(db), {"a", "b"})
            self.assertIsNone(db.execute("SELECT match_id FROM slots WHERE name='custom'").fetchone()[0])
            self.assertEqual(db.execute("SELECT match_id FROM slots WHERE name='elo'").fetchone()[0], "ranked")
            self.assertEqual(db.execute("SELECT count(*) FROM bot_ratings WHERE rating != 1000").fetchone()[0], 0)
        app.complete_match(ranked, {"score_team1": 1, "score_team2": 0}, "ranked.rcg", "ranked.log")
        with app.database() as db:
            self.assertEqual(app.busy_bot_ids(db), set())
            self.assertEqual(db.execute("SELECT rating FROM bot_ratings WHERE bot_id='a'").fetchone()[0], 1016)
            self.assertEqual(db.execute("SELECT rating FROM bot_ratings WHERE bot_id='b'").fetchone()[0], 984)

    def test_timeout_releases_only_its_own_track(self):
        self.queue("ranked", "elo")
        self.queue("custom", "custom", "c", "d")
        app.claim_next_match("elo")
        custom = app.claim_next_match("custom")
        app.fail_match(custom, "timed_out", "Match exceeded the maximum runtime")
        with app.database() as db:
            self.assertEqual(app.busy_bot_ids(db), {"a", "b"})
            self.assertEqual(db.execute("SELECT status FROM matches WHERE id='ranked'").fetchone()[0], "running")
            self.assertEqual(db.execute("SELECT match_id FROM slots WHERE name='elo'").fetchone()[0], "ranked")
            self.assertIsNone(db.execute("SELECT match_id FROM slots WHERE name='custom'").fetchone()[0])
        self.assertEqual(self.custom("c", "d").status_code, 202)

    def test_real_worker_loops_overlap_with_mocked_engine(self):
        self.queue("ranked", "elo")
        self.queue("custom", "custom", "c", "d")
        launched = threading.Barrier(2)
        failures = []

        class EndLoop(BaseException):
            pass

        def launch(match):
            launched.wait(timeout=5)
            return {"score_team1": 1, "score_team2": 0}, "test.rcg", "test.log"

        def worker(slot):
            try:
                app.match_worker_loop(slot)
            except EndLoop:
                pass
            except BaseException as exc:
                failures.append(exc)

        with patch.object(app, "launch_engine_match", side_effect=launch) as engine, patch.object(app, "pair_next_elo_match"), patch.object(app.time, "sleep", side_effect=EndLoop):
            threads = [threading.Thread(target=worker, args=(slot,)) for slot in app.MATCH_SLOTS]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
            self.assertTrue(all(not thread.is_alive() for thread in threads))
            self.assertEqual(engine.call_count, 2)
        self.assertEqual(failures, [])
        self.assertEqual(self.active(), [])
        with app.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM matches WHERE status='completed'").fetchone()[0], 2)

    def test_launch_passes_isolated_ports_and_replay_paths(self):
        source = self.root / "engine.rcg"
        source.write_text("test replay")
        output = "RESULT_JSON:" + json.dumps({
            "valid": True, "score_team1": 0, "score_team2": 0, "replay_path": str(source),
        })
        process = Mock(returncode=0)
        process.communicate.return_value = (output, None)
        with patch.object(app.subprocess, "Popen", return_value=process) as popen:
            for slot in app.MATCH_SLOTS:
                _, replay, log = app.launch_engine_match({
                    "id": slot, "mode": slot, "slot": slot, "team1_id": "a", "team2_id": "b",
                })
                self.assertEqual(Path(replay).name, f"{slot}.rcg")
                self.assertEqual(Path(log).name, f"{slot}.log")
                self.assertTrue(Path(replay).is_file())
        environments = [call.kwargs["env"] for call in popen.call_args_list]
        self.assertEqual([env["MATCH_PORT"] for env in environments], ["6200", "6210"])
        self.assertTrue(all(call.kwargs["start_new_session"] for call in popen.call_args_list))

    def test_track_port_configuration_rejects_overlapping_or_invalid_ranges(self):
        for name in (
            "a3.py", "tournament/run.py", "tournament/remote_agent.py", "tournament/tournament.conf",
            "scripts/rcssserver/rcssserver", "scripts/proxy/sample_player",
        ):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        baseline = {
            "FOOTBALL_ENGINE_ROOT": str(self.root), "FOOTBALL_ENGINE_PYTHON": app.sys.executable,
            "MATCH_PORT": "6200", "MATCH_CUSTOM_PORT": "6200", "MATCH_ELO_PORT": "6210",
        }
        cases = [("6200", "6200"), ("6200", "6201"), ("6200", "6198"), ("0", "6210"), ("6200", "65534"), ("invalid", "6210")]
        for custom, elo in cases:
            with self.subTest(custom=custom, elo=elo), patch.dict(os.environ, {**baseline, "MATCH_CUSTOM_PORT": custom, "MATCH_ELO_PORT": elo}):
                engine, message = engine_config()
                self.assertIsNone(engine)
                self.assertIn("port", message.lower())
        with patch.dict(os.environ, baseline):
            self.assertEqual(engine_config()[0]["ports"], {"custom": 6200, "elo": 6210})
        with patch.dict(os.environ, baseline):
            os.environ.pop("MATCH_CUSTOM_PORT")
            os.environ.pop("MATCH_ELO_PORT")
            os.environ["MATCH_PORT"] = "6300"
            self.assertEqual(engine_config()[0]["ports"], {"custom": 6300, "elo": 6310})

    def test_start_and_liveness_checks_do_not_duplicate_workers_or_recover_live_matches(self):
        with patch.object(app, "recover_running_matches") as recover, patch.object(app.threading, "Thread") as factory:
            factory.side_effect = lambda **kwargs: Mock(is_alive=Mock(return_value=True))
            start_match_worker()
            start_match_worker()
            self.assertEqual(factory.call_count, 2)
            self.assertEqual([call.kwargs["args"] for call in factory.call_args_list], [("custom",), ("elo",)])
            recover.assert_called_once()
            app.match_workers["custom"].is_alive.return_value = False
            start_match_worker()
            self.assertEqual(factory.call_count, 3)
            recover.assert_called_once()
            self.assertEqual(factory.call_args.kwargs["args"], ("custom",))


if __name__ == "__main__":
    unittest.main()
