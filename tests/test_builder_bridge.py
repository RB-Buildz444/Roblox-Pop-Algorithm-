import json
import tempfile
import unittest
from pathlib import Path

import builder_bridge


class BuilderBridgeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.ideas = self.root / "game-ideas.json"
        self.ideas.write_text(json.dumps({
            "schema_version": 4,
            "genres": {"Simulation": [{
                "id": "collecting", "title": "Pocket Weather",
                "player_action": "Bottle weather puffs.",
                "design_focus": "Show the bottle filling.",
                "source_universe_ids": [1, 2],
                "buildability": "game_builder",
                "design": {"locations": ["dock"], "playtest_checks": ["Bottle a puff."]},
            }]},
            "reserves": {},
        }), encoding="utf-8")
        self.research = self.root / "builder-research.json"
        self.research.write_text(json.dumps({
            "status": "growth_found", "games_evaluated": 4,
            "genres": {"Simulation": [{
                "universe_id": 1, "name": "Weather Tycoon", "subgenre": "Tycoon",
                "recent_counts": [], "listing_evidence": {"earn": "Sell puffs for coins."},
                "derived_rates": {"like_ratio": 0.9},
                "trend": {"change_7d_pct": 25.0},
            }]},
        }), encoding="utf-8")
        self.state = self.root / "learning-state.json"
        self.state.write_text(json.dumps({
            "day": "2026-12-07", "pending": {
                "1": {"name": "Rising", "genre": "Simulation", "streak": 3,
                      "delta": 50, "start": 100, "count": 150},
                "2": {"name": "Flat", "genre": "Simulation", "streak": 0,
                      "delta": 0, "start": 10, "count": 10},
            },
        }), encoding="utf-8")

    def test_pick_brief_ok_missing_and_case_insensitive(self):
        brief, status = builder_bridge.pick_brief_by_genre(self.ideas, "simulation")
        self.assertEqual(status, "ok")
        self.assertEqual(brief["title"], "Pocket Weather")
        brief, status = builder_bridge.pick_brief_by_genre(self.ideas, "FPS")
        self.assertEqual(status, "fallback-missing")
        self.assertTrue(brief["fallback"])
        brief, status = builder_bridge.pick_brief_by_genre(self.root / "nope.json", "Simulation")
        self.assertEqual(status, "fallback-missing")

    def test_pick_brief_stale_file_is_flagged(self):
        import os
        import time
        old = time.time() - 20 * 86400
        os.utime(self.ideas, (old, old))
        brief, status = builder_bridge.pick_brief_by_genre(self.ideas, "Simulation", stale_days=14)
        self.assertEqual(status, "fallback-stale")
        self.assertTrue(brief["stale"])

    def test_pick_brief_uses_generated_at_utc_over_mtime(self):
        payload = json.loads(self.ideas.read_text(encoding="utf-8"))
        payload["genres"]["Simulation"][0]["generated_at_utc"] = "2020-01-01T00:00:00+00:00"
        self.ideas.write_text(json.dumps(payload), encoding="utf-8")
        brief, status = builder_bridge.pick_brief_by_genre(self.ideas, "Simulation", stale_days=14)
        self.assertEqual(status, "fallback-stale")
        self.assertTrue(brief["stale"])

    def test_split_brief_hands_each_builder_its_half(self):
        brief, _ = builder_bridge.pick_brief_by_genre(self.ideas, "Simulation")
        mechanics, terrain = builder_bridge.split_brief(brief)
        # The fixture brief predates the split, so the halves are rebuilt
        # from its flat design fields.
        self.assertEqual(terrain["locations"], ["dock"])
        self.assertIn("world_shape", terrain)
        self.assertEqual(mechanics["playtest_checks"], ["Bottle a puff."])
        self.assertEqual(terrain["playtest_checks"], [])
        split = {
            "design": {
                "kind": "rounds", "opening": "Practice once.", "systems": "Timing wins.",
                "return_hook": "Beat your best.",
                "locations": ["arena"],
                "playtest_checks": [{"id": "opening"}, {"id": "core-loop"}, {"id": "location-1"}],
                "world_shape": {"shape": "arena", "size_x": 128, "size_z": 128,
                                "max_height_studs": 16, "terrain": "Flat arena."},
                "mechanics": {"kind": "rounds", "playtest_checks": [{"id": "opening"}]},
                "terrain": {"world_shape": {"shape": "arena"}, "locations": ["arena"],
                            "playtest_checks": [{"id": "location-1"}]},
            }
        }
        mechanics, terrain = builder_bridge.split_brief(split)
        self.assertEqual(mechanics["playtest_checks"], [{"id": "opening"}])
        self.assertEqual(terrain["locations"], ["arena"])
        fallback, _ = builder_bridge.pick_brief_by_genre(self.root / "nope.json", "Simulation")
        mechanics, terrain = builder_bridge.split_brief(fallback)
        self.assertEqual(terrain["world_shape"]["shape"], "town")
        self.assertEqual(terrain["world_shape"]["size_x"], 640)

    def test_world_builder_hints_and_missing_file(self):
        result = builder_bridge.world_builder_hints(self.research)
        self.assertEqual(result["status"], "growth_found")
        [hint] = result["hints"]
        self.assertEqual(hint["theme"], "Tycoon")
        self.assertEqual(hint["trend"]["change_7d_pct"], 25.0)
        self.assertIn("Sell puffs for coins.", hint["districts"])
        self.assertEqual(builder_bridge.world_builder_hints(self.root / "nope.json"),
                         {"status": "missing", "hints": []})

    def test_rising_games_only_counts_streaks(self):
        rising = builder_bridge.rising_games(self.state)
        self.assertEqual([game["universe_id"] for game in rising], ["1"])
        self.assertEqual(builder_bridge.rising_games(self.root / "nope.json"), [])


if __name__ == "__main__":
    unittest.main()
