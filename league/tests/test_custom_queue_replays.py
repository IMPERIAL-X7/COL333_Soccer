from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from test_concurrent_tracks import MatchTestCase, app


class CustomQueueTests(MatchTestCase):
    def test_accepts_multiple_matches_with_queue_positions(self):
        responses = [self.custom(), self.custom("c", "d"), self.custom()]
        self.assertEqual([response.status_code for response in responses], [202, 202, 202])
        self.assertEqual([response.json["queue_position"] for response in responses], [1, 2, 3])
        state = app.public_state()
        queued = [match for match in state["queue"] if match["mode"] == "custom"]
        self.assertEqual([match["id"] for match in queued], [response.json["match_id"] for response in responses])
        self.assertEqual([match["queue_position"] for match in queued], [1, 2, 3])

    def test_running_custom_keeps_its_slot_when_more_matches_arrive(self):
        first_id = self.custom().json["match_id"]
        first = app.claim_next_match("custom")
        second_id = self.custom("c", "d").json["match_id"]
        self.assertEqual(app.public_state()["slots"]["custom"]["match"]["id"], first_id)
        self.assertIsNone(app.claim_next_match("custom"))
        app.complete_match(first, {"score_team1": 0, "score_team2": 0}, "replay.rcg", "log")
        self.assertEqual(app.public_state()["slots"]["custom"]["match"]["id"], second_id)
        self.assertEqual(app.claim_next_match("custom")["id"], second_id)

    def test_fifo_does_not_skip_a_head_blocked_by_elo(self):
        self.queue("ranked", "elo", status="running")
        first_id = self.custom("a", "c").json["match_id"]
        second_id = self.custom("c", "d").json["match_id"]
        self.assertIsNone(app.claim_next_match("custom"))
        with app.database() as db:
            ranked = dict(db.execute("SELECT * FROM matches WHERE id='ranked'").fetchone())
        app.fail_match(ranked, "failed", "test cleanup")
        first = app.claim_next_match("custom")
        self.assertEqual(first["id"], first_id)
        app.fail_match(first, "timed_out", "test cleanup")
        self.assertEqual(app.claim_next_match("custom")["id"], second_id)

    def test_elo_skips_bots_in_later_custom_queue_entries(self):
        self.custom()
        self.custom("c", "d")
        self.assertIsNone(app.pair_next_elo_match())

    def test_queue_limit_is_atomic_and_leaves_existing_matches_untouched(self):
        with patch.object(app, "CUSTOM_QUEUE_LIMIT", 2):
            self.assertEqual(self.custom().status_code, 202)
            with ThreadPoolExecutor(max_workers=2) as pool:
                responses = list(pool.map(lambda _: self.custom("c", "d"), range(2)))
        self.assertEqual(sorted(response.status_code for response in responses), [202, 409])
        self.assertEqual(len(self.active()), 2)
        self.assertIn("full", next(response for response in responses if response.status_code == 409).json["error"])

    def test_requester_is_recorded_from_session_not_request_body(self):
        with app.app.test_client() as client:
            with client.session_transaction() as session:
                session["username"] = "One_Two"
            response = client.post("/api/matches", json={"mode": "custom", "team1": "a", "team2": "b", "requester": "Other_Pair"})
        self.assertEqual(response.status_code, 202)
        with app.database() as db:
            requester = db.execute("SELECT bot_id FROM match_requesters WHERE match_id = ?", (response.json["match_id"],)).fetchone()[0]
        self.assertEqual(requester, "team:one_two")

    def test_pending_matches_survive_running_match_recovery(self):
        self.custom()
        running = app.claim_next_match("custom")
        queued_id = self.custom("c", "d").json["match_id"]
        app.recover_running_matches()
        self.assertEqual(app.claim_next_match("custom")["id"], queued_id)
        with app.database() as db:
            self.assertEqual(db.execute("SELECT status FROM matches WHERE id=?", (running["id"],)).fetchone()[0], "interrupted")

    def test_failed_pre_start_check_advances_to_next_custom_match(self):
        failed_id = self.custom().json["match_id"]
        next_id = self.custom("c", "d").json["match_id"]

        class EndLoop(BaseException):
            pass

        def check(bot):
            if bot["id"] == "a":
                return "a", {"status": "incompatible", "checked_at": "now"}, False, "token_rejected"
            return self.healthy(bot)

        self.check.side_effect = check
        with patch.object(app, "launch_engine_match", return_value=({"score_team1": 0, "score_team2": 0}, "test.rcg", "test.log")) as engine, patch.object(app.time, "sleep", side_effect=EndLoop):
            with self.assertRaises(EndLoop):
                app.match_worker_loop("custom")
        engine.assert_called_once()
        self.assertEqual(engine.call_args.args[0]["id"], next_id)
        with app.database() as db:
            row = db.execute("SELECT status, error FROM matches WHERE id=?", (failed_id,)).fetchone()
            self.assertEqual(row["status"], "failed")
            self.assertIn("token", row["error"])
            self.assertEqual(db.execute("SELECT status FROM matches WHERE id=?", (next_id,)).fetchone()[0], "completed")


class ReplayHistoryTests(MatchTestCase):
    def client(self, username="One_Two"):
        client = app.app.test_client()
        with client.session_transaction() as session:
            session["username"] = username
        return client

    def archive(self, match_id, first="a", second="b", requester=None, status="completed", path=None):
        app.REPLAY_DIR.mkdir(exist_ok=True)
        replay = app.REPLAY_DIR / f"{match_id}.rcg"
        replay.write_bytes(b"test replay bytes\n")
        self.queue(match_id, "custom", first, second, status=status)
        with app.database() as db:
            db.execute("UPDATE matches SET replay_path=?, score1=1, score2=0 WHERE id=?", (str(path or replay), match_id))
            if requester:
                db.execute("INSERT INTO match_requesters VALUES (?, ?)", (match_id, requester))
        return replay

    def test_history_and_download_require_login(self):
        self.archive("completed")
        with app.app.test_client() as client:
            self.assertEqual(client.get("/api/replays").status_code, 401)
            self.assertEqual(client.get("/replays/completed").status_code, 401)

    def test_mine_includes_either_team_and_requested_fixtures(self):
        self.archive("left", first="team:one_two")
        self.archive("right", second="team:one_two")
        self.archive("requested", requester="team:one_two")
        self.archive("unrelated")
        with self.client("Two_One") as client:
            response = client.get("/api/replays")
        self.assertEqual(response.status_code, 200)
        self.assertEqual({match["id"] for match in response.json["matches"]}, {"left", "right", "requested"})
        self.assertEqual(response.json["scope"], "mine")
        for match in response.json["matches"]:
            self.assertEqual(match["replay_url"], f'/replays/{match["id"]}')
            self.assertNotIn("replay_path", match)
            self.assertNotIn("token", match)
            self.assertNotIn("endpoint", match)

    def test_all_scope_preserves_the_shared_replay_archive(self):
        self.archive("unrelated")
        with self.client() as client:
            self.assertEqual(client.get("/api/replays").json["matches"], [])
            response = client.get("/api/replays?scope=all")
            self.assertEqual([match["id"] for match in response.json["matches"]], ["unrelated"])
            download = client.get("/replays/unrelated")
            self.assertEqual(download.status_code, 200)
            download.close()

    def test_pagination_finds_own_replays_older_than_recent_match_feed(self):
        for index in range(25):
            self.archive(f"replay-{index:02}", requester="team:one_two")
        with self.client() as client:
            first = client.get("/api/replays?page=1").json
            second = client.get("/api/replays?page=2").json
        self.assertEqual(len(first["matches"]), 20)
        self.assertTrue(first["has_more"])
        self.assertEqual(len(second["matches"]), 5)
        self.assertFalse(second["has_more"])
        self.assertEqual(second["matches"][-1]["id"], "replay-00")
        self.assertNotIn("replay-00", {match["id"] for match in app.public_state()["matches"]})
        self.assertFalse({match["id"] for match in first["matches"]} & {match["id"] for match in second["matches"]})

    def test_download_streams_rcg_as_an_attachment(self):
        self.archive("download", requester="team:one_two")
        with self.client() as client:
            response = client.get("/replays/download")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, b"test replay bytes\n")
            self.assertIn("attachment", response.headers["Content-Disposition"])
            self.assertIn("download.rcg", response.headers["Content-Disposition"])
            self.assertEqual(response.mimetype, "application/octet-stream")
            response.close()

    def test_incomplete_matches_do_not_expose_downloads(self):
        for status in ("queued", "running", "failed", "timed_out", "interrupted"):
            self.archive(status, requester="team:one_two", status=status)
        with self.client() as client:
            self.assertEqual(client.get("/api/replays").json["matches"], [])
            for status in ("queued", "running", "failed", "timed_out", "interrupted"):
                self.assertEqual(client.get(f"/replays/{status}").status_code, 404)

    def test_missing_files_and_external_paths_never_get_download_links(self):
        missing = self.archive("missing", requester="team:one_two")
        missing.unlink()
        outside = self.root / "outside.rcg"
        outside.write_text("not a managed replay")
        self.archive("outside", requester="team:one_two", path=outside)
        linked = self.archive("symlink", requester="team:one_two")
        linked.unlink()
        linked.symlink_to(outside)
        with self.client() as client:
            matches = client.get("/api/replays").json["matches"]
            self.assertEqual(len(matches), 3)
            self.assertTrue(all(match["replay_url"] is None for match in matches))
            for match in matches:
                self.assertEqual(client.get(f'/replays/{match["id"]}').status_code, 404)
            self.assertEqual(client.get("/replays/unknown").status_code, 404)

    def test_bad_scope_or_pagination_is_rejected(self):
        with self.client() as client:
            for query in ("page=0", "page=-1", "page=1.5", "page=no", "page=1000001", "scope=private"):
                with self.subTest(query=query):
                    self.assertEqual(client.get("/api/replays?" + query).status_code, 400)
