import json
import unittest
from unittest.mock import patch

import requests

# Importing the service normally starts workers and recovers its live database.
with patch("threading.Thread.start"), patch("sqlite3.connect"):
    import app


def response(payload=None, status=200, raw=None):
    result = requests.Response()
    result.status_code = status
    result._content = raw if raw is not None else json.dumps(payload).encode()
    return result


def healthy():
    return response({"status": "ok", "protocol_version": 1})


class ReachabilityTests(unittest.TestCase):
    def setUp(self):
        self.bot = {
            "id": "team:one_two",
            "name": "One_Two",
            "endpoint": "https://bot.example",
            "token": "test-token",
        }
        self.get = self.enterContext(patch.object(app.requests, "get", return_value=healthy()))
        self.post = self.enterContext(patch.object(app.requests, "post", return_value=healthy()))

    def test_reachable_requires_both_authenticated_checks(self):
        bot_id, health = app.probe_health(self.bot)
        self.assertEqual(bot_id, self.bot["id"])
        self.assertEqual(health["status"], "reachable")
        self.assertTrue(health["checked_at"])
        self.get.assert_called_once_with(
            self.bot["endpoint"] + "/health",
            headers={"Authorization": "Bearer test-token"},
            timeout=app.HEALTH_TIMEOUT,
            allow_redirects=False,
        )
        self.post.assert_called_once_with(
            self.bot["endpoint"] + "/v1/check",
            headers={"Authorization": "Bearer test-token"},
            timeout=5,
            allow_redirects=False,
            json={"protocol_version": 1},
        )

    def test_missing_token_cannot_be_reachable(self):
        for token in (None, "", "   "):
            with self.subTest(token=token):
                _, health, ready, reason = app.check_bot_for_match({**self.bot, "token": token})
                self.assertEqual(health["status"], "incompatible")
                self.assertFalse(ready)
                self.assertEqual(reason, "token_missing")
        self.get.assert_not_called()
        self.post.assert_not_called()

    def test_rejected_token_on_either_endpoint_is_incompatible(self):
        for endpoint in (self.get, self.post):
            for status in (401, 403):
                with self.subTest(endpoint=endpoint, status=status):
                    self.get.return_value = healthy()
                    self.post.return_value = healthy()
                    endpoint.return_value = response({"error": "unauthorized"}, status)
                    _, health, ready, reason = app.check_bot_for_match(self.bot)
                    self.assertEqual(health["status"], "incompatible")
                    self.assertFalse(ready)
                    self.assertEqual(reason, "token_rejected")
                    message = app.match_check_error_message(self.bot["name"], health, reason)
                    self.assertIn("token", message)
                    self.assertNotIn(self.bot["token"], message)

    def test_bad_protocol_responses_are_not_reachable(self):
        invalid = [
            response({"status": "ok", "protocol_version": 2}),
            response({"status": "ok", "protocol_version": None}),
            response({"status": "error", "protocol_version": 1}),
            response({"status": "ok"}),
            response([]),
            response(None),
            response(raw=b"<html>Sign in</html>"),
            response({"status": "ok", "protocol_version": 1}, status=302),
        ]
        for endpoint in (self.get, self.post):
            for invalid_response in invalid:
                with self.subTest(endpoint=endpoint, response=invalid_response.content):
                    self.get.return_value = healthy()
                    self.post.return_value = healthy()
                    endpoint.return_value = invalid_response
                    _, health, ready, reason = app.check_bot_for_match(self.bot)
                    self.assertEqual(health["status"], "incompatible")
                    self.assertFalse(ready)
                    self.assertEqual(reason, "protocol_check_failed")

    def test_network_failures_are_unreachable(self):
        for endpoint in (self.get, self.post):
            with self.subTest(endpoint=endpoint):
                self.get.side_effect = None
                self.post.side_effect = None
                endpoint.side_effect = requests.Timeout("test timeout")
                _, health, ready, _ = app.check_bot_for_match(self.bot)
                self.assertEqual(health["status"], "unreachable")
                self.assertFalse(ready)

    def test_background_refresh_uses_the_token_check(self):
        self.post.return_value = response({"error": "unauthorized"}, 401)
        with patch.object(app, "catalog", [self.bot]), patch.object(app, "bot_statuses", {}), patch.object(app, "last_status_refresh", 0):
            app.refresh_statuses()
            self.assertEqual(app.bot_statuses[self.bot["id"]]["status"], "incompatible")
            self.post.assert_called_once()

    def test_catalog_invalidates_status_when_credentials_change(self):
        old_status = {"status": "reachable", "checked_at": "earlier"}
        replacements = [
            self.bot,
            {**self.bot, "token": "replacement-token"},
            {**self.bot, "endpoint": "https://replacement.example"},
        ]
        for replacement in replacements:
            with self.subTest(replacement=replacement), patch.object(app, "catalog", [self.bot]), patch.object(app, "bot_statuses", {self.bot["id"]: old_status}), patch.object(app, "catalog_state", "ready"), patch.object(app, "catalog_message", ""), patch.object(app, "catalog_checked_at", None), patch.object(app, "read_sheet_catalog", return_value=[replacement]), patch.object(app, "ensure_rating_rows"):
                app.refresh_catalog()
                expected = "reachable" if replacement == self.bot else "checking"
                self.assertEqual(app.bot_statuses[self.bot["id"]]["status"], expected)

    def test_inflight_old_credentials_cannot_overwrite_new_status(self):
        def change_token(bot):
            with app.state_lock:
                app.catalog = [{**bot, "token": "replacement-token"}]
            return bot["id"], {"status": "reachable", "checked_at": "earlier"}

        with patch.object(app, "catalog", [self.bot]), patch.object(app, "bot_statuses", {self.bot["id"]: {"status": "checking", "checked_at": None}}), patch.object(app, "last_status_refresh", 0), patch.object(app, "probe_health", side_effect=change_token):
            app.refresh_statuses()
            self.assertEqual(app.bot_statuses[self.bot["id"]]["status"], "checking")


class CatalogRefreshTests(unittest.TestCase):
    def setUp(self):
        self.bot = {"id": "one", "name": "One", "endpoint": "https://one.example", "token": "one-token"}
        self.new_bot = {**self.bot, "id": "two", "name": "Two"}
        for name, value in (
            ("catalog", []), ("bot_statuses", {}), ("catalog_state", "loading"),
            ("catalog_message", ""), ("catalog_checked_at", None),
            ("last_status_refresh", 0), ("background_threads", {}),
        ):
            self.enterContext(patch.object(app, name, value))
        self.enterContext(patch.object(app, "ensure_rating_rows"))

    def test_sheet_accepts_mixed_form_and_site_timestamps(self):
        headers = ["Timestamp", "NAME1_NAME2", "Public endpoint", "Health status", "Consent", "API token"]
        rows = [
            dict(zip(headers, ["10/26/2026 00:00:00", "One_Two", "https://old.example", "yes", "yes", "old-token"])),
            dict(zip(headers, ["2027-01-01T00:00:00+05:30", "Two_One", "https://new.example", "yes", "yes", "new-token"])),
        ]
        with patch.object(app, "read_sheet_rows", return_value=(headers, rows)):
            bots = app.read_sheet_catalog()
        self.assertEqual(len(bots), 1)
        self.assertEqual(bots[0]["id"], "team:one_two")
        self.assertEqual(bots[0]["endpoint"], "https://new.example")

    def test_timestamps_use_consistent_timezone_aware_comparisons(self):
        for timestamp in ("10/26/2026 00:00:00", "2026-10-26T00:00:00", "2026-10-26T00:00:00+05:30"):
            self.assertIsNotNone(app.parse_timestamp(timestamp).tzinfo)
        self.assertEqual(
            app.parse_timestamp("2026-10-26T00:00:00+05:30"),
            app.parse_timestamp("2026-10-25T18:30:00Z"),
        )

    def test_poll_loads_later_registrations_without_restart(self):
        snapshots = []

        def sleep(interval):
            self.assertLessEqual(interval, 60)
            snapshots.append(list(app.catalog))
            if len(snapshots) == 2:
                raise InterruptedError("end test loop")

        with patch.object(app, "read_sheet_catalog", side_effect=[[self.bot], [self.bot, self.new_bot]]), patch.object(app.time, "sleep", side_effect=sleep):
            with self.assertRaises(InterruptedError):
                app.background_worker(app.refresh_catalog, app.CATALOG_REFRESH_SECONDS)
        self.assertEqual(snapshots, [[self.bot], [self.bot, self.new_bot]])
        self.assertEqual(app.bot_statuses["two"]["status"], "checking")

    def test_sheet_permission_failure_preserves_roster_and_recovers(self):
        with patch.object(app, "read_sheet_catalog", side_effect=[
            [self.bot], ValueError("Google Sheets access denied"), [self.bot, self.new_bot],
        ]):
            app.refresh_catalog()
            app.refresh_catalog()
            self.assertEqual(app.catalog_state, "stale")
            self.assertEqual(app.catalog, [self.bot])
            self.assertIn("access denied", app.catalog_message)
            app.refresh_catalog()
        self.assertEqual(app.catalog_state, "ready")
        self.assertEqual(app.catalog, [self.bot, self.new_bot])

    def test_background_exception_does_not_stop_future_refreshes(self):
        with patch.object(app, "refresh_catalog", side_effect=[RuntimeError("private details"), None]) as refresh, patch.object(app.time, "sleep", side_effect=[None, InterruptedError("end test loop")]), patch.object(app.app.logger, "warning") as warning:
            with self.assertRaises(InterruptedError):
                app.background_worker(refresh, 60)
        self.assertEqual(refresh.call_count, 2)
        self.assertNotIn("private details", str(warning.call_args))

    def test_separate_refresh_threads_restart_only_when_dead(self):
        with patch.object(app.threading, "Thread") as factory:
            factory.return_value.is_alive.return_value = True
            app.start_background_worker()
            self.assertEqual(factory.call_count, 2)
            calls = factory.call_args_list
            self.assertEqual(calls[0].kwargs["args"], (app.refresh_catalog, 60))
            self.assertEqual(calls[1].kwargs["args"], (app.refresh_statuses, 60))
            app.start_background_worker()
            self.assertEqual(factory.call_count, 2)
            app.background_threads.pop("sheet-catalog")
            app.start_background_worker()
            self.assertEqual(factory.call_count, 3)
            self.assertEqual(factory.call_args.kwargs["name"], "sheet-catalog")

    def test_dead_thread_is_replaced_without_duplicating_live_thread(self):
        with patch.object(app.threading, "Thread") as factory:
            dead = factory.return_value
            dead.is_alive.return_value = False
            app.background_threads["sheet-catalog"] = dead
            live = unittest.mock.Mock()
            live.is_alive.return_value = True
            app.background_threads["bot-status"] = live
            app.start_background_worker()
            factory.assert_called_once()
            self.assertEqual(factory.call_args.kwargs["name"], "sheet-catalog")

    def test_bad_bot_cannot_prevent_other_status_updates(self):
        app.catalog = [self.bot, self.new_bot]

        def probe(bot):
            if bot["id"] == "one":
                raise RuntimeError("private endpoint response")
            return bot["id"], {"status": "reachable", "checked_at": "now"}

        with patch.object(app, "probe_health", side_effect=probe), patch.object(app.app.logger, "warning") as warning:
            app.refresh_statuses()
        self.assertEqual(app.bot_statuses["one"]["status"], "incompatible")
        self.assertEqual(app.bot_statuses["two"]["status"], "reachable")
        self.assertNotIn("private endpoint response", str(warning.call_args))


if __name__ == "__main__":
    unittest.main()
