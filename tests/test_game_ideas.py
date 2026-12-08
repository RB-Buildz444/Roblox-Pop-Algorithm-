import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from game_ideas import COMBINATIONS, PATTERNS, brief, publish
from game_designs import BUILDABILITY, DESIGNS, RELEASE_LOCATIONS, WORLD_LIMITS, WORLD_SHAPES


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
        self.assertEqual(payload["schema_version"], 4)
        self.assertEqual(set(DESIGNS), set(RELEASE_LOCATIONS))
        self.assertEqual(set(DESIGNS), set(PATTERNS) | {"-".join(pair) for pair in COMBINATIONS})
        # Dedupe: exploring/feeding/rounds also match other genres, so
        # their home is "Mixed" (most sources, then alphabetical) and
        # "Party & Casual" keeps no idea of its own.
        self.assertEqual(len(payload["genres"]["Mixed"]), 5)
        self.assertEqual(len(payload["reserves"]["Mixed"]), 5)
        before = payload["genres"]["Mixed"] + payload["reserves"]["Mixed"]
        self.assertEqual(len({idea["id"] for idea in before}), 10)
        self.assertTrue(all(idea["evidence"] for idea in before))
        self.assertNotIn("Party & Casual", payload["genres"])
        all_ids = [idea["id"] for ideas in
                   list(payload["genres"].values()) + list(payload["reserves"].values())
                   for idea in ideas]
        self.assertEqual(len(all_ids), len(set(all_ids)))
        roleplay = next(idea["design"] for idea in payload["genres"]["Roleplay & Avatar Sim"]
                        if idea["id"] == "creating")
        rounds = next(idea["design"] for idea in before if idea["id"] == "rounds")
        self.assertEqual(roleplay["kind"], "open_ended")
        self.assertEqual(rounds["kind"], "rounds")
        self.assertIn("join as an editor", roleplay["playtest"])
        self.assertIn("second round", rounds["playtest"])
        self.assertNotEqual(roleplay["locations"], rounds["locations"])

    def test_world_shapes_and_buildability_cover_every_design(self):
        self.assertEqual(set(WORLD_SHAPES), set(DESIGNS))
        self.assertEqual(set(BUILDABILITY), set(DESIGNS))
        for identity, shape in WORLD_SHAPES.items():
            with self.subTest(idea=identity):
                self.assertTrue(shape["shape"])
                for key in ("size_x", "size_z"):
                    self.assertGreater(shape[key], 0)
                    self.assertLessEqual(shape[key], WORLD_LIMITS["max_size_x"])
                    self.assertEqual(shape[key] % 4, 0)
                self.assertGreater(shape["max_height_studs"], 0)
                self.assertLessEqual(shape["max_height_studs"], WORLD_LIMITS["max_height_studs"])
                self.assertEqual(shape["max_height_studs"] % 4, 0)
        for identity, tag in BUILDABILITY.items():
            with self.subTest(idea=identity):
                self.assertIn(tag["builds_with"], {"world_builder", "game_builder", "shared"})
                self.assertTrue(tag["note"].strip())

    def test_briefs_ranked_by_live_like_ratio_and_split_for_both_builders(self):
        now = datetime(2026, 12, 6, 16, tzinfo=timezone.utc)

        def row(uid, players, description, genre, up, down):
            return {"universe_id": str(uid), "player_count": str(players), "name": f"Game {uid}",
                    "genre": genre, "description": description, "observed_at_utc": now.isoformat(),
                    "upvotes": str(up), "downvotes": str(down)}

        rows = [
            row(11, 100, "Aim at targets", "FPS", 90, 10),
            row(22, 95, "Fight in combat", "FPS", 10, 90),
            row(33, 80, "Feed birds", "Simulation", 50, 50),
            row(44, 75, "Feed birds", "Roleplay & Avatar Sim", 50, 50),
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "2026-12-06.csv").touch()
            publish(root, now, lambda _: iter(rows))
            payload = json.loads((root / "reports" / "game-ideas.json").read_text())
        fps = payload["genres"]["FPS"]
        self.assertEqual([idea["id"] for idea in fps], ["aiming", "combat"])
        self.assertEqual(fps[0]["rank_score"], 0.9)
        self.assertEqual(fps[0]["source_health"]["avg_like_ratio"], 0.9)
        self.assertEqual(fps[1]["rank_score"], 0.1)
        # "feeding" matches two genres but lives in one home only.
        feeding = [idea for ideas in payload["genres"].values() for idea in ideas
                   if idea["id"] == "feeding"]
        self.assertEqual(len(feeding), 1)
        for ideas in list(payload["genres"].values()) + list(payload["reserves"].values()):
            for idea in ideas:
                with self.subTest(idea=idea["id"]):
                    self.assertIn(idea["buildability"],
                                  {"world_builder", "game_builder", "shared"})
                    self.assertTrue(idea["build_note"].strip())
                    self.assertIn("rank_score", idea)
                    design = idea["design"]
                    self.assertEqual(design["world_shape"], WORLD_SHAPES[idea["id"]])
                    self.assertIn("systems", design["mechanics"])
                    self.assertIn("opening", design["mechanics"])
                    self.assertEqual(design["mechanics"]["playtest_checks"],
                                     design["playtest_checks"][:2])
                    self.assertEqual(design["terrain"]["locations"], design["locations"])
                    self.assertEqual(design["terrain"]["playtest_checks"],
                                     design["playtest_checks"][2:])
