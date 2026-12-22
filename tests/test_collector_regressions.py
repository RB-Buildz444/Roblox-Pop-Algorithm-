"""Offline checks for persisted state, sampling and optional network failures."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import collector
import learning
import research
import video_learning as video
import vision


class CollectorRegressions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.reports = self.root / "reports"
        self.reports.mkdir()
        self.learning_path = self.reports / "learning-state.json"
        env = patch.dict("os.environ", {"COLLECTOR_VISION": "0",
                                      "COLLECTOR_KEYWORD_SEARCH": "0"})
        env.start()
        self.addCleanup(env.stop)

    def test_migration_and_partial_windows(self):
        for day in range(1, 9):
            date = f"2026-12-{day:02d}"
            collector.write_rows(self.root / f"{date}.csv", [
                {"universe_id": uid, "run_id": date, "name": f"Test {uid}",
                 "genre": "Social", "description": "", "observed_at_utc": date + "T18:20:00Z",
                 "player_count": 1000 if day == 3 and uid in (1, 2) else 500}
                for uid in (1, 2, 3, 4)
                if not (day == 8 and uid == 2 or day == 5 and uid == 3)])
        original = {"day": "2026-12-08", "pending": {}, "totals": {},
                    "scores": {"count": 128, "baseline": 2, "model": 1},
                    "breakout": {"scores": {"count": 1}}}
        self.learning_path.write_text(json.dumps(original))
        learning.refresh(self.root, collector.read_rows)
        state = json.loads(self.learning_path.read_text())
        self.assertEqual(state["scores"], original["scores"])
        result = state["breakout"]
        self.assertEqual((result["scores"]["count"], result["crossed"], result["incomplete"]),
                         (3, 2, 1))
        learning.refresh(self.root, lambda _: self.fail("unnecessary replay"))
        self.assertEqual(json.loads(self.learning_path.read_text()), state)

    def test_missing_day_cannot_extend_forecast(self):
        state = {}
        for day in [1, 2, 4, 5, 6, 7, 8, 9]:
            game = dict(count=1000 if day == 9 else 100, genre="RPG",
                        size=3, tags=[], cohort="new", name="G")
            learning.advance_breakout(state, f"2026-12-{day:02d}", {"1": game})
        self.assertEqual(state["breakout"]["incomplete"], 1)
        self.assertEqual(state["breakout"]["crossed"], 1)

    def test_optional_sources_stop_after_one_429(self):
        for func in [research.enrich_creators, research.enrich_badges, research.enrich_gamepasses,
                     research.enrich_media]:
            games = {i: {"creator_id": i, "creator_type": "Group"} for i in (1, 2)}
            get = Mock(side_effect=collector.RateLimited("limited", 60))
            with self.subTest(source=func.__name__), self.assertRaises(collector.RateLimited):
                func(games, get, [1, 2])
            self.assertEqual(get.call_count, 1)
        with patch("research._urlopen", side_effect=HTTPError(
                "url", 429, "limit", {"Retry-After": "180"}, None)) as post:
            with self.assertRaises(collector.RateLimited) as error:
                research.keyword_search(["first", "second"])
            self.assertEqual(error.exception.wait_seconds, 180)
            self.assertEqual(post.call_count, 1)

    @patch("collector.utc_now", return_value="2026-12-15T18:20:00Z")
    def test_optional_limit_preserves_core_and_pauses(self, clock):
        def get(url, **kwargs):
            if url == collector.EXPLORE:
                return {"sorts": [{"sortId": "top-playing-now", "games": [{"universeId": 1}]}]}
            if url == collector.GAMES:
                return {"data": [{"name": "G", "id": 1, "playing": 20, "genre": "RPG"}]}
            raise collector.RateLimited(url, 600)
        with patch("collector.get_json", side_effect=get) as fetch:
            rows = collector.collect(self.root, "limited")
            self.assertEqual(rows[0]["player_count"], 20)
            self.assertEqual(collector.collect(self.root, "retry"), [])
            self.assertEqual(fetch.call_count, 3)
            self.assertIn("resume_after", json.loads((self.root / "collection-state.json").read_text()))

    def test_watchlist_cache_and_partial_model_outage(self):
        self.learning_path.write_text(json.dumps({"breakout": {"watchlist": [{"uid": "99"}]}}))
        (self.root / "2026-12-15.csv").touch()
        rows = [{"universe_id": str(i), "observed_at_utc": "2026-12-15T18:20:00Z",
                 "name": str(i), "player_count": 100-i, "icon_url": str(i)}
                for i in [*range(30), 99]]
        download = Mock(side_effect=lambda url: url.encode())
        describe = Mock(side_effect=['{"setting":["lake"]}', OSError("offline")])
        n = vision.refresh(self.root, lambda _: rows, describe=describe, download=download)
        self.assertEqual(n, 1)
        cache = json.loads((self.reports / "thumbnail-vision.json").read_text())
        self.assertIn("99", cache["games"])
        download.reset_mock()
        describe = Mock(return_value='{"setting":["lake"]}')
        vision.refresh(self.root, lambda _: rows, describe=describe, download=download)
        self.assertNotIn("99", [c.args[0] for c in download.call_args_list])
        download.reset_mock()
        vision.refresh(self.root, lambda _: rows, describe=describe, download=download,
                       now="2026-12-16")
        self.assertTrue(download.called)

    def test_single_credit_per_video_snapshot(self):
        state = video.empty_state()
        pick = dict(uid="1", role="popular_benchmark", name="Demo", genre="Social",
                    stats={"count": 500})
        for _ in range(2):
            video.record_game(state, pick, {"hub": "square", "confidence": 1}, "2026-12-01")
        self.assertEqual(state["patterns"]["hub:square"]["score"], .25)
        pending = {"1": {"count": 600, "seen": "2026-12-08T18:00:00Z"}}
        self.assertEqual(video.update_scores_from_growth(state, pending, "2026-12-08"), 1)
        self.assertEqual(video.update_scores_from_growth(state, pending, "2026-12-09"), 0)
        self.assertEqual(video._age_days("3 weeks ago"), 21)

    def test_no_repeat_calculations_for_related_genres(self):
        day = "2026-12-15"
        (self.root / f"{day}.csv").touch()
        rows = [{"universe_id": str(i), "genre": genre, "player_count": "5",
                 "observed_at_utc": day + "T18:20:00Z"} for i, genre in enumerate(
                     ["Adventure", "RPG", "Fighting", "Action"])]
        with patch("research.category_idea", wraps=research.category_idea) as calculate:
            research.weekly_report(self.root, research.moment(day + "T18:21:00Z"), lambda _: rows)
            self.assertEqual(calculate.call_count, 2)

    @patch("collector.utc_now", return_value="2026-12-15T18:20:00Z")
    def test_omitted_games_retire_and_recent_runs_skip_old_csvs(self, clock):
        def get_initial(url, **kwargs):
            if url == collector.EXPLORE:
                return {"sorts": [{"sortId": "top-playing-now", "games": [{"universeId": 1}, {"universeId": 2}]}]}
            if url == collector.GAMES:
                return {"data": [
                    {"id": 0, "name": "Ghost"},
                    {"id": 1, "name": "Alive", "playing": 100, "genre": "RPG"},
                ]}
            return {"data": []}

        with patch("collector.get_json", side_effect=get_initial), self.assertLogs(level="WARNING") as logs:
            collector.collect(self.root, "run-1")
        skipped_warnings = [m for m in logs.output if "outside the requested batch" in m]
        self.assertEqual(len(skipped_warnings), 1)
        state = json.loads((self.root / "collection-state.json").read_text())
        self.assertEqual(state["omitted_counts"], {"2": 1})
        self.assertIn("run-1", state["recent_runs"])
        # Simulate reaching retirement threshold and adding an old CSV that must not be scanned.
        state["omitted_counts"]["2"] = collector.OMITTED_RETIRE_LIMIT
        state["last_discovery"] = "2026-12-15"
        (self.root / "collection-state.json").write_text(json.dumps(state))
        collector.write_rows(self.root / "2026-12-14.csv", [
            {"run_id": "prev", "universe_id": "1", "name": "Alive", "player_count": "95",
             "observed_at_utc": "2026-12-14T18:20:00Z"}
        ])
        collector.write_rows(self.root / "2026-11-01.csv", [
            {"run_id": "old", "universe_id": "99", "name": "Old", "player_count": "1",
             "observed_at_utc": "2026-11-01T10:00:00Z"}
        ])
        queried_ids = []

        def get_next(url, **kwargs):
            if url == collector.GAMES:
                queried_ids.append(kwargs["universeIds"])
                return {"data": [{"id": 1, "name": "Alive", "playing": 105, "genre": "RPG"}]}
            return {"data": []}

        real_read = collector.read_rows
        read_paths = []

        def tracking_read(path):
            read_paths.append(Path(path).name)
            return real_read(path)

        with patch("collector.get_json", side_effect=get_next), \
                patch("collector.read_rows", side_effect=tracking_read):
            collector.collect(self.root, "run-2")
        self.assertEqual(queried_ids, ["1"])
        # collect() reads today once, write_rows() once, cached update_reports() once.
        self.assertEqual(read_paths.count("2026-12-15.csv"), 3)
        # 2026-11-01.csv (beyond files[:2] and report cutoffs) is never scanned.
        self.assertEqual(read_paths.count("2026-11-01.csv"), 0)

    def test_update_reports_caches_csv_reads(self):
        day = "2026-12-15"
        collector.write_rows(self.root / f"{day}.csv", [
            {"run_id": "r1", "universe_id": "1", "name": "Game 1", "genre": "RPG",
             "description": "Trading", "player_count": "10", "observed_at_utc": f"{day}T18:20:00Z"}
        ])
        calls = []
        real_read = collector.read_rows

        def counting_read(path):
            calls.append(Path(path).name)
            return real_read(path)

        with patch("collector.read_rows", side_effect=counting_read):
            collector.update_reports(self.root, research.moment(f"{day}T18:21:00Z"))
        self.assertEqual(calls.count(f"{day}.csv"), 1)

    @patch("collector.utc_now", return_value="2026-12-15T18:20:00Z")
    def test_missing_details_do_not_leak_stale_player_count(self, clock):
        base = {
            "run_id": "prev", "genre": "RPG", "observed_at_utc": "2026-12-14T18:20:00Z",
            "selection_group": "popular", "selection_chart": "top-playing-now",
            "selected_at_utc": "2026-12-14T18:20:00Z", "selection_genre": "RPG",
        }
        collector.write_rows(self.root / "2026-12-14.csv", [
            {**base, "universe_id": "1", "name": "Old Game", "player_count": "0",
             "created_utc": "2020-01-01T00:00:00Z", "updated_utc": "2020-01-01T00:00:00Z",
             "selection_rank": "1", "selection_player_count": "0"},
            {**base, "universe_id": "2", "name": "Healthy", "player_count": "50",
             "selection_rank": "2", "selection_player_count": "50"},
        ])
        state = {"last_discovery": "2026-12-15", "recent_runs": ["prev"]}
        (self.root / "collection-state.json").write_text(json.dumps(state))
        with patch("collector.get_json", return_value={"data": [
            {"id": 2, "name": "Healthy", "playing": 55, "genre": "RPG"}
        ]}):
            rows = collector.collect(self.root, "omit-run")
        omitted = next(r for r in rows if r["universe_id"] == 1)
        self.assertNotIn("player_count", omitted)
        self.assertNotEqual(omitted["quality_cohort"], "abandoned")
