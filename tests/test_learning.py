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

            add(0, [900], minutes=-20, run_id="github-half-hour-123")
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

    def test_experienced_tag_changes_forecast_and_unknown_text_is_blank(self):
        game = {"genre": "Sim", "size": 2, "tags": ["collecting"]}
        group, tags = learning.groups(game)
        model, baseline = learning.predict(game, {"all": [50, 100], group: [20, 40], tags[0]: [16, 18]})
        self.assertGreater(model, baseline)
        self.assertEqual(learning.evidence("Welcome!")["goal"], "")
