import csv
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
            {"sorts": [chart(collector.TOP_CHART, 6)]},
            {"data": [details(2, None), details(6, 200)]},
        ]
        collector.collect(self.output, "run-1")
        collector.collect(self.output, "run-2")
        path, = self.output.glob("*.csv")
        # Re-running under a different UTC date still finds the original run ID.
        with patch("collector.utc_now", return_value="2099-01-01T00:00:00Z"):
            self.assertEqual(collector.collect(self.output, "run-1"), [])
        self.assertEqual(get_json.call_count, 4)
        with path.open(newline="", encoding="utf-8") as handle:
            rows = {(row["run_id"], row["universe_id"]): row for row in csv.DictReader(handle)}
        self.assertEqual({uid for run, uid in rows if run == "run-1"}, {"1", "2", "4", "5"})
        self.assertEqual({uid for run, uid in rows if run == "run-2"}, {"1", "2", "4", "5", "6"})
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
        get_json.side_effect = [payload, {"data": [details(1, 100)]}, payload, {"unexpected": []}]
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
        response = urlopen.return_value.__enter__.return_value
        response.read.return_value = b'{"data": []}'
        urlopen.side_effect = [error, urlopen.return_value]
        self.assertEqual(collector.get_json(collector.GAMES, universeIds="1"), {"data": []})
        sleep.assert_any_call(12)
        self.assertEqual(urlopen.call_count, 2)


if __name__ == "__main__":
    unittest.main()
