import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import world_research


class WorldResearchTests(unittest.TestCase):
    def test_distinct_game_counts_and_separate_cohorts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            folder = root / "reports"
            folder.mkdir()
            (root / "2026-12-17.csv").touch()
            now = datetime(2026, 12, 17, 10, tzinfo=timezone.utc)
            rows = [{"universe_id": str(uid), "name": f"Game {uid}", "genre": "Simulation",
                     "player_count": str(count), "observed_at_utc": now.isoformat()}
                    for uid, count in [(1, 500), (2, 40)]]
            (folder / "thumbnail-vision.json").write_text(json.dumps({"games": {
                "1": {"tags": {"setting": ["forest", "forest"], "terrain": ["hills"]}},
                "2": {"tags": {"setting": ["forest"]}}
            }}))
            (folder / "builder-research.json").write_text(json.dumps({
                "updated_at_utc": now.isoformat(),
                "genres": {"Simulation": [{"universe_id": 2}]}}))
            result = world_research.report(root, now, lambda _: rows)
            group = result["genres"]["Simulation"]
            self.assertEqual(group["popular"]["categories"]["setting"], [{"tag": "forest", "games": 2}])
            self.assertEqual(group["growing_or_watchlist"]["visual_source_universe_ids"], ["2"])
            self.assertEqual(group["design_brief"]["shared_visual_patterns"]["setting"],
                             [{"tag": "forest", "popular_games": 2, "growing_games": 1}])
            self.assertTrue((folder / "world-research.json").exists())

    def test_missing_visual_evidence_is_explicit(self):
        with tempfile.TemporaryDirectory() as temp:
            now = datetime(2026, 12, 17, tzinfo=timezone.utc)
            result = world_research.report(Path(temp), now, lambda _: [])
            self.assertEqual(result["status"], "insufficient_visual_evidence")
