import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

import collector
import learning
from research import moment


class LearningTests(unittest.TestCase):
    def test_daily_replay_predictions_missing_days_and_retries(self):
        start = moment("2026-12-01T19:10:00Z")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def add(offset, counts, minutes=0, run_id=None):
                now = start + timedelta(days=offset, minutes=minutes)
                rows = [{"run_id": run_id or now.isoformat(), "universe_id": uid, "name": f"Game {uid}",
                         "genre": "Sim", "description": "Collect eggs to unlock a habitat.",
                         "player_count": count, "created_utc": "2025-01-01T00:00:00Z",
                         "observed_at_utc": now.isoformat()} for uid, count in enumerate(counts)]
                collector.write_rows(root / f"{now.date()}.csv", rows)
            def refresh():
                learning.refresh(root, collector.read_rows)
                return json.loads((root / "reports/learning-state.json").read_text())

            # Item 3: the old github-half-hour- exclusion is gone, so
            # this run is kept out by being outside the 17:00-20:00
            # window (15:50), not by its run-id prefix.
            add(0, [900], minutes=-200, run_id="github-half-hour-123")
            add(0, [10, 15, 20])
            add(0, [300, 400, 500], minutes=15)
            state = refresh()
            self.assertEqual(state["pending"]["0"]["prediction"], .5)
            self.assertEqual(state["pending"]["0"]["count"], 10)
            add(1, [18, 15, ""])
            state = refresh()
            self.assertEqual(state["scores"], {"count": 2, "model": .5, "baseline": .5})
            add(2, [30, 12, 0])
            state = refresh()
            self.assertEqual(state["scores"]["count"], 4)
            self.assertIn("Comparable game: Game 1", learning.report(state))
            self.assertEqual(state, refresh())
            (root / "reports/learning-state.json").unlink()
            self.assertEqual(state, refresh())
            add(4, [0, 0, 0])
            self.assertEqual(refresh()["scores"], state["scores"])

    def test_half_hour_run_inside_window_is_now_included(self):
        # Item 3: the github-half-hour- exclusion is gone. A run with
        # that prefix, inside the 17:00-20:00 window, is now a sample.
        start = moment("2026-12-01T19:10:00Z")
        rows = [{"run_id": "github-half-hour-1", "universe_id": "0", "name": "Game 0",
                 "genre": "Sim", "description": "Collect eggs.",
                 "player_count": 10, "created_utc": "2025-01-01T00:00:00Z",
                 "observed_at_utc": start.isoformat()}]
        sample, excluded = learning.daily_sample(rows, "2026-12-01")
        self.assertEqual(sample["0"]["count"], 10)

    def test_daily_sample_excludes_abandoned_and_keeps_new_cohort(self):
        start = moment("2026-12-01T19:10:00Z")
        rows = [
            {"run_id": "r1", "universe_id": "1", "name": "Old Dead Game", "genre": "Sim",
             "description": "Play.", "player_count": 0, "created_utc": "2020-01-01T00:00:00Z",
             "updated_utc": "2020-01-01T00:00:00Z", "observed_at_utc": start.isoformat()},
            {"run_id": "r1", "universe_id": "2", "name": "Brand New", "genre": "Sim",
             "description": "Play.", "player_count": 0, "created_utc": "2026-11-25T00:00:00Z",
             "updated_utc": "2026-12-01T00:00:00Z", "observed_at_utc": start.isoformat()},
        ]
        sample, excluded = learning.daily_sample(rows, "2026-12-01")
        self.assertNotIn("1", sample)
        self.assertEqual(excluded, {"abandoned": 1})
        self.assertEqual(sample["2"]["cohort"], "new")

    def test_experienced_tag_changes_forecast_and_unknown_text_is_blank(self):
        game = {"genre": "Sim", "size": 2, "tags": ["collecting"]}
        group, tags = learning.groups(game)
        model, baseline = learning.predict(game, {"all": [50, 100], group: [20, 40], tags[0]: [16, 18]})
        self.assertGreater(model, baseline)
        self.assertEqual(learning.evidence("Welcome!")["goal"], "")
