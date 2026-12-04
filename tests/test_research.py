import csv
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import collector
import research


class ResearchTests(unittest.TestCase):
    def test_new_zero_player_creator_game_and_enrichment(self):
        calls = []

        def get(url, **params):
            calls.append(url)
            if url == collector.EXPLORE:
                return {"sorts": [{"sortId": collector.TOP_CHART, "games": [{"universeId": 1}]}]}
            if url == collector.GAMES:
                uid = int(params["universeIds"])
                return {"data": [{"id": uid, "name": "Game", "genre_l1": "RPG",
                                  "playing": 400 if uid == 1 else 0, "description": "Trade gems",
                                  "created": collector.utc_now(), "creator": {"type": "Group", "id": 12}}]}
            if url.endswith("/gamesV2"):
                return {"data": [{"id": 2}]}
            if url.endswith("/votes"):
                return {"data": [{"id": 2, "upVotes": 0, "downVotes": 0}]}
            if url.endswith("/icons"):
                return {"data": [{"targetId": 2, "state": "Completed", "imageUrl": "icon-url"}]}
            return {"data": [{"universeId": 2, "thumbnails": []}]}

        with tempfile.TemporaryDirectory() as temp, patch("collector.get_json", side_effect=get):
            result = collector.collect(Path(temp), "abc")
            new = next(row for row in result if row["universe_id"] == 2)
            self.assertEqual(new["selection_group"], "recently-created")
            self.assertEqual(new["selection_player_count"], 0)
            self.assertEqual(new["upvotes"], 0)
            self.assertEqual(new["icon_url"], "icon-url")
            self.assertEqual(new["advertised_features"], "trading")
            self.assertEqual(new["selection_chart"], "group-catalog/12")

    def test_legacy_csv_upgrade_and_weekly_evidence(self):
        before = research.moment("2026-12-04T10:00:00Z")
        after = before + timedelta(days=7)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            old = path / "2026-12-03.csv"
            with old.open("w", newline="") as file:
                writer = csv.DictWriter(file, collector.LEGACY_FIELDS)
                writer.writeheader()
                writer.writerow({"universe_id": "100", "name": "Old", "player_count": 0,
                                 "observed_at_utc": "2026-12-03T10:00:00Z"})
            collector.write_rows(old, [])
            self.assertEqual(next(collector.read_rows(old))["player_count"], "0")
            for time in (before, after):
                rows = []
                for uid, count in enumerate([10, 22, 35, 12, 30], 1):
                    row = {"universe_id": uid, "name": f"Game {uid}", "genre": "RPG",
                           "description": "Trading" if uid <= 3 else "Win prizes",
                           "observed_at_utc": time.isoformat(), "created_utc": "2026-03-01T00:00:00Z",
                           "player_count": count * (2 if time == after and uid <= 3 else 1),
                           "changes_observed": "advertised +trading" if time == before and uid == 1 else ""}
                    rows.append(row)
                collector.write_rows(path / f"{time.date()}.csv", rows)
            research.weekly_report(path, after, collector.read_rows)
            report = next((path / "reports").glob("*.md")).read_text()
            self.assertIn("Prototype to test: trading", report)
            self.assertIn("10 → 20 concurrent players", report)
            self.assertIn("matched peers:", report)

    def test_advertised_change_from_older_schema(self):
        old = {"name": "Hello", "description": "Build a home"}
        game = {"name": "Hello", "description": "Build a home and trade", "advertised_features": "trading|building"}
        self.assertEqual(research.observed_changes(old, game), "description|advertised +trading")
