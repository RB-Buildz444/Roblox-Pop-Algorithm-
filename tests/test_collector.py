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


def core_calls(mock):
    """Calls to the two core endpoints only (EXPLORE + GAMES).

    The weekly sampled enrichment (badges, gamepasses, social/media,
    creator info) also uses get_json, so a raw call count would count
    those too. Core-call counts are the stable contract.
    """
    return sum(1 for call in mock.mock_calls
               if call.args and call.args[0] in (collector.EXPLORE, collector.GAMES))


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
        games_calls = []

        def get(url, **params):
            if url == collector.EXPLORE:
                return {"sorts": [chart(collector.TOP_CHART, 1),
                                  chart(collector.COMPARISON_CHART, 2, 3, 4, 5)]}
            if url == collector.GAMES:
                games_calls.append(params["universeIds"])
                if len(games_calls) == 1:
                    return {"data": [details(1, 100), details(2, 0), details(3, None),
                                     details(4, 20, "Sports"), details(5, 101)]}
                return {"data": [details(2, None)]}
            return {"data": []}

        get_json.side_effect = get
        collector.collect(self.output, "run-1")
        collector.collect(self.output, "run-2")
        path, = self.output.glob("*.csv")
        # Re-running under a different UTC date still finds the original run ID.
        with patch("collector.utc_now", return_value="2099-01-01T00:00:00Z"):
            self.assertEqual(collector.collect(self.output, "run-1"), [])
        self.assertEqual(core_calls(get_json), 3)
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
        games_calls = []

        def get(url, **params):
            if url == collector.EXPLORE:
                return payload
            if url == collector.GAMES:
                games_calls.append(1)
                if len(games_calls) == 1:
                    return {"data": [details(1, 100)]}
                return {"unexpected": []}
            return {"data": []}

        get_json.side_effect = get
        collector.collect(self.output, "run-1")
        path, = self.output.glob("*.csv")
        original = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "data"):
            collector.collect(self.output, "run-2")
        self.assertEqual(path.read_bytes(), original)

    def test_retention_chart_games_get_retention_group(self):
        tracked = {}
        details = {1: {"genre": "RPG", "player_count": 100, "observed_at_utc": "2026-12-06T00:00:00Z"},
                   2: {"genre": "RPG", "player_count": 50, "observed_at_utc": "2026-12-06T00:00:00Z"}}
        collector.select_games(tracked, {1: 1}, {}, details, retention={2: 3})
        self.assertEqual(tracked[2]["selection_group"], "retention")
        self.assertEqual(tracked[2]["selection_chart"], "top-revisited")

    def test_schema_version_column_and_legacy_header_still_read(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "2026-12-03.csv"
            with path.open("w", newline="") as file:
                writer = csv.DictWriter(file, collector.LEGACY_FIELDS)
                writer.writeheader()
                writer.writerow({"universe_id": "100", "name": "Old", "player_count": "0",
                                 "observed_at_utc": "2026-12-03T10:00:00Z"})
            row = next(collector.read_rows(path))
            self.assertEqual(row["schema_version"], "")
            self.assertEqual(row["root_place_id"], "")
            collector.write_rows(path, [{"universe_id": "100", "name": "Old", "player_count": "0",
                                        "observed_at_utc": "2026-12-03T10:00:00Z",
                                        "schema_version": "2"}])
            rows = list(collector.read_rows(path))
            self.assertIn("2", {row["schema_version"] for row in rows})

    def test_archive_old_files_moves_only_old_files(self):
        from datetime import date
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "2026-11-01.csv").write_text("old")
            (root / "2026-12-06.csv").write_text("new")
            moved = collector.archive_old_files(root, date(2026, 12, 6), keep_days=30)
            self.assertEqual([p.name for p in moved], ["2026-11-01.csv"])
            self.assertTrue((root / "archive" / "2026-11-01.csv").exists())
            self.assertTrue((root / "2026-12-06.csv").exists())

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
        games_calls = []

        def get(url, **params):
            if url == collector.EXPLORE:
                return {"sorts": [chart(collector.TOP_CHART, *range(1, 52))]}
            if url == collector.GAMES:
                games_calls.append(params["universeIds"])
                if len(games_calls) == 2:
                    raise collector.RateLimited(collector.GAMES, 60)
                ids = [int(value) for value in params["universeIds"].split(",")]
                return {"data": [details(uid, uid) for uid in ids]}
            return {"data": []}

        get_json.side_effect = get
        self.assertEqual(collector.collect(self.output, "first"), [])
        self.assertEqual(list(self.output.glob("*.csv")), [])
        state = json.loads((self.output / "collection-state.json").read_text())
        self.assertEqual(len(state["pending"]["fetched"]), 50)

        self.assertEqual(collector.collect(self.output, "still-limited"), [])
        self.assertEqual(core_calls(get_json), 3)

        clock.return_value = "2026-12-06T03:00:00Z"
        rows = collector.collect(self.output, "resume")
        self.assertEqual(core_calls(get_json), 4)
        self.assertIn(
            (collector.GAMES, "51"),
            [(call.args[0], call.kwargs.get("universeIds")) for call in get_json.mock_calls
             if call.args and call.args[0] == collector.GAMES])
        self.assertEqual({row["run_id"] for row in rows}, {"first"})
        row = next(row for row in rows if row["universe_id"] == 51)
        self.assertEqual(row["observed_at_utc"], "2026-12-06T03:00:00Z")
        self.assertEqual(row["player_count"], 51)
        state = json.loads((self.output / "collection-state.json").read_text())
        self.assertNotIn("pending", state)

    def enrichment_get(self, fail_sampled=False):
        """get_json fake for a one-game research-due run.

        Uses the real Roblox response shapes: game-passes come back as
        ``{"gamePasses": [...]}`` and media ``assetType`` is the string
        "Video"/"Image". With ``fail_sampled`` every sampled-enrichment
        endpoint raises, the way a 429 storm would surface.
        """
        def get(url, **params):
            if url == collector.EXPLORE:
                return {"sorts": [chart(collector.TOP_CHART, 1)]}
            if url == collector.GAMES:
                return {"data": [dict(details(1, 100),
                                     creator={"type": "Group", "id": 5})]}
            if fail_sampled and ("badges" in url or "game-passes" in url
                                 or "social-links" in url or url.endswith("/media")
                                 or url.startswith("https://groups.roblox.com")):
                raise RuntimeError("down")
            if "badges" in url:
                return {"data": [{"name": "Win", "awardedCount": 10}],
                        "nextPageCursor": ""}
            if "game-passes" in url:
                return {"gamePasses": [{"name": "VIP", "price": 99}],
                        "nextPageToken": ""}
            if "social-links" in url:
                return {"data": []}
            if url.endswith("/media"):
                return {"data": [{"assetType": "Video", "videoHash": "abc"}]}
            if url.startswith("https://groups.roblox.com"):
                return {"memberCount": 1234}
            if url.endswith("/gamesV2"):
                return {"data": []}
            if url.endswith("/votes"):
                return {"data": [{"id": 1, "upVotes": 5, "downVotes": 1}]}
            if url.endswith("/icons"):
                return {"data": [{"targetId": 1, "state": "Completed",
                                  "imageUrl": "icon-url"}]}
            return {"data": [{"universeId": 1, "thumbnails": []}]}
        return get

    def state(self):
        return json.loads((self.output / "collection-state.json").read_text())

    @patch("collector.get_json")
    @patch("collector.utc_now", return_value="2026-12-07T01:00:00Z")
    def test_research_due_run_writes_sampled_enrichment(self, clock, get_json):
        get_json.side_effect = self.enrichment_get()
        rows = collector.collect(self.output, "first")
        self.assertEqual(rows[0]["badge_count"], 1)
        self.assertIn("Win", rows[0]["top_badges"])
        self.assertEqual(rows[0]["gamepass_count"], 1)
        self.assertEqual(rows[0]["gamepass_min_price"], 99)
        self.assertEqual(rows[0]["gamepass_max_price"], 99)
        self.assertIs(rows[0]["has_video"], True)
        self.assertEqual(rows[0]["creator_member_count"], 1234)
        self.assertEqual(self.state()["last_research_week"], "2026-W50")

    @patch("collector.get_json")
    @patch("collector.utc_now", return_value="2026-12-07T01:00:00Z")
    def test_failed_weekly_enrichment_does_not_advance_the_week(self, clock, get_json):
        get_json.side_effect = self.enrichment_get(fail_sampled=True)
        rows = collector.collect(self.output, "first")
        self.assertEqual(len(rows), 1)
        self.assertNotIn("badge_count", rows[0])
        self.assertNotIn("gamepass_count", rows[0])
        self.assertNotIn("creator_member_count", rows[0])
        self.assertNotIn("has_video", rows[0])  # unavailable is not a confirmed absence
        self.assertNotIn("last_research_week", self.state())

    @patch("research.analyze_thumbnails")
    @patch("collector.get_json")
    def test_old_counts_do_not_mark_failed_refresh_complete(self, get_json, analyze):
        get_json.side_effect = self.enrichment_get()
        with patch("collector.utc_now", return_value="2026-12-07T01:00:00Z"):
            collector.collect(self.output, "first")
        get_json.side_effect = self.enrichment_get(fail_sampled=True)
        with patch("collector.utc_now", return_value="2026-12-14T01:00:00Z"):
            rows = collector.collect(self.output, "second")
        self.assertEqual(rows[0]["badge_count"], "1")
        self.assertEqual(rows[0]["has_video"], "True")
        self.assertEqual(self.state()["last_research_week"], "2026-W50")
        get_json.side_effect = self.enrichment_get()
        with patch("collector.utc_now", return_value="2026-12-14T04:00:00Z"):
            collector.collect(self.output, "third")
        self.assertEqual(self.state()["last_research_week"], "2026-W51")

    @patch("collector.get_json")
    def test_sampled_enrichment_survives_into_next_days_rows(self, get_json):
        get_json.side_effect = self.enrichment_get()
        with patch("collector.utc_now", return_value="2026-12-07T01:00:00Z"):
            rows = collector.collect(self.output, "first")
        self.assertEqual(rows[0]["badge_count"], 1)
        # Next day, same ISO week: no new weekly run, but the sampled
        # values are carried forward into the new rows.
        with patch("collector.utc_now", return_value="2026-12-08T01:00:00Z"):
            rows = collector.collect(self.output, "second")
        self.assertEqual(rows[0]["badge_count"], "1")
        self.assertEqual(rows[0]["gamepass_count"], "1")
        self.assertEqual(rows[0]["has_video"], "True")
        self.assertEqual(rows[0]["creator_member_count"], "1234")
        self.assertEqual(self.state()["last_research_week"], "2026-W50")

    @patch("collector.get_json")
    @patch("collector.utc_now", return_value="2026-12-06T01:00:00Z")
    def test_discovery_refreshes_daily_and_keeps_cached_enrichment(self, clock, get_json):
        with patch("research.enrich") as enrich:
            enrich.side_effect = lambda tracked, games, get: games[1].update(upvotes=300)
            games_calls = []

            def get(url, **params):
                if url == collector.EXPLORE:
                    return {"sorts": [chart(collector.TOP_CHART, 1)]}
                if url == collector.GAMES:
                    games_calls.append(1)
                    count = [20, 30, 40][len(games_calls) - 1]
                    return {"data": [details(1, count)]}
                return {"data": []}

            get_json.side_effect = get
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
