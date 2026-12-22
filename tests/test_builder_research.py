import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import builder_research


class BuilderResearchTests(unittest.TestCase):
    def test_sustained_growth_peers_and_source_excerpts(self):
        for minutes in (30, 180):
            with self.subTest(cadence_minutes=minutes):
                self.check_sustained_growth(timedelta(minutes=minutes))

    def check_sustained_growth(self, cadence):
        start = datetime(2026, 12, 1, 15, tzinfo=timezone.utc)
        snapshots = {}
        for day in range(5):
            date = start + timedelta(days=day)
            rows = snapshots.setdefault(date.date().isoformat(), [])
            for slot in range(3):
                when = date + cadence * slot
                for uid, counts in (
                    (1, [150, 155, 160] if day >= 3 else [100] * 3),
                    (2, [98, 96, 94]),
                    (3, [100, 100, 400] if day >= 3 else [100] * 3),
                    (4, [150, 155, 160] if day == 4 else [100] * 3),
                ):
                    rows.append({
                        "universe_id": str(uid), "name": f"Game {uid}",
                        "description": "Start by catching fish. Sell fish for coins. Spend coins to unlock new tanks.",
                        "genre": "Simulation", "subgenre": "Tycoon",
                        "observed_at_utc": when.isoformat(),
                        "created_utc": "2026-11-22T00:00:00Z", "player_count": str(counts[slot]),
                    })

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for day in snapshots:
                (root / f"{day}.csv").touch()
            now = start + timedelta(days=4) + 2 * cadence
            builder_research.report(root, now, lambda path: iter(snapshots[path.stem]))
            result = json.loads((root / "reports" / "builder-research.json").read_text())

        self.assertEqual(result["games_evaluated"], 4)
        self.assertEqual(result["status"], "growth_found")
        [growing] = result["genres"]["Simulation"]
        self.assertEqual(growing["universe_id"], 1)
        self.assertEqual(growing["earlier_growth_date_utc"], "2026-12-04")
        self.assertEqual([p["universe_id"] for p in growing["flat_or_declining_comparisons"]], [2])
        self.assertEqual(growing["listing_evidence"]["earn"], "Sell fish for coins.")
        self.assertEqual(growing["listing_evidence"]["unlock"], "Spend coins to unlock new tanks.")
        self.assertEqual(result["trend_summary"]["flat_24h"], 3)
        self.assertEqual(result["trend_summary"]["down_24h"], 0)
        self.assertEqual(result["trend_summary"]["unknown_7d"], 4)
        self.assertEqual(result["trend_summary"]["unknown"], 4)
        self.assertEqual(result["trend_summary"]["unknown_both"], 0)
        self.assertIn("games_excluded_abandoned", result)
        self.assertIn("trend", growing)

    def test_abandoned_games_are_excluded(self):
        # 8 days at 100 players, then the last snapshot drops to 0 and
        # the game has not been updated since 2020: it has a baseline,
        # so it reaches the quality filter and is excluded there.
        start = datetime(2026, 12, 1, 15, tzinfo=timezone.utc)
        snapshots = {}
        for day in range(8):
            date = start + timedelta(days=day)
            rows = snapshots.setdefault(date.date().isoformat(), [])
            for slot in range(3):
                when = date + timedelta(minutes=180) * slot
                count = 0 if day == 7 and slot == 2 else 100
                rows.append({
                    "universe_id": "9", "name": "Dead Game",
                    "description": "Start by catching fish.",
                    "genre": "Simulation", "subgenre": "Tycoon",
                    "observed_at_utc": when.isoformat(),
                    "created_utc": "2020-01-01T00:00:00Z",
                    "updated_utc": "2020-01-01T00:00:00Z", "player_count": str(count),
                })
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for day in snapshots:
                (root / f"{day}.csv").touch()
            now = start + timedelta(days=7) + timedelta(minutes=360)
            builder_research.report(root, now, lambda path: iter(snapshots[path.stem]))
            result = json.loads((root / "reports" / "builder-research.json").read_text())
        self.assertEqual(result["games_excluded_abandoned"], 1)
        self.assertEqual(result["games_evaluated"], 0)

    def test_recent_window_skips_close_duplicate_runs(self):
        base = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        rows = [
            {"_time": base, "_count": 100},
            {"_time": base + timedelta(minutes=30), "_count": 110},
            {"_time": base + timedelta(minutes=60), "_count": 120},
            {"_time": base + timedelta(minutes=65), "_count": 125},
        ]
        window = builder_research.recent_window(rows, len(rows) - 1)
        self.assertEqual([r["_count"] for r in window], [100, 110, 125])
