import csv
import json
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import collector


def chart(sort_id, *ids):
    return {"sortId": sort_id, "games": [{"universeId": uid} for uid in ids]}


def details(uid, count, genre="RPG"):
    return {
        "id": uid, "name": f"Game {uid}", "description": "First line, with comma\nSecond line",
        "genre_l1": genre, "playing": count,
    }


class CollectorTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name)

    def enter_enrichment_patch(self):
        mocked = patch("research.enrich")
        mocked.start()
        self.addCleanup(mocked.stop)

    @patch("collector.get_json")
    def test_selection_tracking_and_retry(self, get_json):
        self.enter_enrichment_patch()
        get_json.side_effect = [
            {"sorts": [chart(collector.TOP_CHART, 1), chart(collector.COMPARISON_CHART, 2, 3, 4, 5)]},
            {"data": [details(1, 100), details(2, 0), details(3, None), details(4, 20, "Sports"), details(5, 101)]},
            {"data": [details(2, None)]},
        ]
        collector.collect(self.output, "run-1")
        collector.collect(self.output, "run-2")
        path, = self.output.glob("*.csv")
        # Re-running under a different UTC date still finds the original run ID.
        with patch("collector.utc_now", return_value="2099-01-01T00:00:00Z"):
            self.assertEqual(collector.collect(self.output, "run-1"), [])
        self.assertEqual(get_json.call_count, 3)
        with path.open(newline="", encoding="utf-8") as handle:
            rows = {(row["run_id"], row["universe_id"]): row for row in csv.DictReader(handle)}
        self.assertEqual({uid for run, uid in rows if run == "run-1"}, {"1", "2", "4", "5"})
        self.assertEqual({uid for run, uid in rows if run == "run-2"}, {"1", "2", "4", "5"})
        self.assertEqual(rows["run-1", "2"]["player_count"], "0")
        self.assertEqual(rows["run-2", "2"]["player_count"], "")
        self.assertEqual(rows["run-2", "2"]["selection_player_count"], "0")
        self.assertEqual(rows["run-2", "1"]["name"], "")
        self.assertEqual(rows["run-2", "1"]["selection_group"], "popular")
        self.assertEqual(rows["run-1", "1"]["description"], "First line, with comma\nSecond line")

    @patch("collector.get_json")
    def test_failed_collection_keeps_previous_csv(self, get_json):
        payload = {"sorts": [chart(collector.TOP_CHART, 1)]}
        self.enter_enrichment_patch()
        get_json.side_effect = [payload, {"data": [details(1, 100)]}, {"unexpected": []}]
        collector.collect(self.output, "run-1")
        path, = self.output.glob("*.csv")
        original = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "data"):
            collector.collect(self.output, "run-2")
        self.assertEqual(path.read_bytes(), original)

    @patch("collector.get_json")
    def test_game_details_keep_only_first_valid_record_per_requested_id(self, get_json):
        get_json.return_value = {"data": [
            details(99, 3), details("2", 0), details(2, 400), None, details(1, 16)
        ]}
        rows = collector.fetch_details({1, 2, 3})
        self.assertEqual({uid: row["player_count"] for uid, row in rows.items()}, {1: 16, 2: 0})

    @patch("collector.time.sleep")
    @patch("collector.urlopen")
    def test_rate_limit_honors_retry_after(self, urlopen, sleep):
        headers = Message()
        headers["Retry-After"] = "12"
        error = HTTPError(collector.GAMES, 429, "Too Many Requests", headers, None)
        urlopen.side_effect = error
        with self.assertRaises(collector.RateLimited) as raised:
            collector.get_json(collector.GAMES, universeIds="1")
        self.assertEqual(raised.exception.wait_seconds, 12)
        sleep.assert_called_once_with(3)
        self.assertEqual(urlopen.call_count, 1)

    @patch("collector.get_json")
    @patch("collector.utc_now", return_value="2026-12-06T00:00:00Z")
    def test_rate_limited_snapshot_resumes_without_repeating_finished_batches(self, clock, get_json):
        self.enter_enrichment_patch()
        get_json.side_effect = [
            {"sorts": [chart(collector.TOP_CHART, *range(1, 52))]},
            {"data": [details(uid, uid) for uid in range(1, 51)]},
            collector.RateLimited(collector.GAMES, 60),
            {"data": [details(51, 51)]},
        ]
        self.assertEqual(collector.collect(self.output, "first"), [])
        self.assertEqual(list(self.output.glob("*.csv")), [])
        state = json.loads((self.output / "collection-state.json").read_text())
        self.assertEqual(len(state["pending"]["fetched"]), 50)

        self.assertEqual(collector.collect(self.output, "still-limited"), [])
        self.assertEqual(get_json.call_count, 3)

        clock.return_value = "2026-12-06T03:00:00Z"
        rows = collector.collect(self.output, "resume")
        self.assertEqual(get_json.call_count, 4)
        get_json.assert_called_with(collector.GAMES, universeIds="51")
        self.assertEqual({row["run_id"] for row in rows}, {"first"})
        row = next(row for row in rows if row["universe_id"] == 51)
        self.assertEqual(row["observed_at_utc"], "2026-12-06T03:00:00Z")
        self.assertEqual(row["player_count"], 51)
        state = json.loads((self.output / "collection-state.json").read_text())
        self.assertNotIn("pending", state)

    @patch("collector.get_json")
    @patch("collector.utc_now", return_value="2026-12-06T01:00:00Z")
    def test_discovery_refreshes_daily_and_keeps_cached_enrichment(self, clock, get_json):
        with patch("research.enrich") as enrich:
            enrich.side_effect = lambda tracked, games, get: games[1].update(upvotes=300)
            get_json.side_effect = [
                {"sorts": [chart(collector.TOP_CHART, 1)]},
                {"data": [details(1, 20)]},
                {"data": [details(1, 30)]},
                {"sorts": [chart(collector.TOP_CHART, 1)]},
                {"data": [details(1, 40)]},
            ]
            collector.collect(self.output, "first")
            clock.return_value = "2026-12-06T04:00:00Z"
            rows = collector.collect(self.output, "counts")
            self.assertEqual(rows[0]["upvotes"], "300")
            self.assertEqual(rows[0]["player_count"], 30)
            self.assertEqual(json.loads(rows[0]["chart_positions"]), {collector.TOP_CHART: 1})

            clock.return_value = "2026-12-07T01:00:00Z"
            collector.collect(self.output, "discovery")
            self.assertEqual(sum(call.args[0] == collector.EXPLORE for call in get_json.mock_calls), 2)
            self.assertEqual(enrich.call_count, 2)  # Crossed the UTC ISO-week boundary.


if __name__ == "__main__":
    unittest.main()
