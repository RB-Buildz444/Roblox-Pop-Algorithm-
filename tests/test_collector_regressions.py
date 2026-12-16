"""Offline checks for persisted state, sampling and optional network failures."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import collector
import learning
import reddit_reviews as reviews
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
        env = patch.dict("os.environ", {"COLLECTOR_REDDIT_REVIEWS": "0",
                                      "COLLECTOR_VISION": "0",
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

    def test_reddit_rotation_full_watchlist(self):
        sample = {"pending": {str(i): {"count": 2000 if i >= 20 else 100, "name": f"Game {i}"}
                              for i in range(30)},
                  "breakout": {"watchlist": [{"uid": str(i)} for i in range(10)]}}
        batch = reviews.select_batch(sample, {})
        self.assertEqual(len(batch), 10)
        self.assertEqual({x["role"] for x in batch}, {"breakout", "popular", "tracked"})
        checked = {g["uid"]: {"checked_at_utc": "2026-12-15T12:00:00Z"} for g in batch}
        second = reviews.select_batch(sample, {"games": checked})
        self.assertFalse(set(checked).intersection(g["uid"] for g in second))

    def test_reddit_negation_and_word_boundaries(self):
        tags = reviews.analyse_text("I don't recommend this. Not fun. The flag isn't broken.")
        self.assertEqual(tags["praise"], [])
        self.assertEqual(tags["complaints"], ["not fun", "not recommend"])
        self.assertFalse(reviews._relevant("Larger games", "Game"))
        self.assertEqual(reviews.analyse_text("I recommend this!")["praise"], ["recommend"])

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
