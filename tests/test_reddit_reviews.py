import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import reddit_reviews


def learning_state():
    return {
        "pending": {
            "1": {"name": "Steal An Egg", "genre": "Simulation", "count": 5000},
            "2": {"name": "[UPDATE] Anime Genesis", "genre": "Action", "count": 70},
            "3": {"name": "Big Town", "genre": "Simulation", "count": 9000},
        },
        "breakout": {"watchlist": [{"uid": "2"}]},
    }


def fake_fetch(kind, query, subreddit, size, after):
    if subreddit != "roblox":
        return []
    if kind == "submission":
        return [{
            "id": "p1", "title": f"{query} is amazing but grindy",
            "selftext": "Love the market and shop, everyone hangs out there. "
                        "Too spread out though, hard to find anything.",
            "score": 42, "subreddit": "roblox",
            "created_utc": 1765000000, "permalink": "/r/roblox/comments/p1/x/",
        }, {
            "id": "junk", "title": "Unrelated egg hunt guide",
            "selftext": "nothing about the game", "score": 9,
            "subreddit": "roblox", "created_utc": 1765000000,
            "permalink": "/r/roblox/comments/junk/x/",
        }]
    return [{
        "id": "c1", "body": f"{query} is fun, collect and upgrade all day, "
                            "but laggy and boring late game",
        "score": 7, "subreddit": "roblox", "created_utc": 1765001000,
        "permalink": "/r/roblox/comments/p1/x/c1/",
    }]


class RedditReviewsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.directory = Path(self.tmp.name)
        reports = self.directory / "reports"
        reports.mkdir()
        (reports / "learning-state.json").write_text(json.dumps(learning_state()))

    def tearDown(self):
        self.tmp.cleanup()

    def refresh(self, fetch=fake_fetch):
        return reddit_reviews.refresh(
            self.directory, fetch=fetch, pause=lambda s: None,
            now=datetime(2026, 12, 15, tzinfo=timezone.utc))

    def state(self):
        return json.loads(
            (self.directory / "reports" / "reddit-reviews.json").read_text())

    def test_batch_watchlist_first_then_popular(self):
        picks = reddit_reviews.select_batch(learning_state(), reddit_reviews.empty_state())
        self.assertEqual([p["uid"] for p in picks], ["2", "3", "1"])
        self.assertEqual(picks[0]["role"], "breakout")

    def test_refresh_extracts_praise_complaints_places(self):
        self.assertGreater(self.refresh(), 0)
        state = self.state()
        self.assertFalse(state["last_run"]["degraded"])
        self.assertEqual(state["last_run"]["games_checked"], 3)
        game = state["games"]["1"]
        self.assertIn("amazing", game["themes"]["praise"])
        self.assertIn("grindy", game["themes"]["complaints"])
        self.assertIn("market", game["themes"]["places"])
        self.assertIn("collect", game["themes"]["mechanics"])
        # Irrelevant post filtered out; source link kept, no full text.
        self.assertNotIn("junk", state["posts"])
        self.assertTrue(state["posts"]["p1"]["url"].startswith("https://www.reddit.com/"))
        report = (self.directory / "reports" / "reddit-reviews.md").read_text()
        self.assertIn("Steal An Egg", report)
        self.assertIn("Confirmed patterns", report)

    def test_second_run_reads_nothing_new(self):
        self.refresh()
        self.assertEqual(self.refresh(), 0)

    def test_blocked_source_degrades_fail_soft(self):
        def blocked(kind, query, subreddit, size, after):
            raise reddit_reviews.FetchBlocked("api.pullpush.io", "HTTP 403")
        self.assertEqual(self.refresh(fetch=blocked), 0)
        last = self.state()["last_run"]
        self.assertTrue(last["degraded"])
        self.assertIn("403", last["cause"])

    def test_disabled_without_github_or_env(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(reddit_reviews.refresh(self.directory), 0)
        with patch.dict(os.environ, {"COLLECTOR_REDDIT_REVIEWS": "0",
                                     "GITHUB_ACTIONS": "true"}, clear=True):
            self.assertEqual(reddit_reviews.refresh(self.directory), 0)


if __name__ == "__main__":
    unittest.main()
