import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from game_ideas import COMBINATIONS, PATTERNS, brief, publish
from game_designs import DESIGNS, RELEASE_LOCATIONS


class GameIdeaTests(unittest.TestCase):
    def test_every_idea_has_opening_core_and_launch_location_checks(self):
        for identity, locations in RELEASE_LOCATIONS.items():
            with self.subTest(idea=identity):
                design = brief(identity, ("Title", "Action", "Focus"), [])["design"]
                checks = design["playtest_checks"]
                self.assertEqual([check["id"] for check in checks[:2]], ["opening", "core-loop"])
                self.assertEqual([check["location"] for check in checks[2:]], list(locations))
                self.assertEqual(len({check["id"] for check in checks}), len(checks))
                for check in checks:
                    self.assertTrue(check["action"].strip())
                    self.assertTrue(check["expected"].strip())
        sports = brief("sports", ("Kiteball Court", "Action", "Focus"), [])["design"]
        self.assertIn("reset ball and scoreboard", sports["playtest_checks"][1]["expected"])

    def test_top_five_distinct_games_and_combines_observed_mechanics(self):
        now = datetime(2026, 12, 6, 16, tzinfo=timezone.utc)

        def row(uid, players, description, genre="Simulation"):
            return {"universe_id": str(uid), "player_count": str(players), "name": f"Game {uid}",
                    "genre": genre, "description": description, "observed_at_utc": now.isoformat()}

        rows = [
            row(11, 100, "Feed birds"), row(11, 105, "Feed birds"),
            row(22, 95, "Short rounds"), row(33, 90, ""), row(44, 85, ""),
            row(55, 80, ""), row(66, 75, "Tower defense"),
            row(77, 400, "Solve a puzzle", "Puzzle"),
            row(88, 400, "Aim at targets and collect rewards when you build up your level", "FPS"),
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "2026-12-06.csv").touch()
            publish(root, now, lambda _: iter(rows))
            pool = json.loads((root / "reports" / "game-ideas.json").read_text())["genres"]
        ideas = {idea["id"]: idea for idea in pool["Simulation"]}
        self.assertEqual(set(ideas), {"feeding", "feeding-rounds"})
        self.assertEqual(ideas["feeding-rounds"]["source_universe_ids"], [11, 22])
        self.assertEqual(pool["Puzzle"][0]["id"], "puzzles")
        self.assertEqual([idea["id"] for idea in pool["FPS"]], ["aiming"])
        self.assertNotIn("Game 11", json.dumps(pool))

    def test_release_designs_match_ideas_and_stay_within_genre_budget(self):
        now = datetime(2026, 12, 6, 16, tzinfo=timezone.utc)
        descriptions = {
            "Roleplay & Avatar Sim": "Roleplay and dress up in a shared team game. Feed birds and explore.",
            "Party & Casual": "Short memory rounds and mini-games.",
            "Mixed": "Feed birds, run rounds, collect, build, explore and solve puzzles.",
        }
        rows = [{"universe_id": str(index), "player_count": "10", "name": "Example",
                 "genre": genre, "description": description, "observed_at_utc": now.isoformat()}
                for index, (genre, description) in enumerate(descriptions.items(), start=1)]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "2026-12-06.csv").touch()
            publish(root, now, lambda _: iter(rows))
            payload = json.loads((root / "reports" / "game-ideas.json").read_text())
        self.assertEqual(payload["schema_version"], 3)
        self.assertEqual(set(DESIGNS), set(RELEASE_LOCATIONS))
        self.assertEqual(set(DESIGNS), set(PATTERNS) | {"-".join(pair) for pair in COMBINATIONS})
        self.assertEqual(len(payload["genres"]["Mixed"]), 5)
        self.assertEqual(len(payload["reserves"]["Mixed"]), 2)
        before = payload["genres"]["Mixed"] + payload["reserves"]["Mixed"]
        self.assertEqual(len({idea["id"] for idea in before}), 7)
        self.assertTrue(all(idea["evidence"] for idea in before))
        roleplay = next(idea["design"] for idea in payload["genres"]["Roleplay & Avatar Sim"]
                        if idea["id"] == "creating")
        rounds = next(idea["design"] for idea in payload["genres"]["Party & Casual"]
                      if idea["id"] == "rounds")
        self.assertEqual(roleplay["kind"], "open_ended")
        self.assertEqual(rounds["kind"], "rounds")
        self.assertIn("join as an editor", roleplay["playtest"])
        self.assertIn("second round", rounds["playtest"])
        self.assertNotEqual(roleplay["locations"], rounds["locations"])
