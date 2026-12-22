import unittest
import learning


def game(n):
    return dict(name="Demo", count=n, size=len(str(n)), genre="Sim",
                tags=[], cohort="new")


class ForecastTests(unittest.TestCase):
    def test_warmup_does_not_score_unfinished_windows(self):
        state = {}
        for day in range(1, 7):
            sample = {"near": game(950), "far": game(75)}
            if day == 2:
                sample["near"] = game(1100)
            learning.advance_breakout(state, f"2026-01-{day:02d}", sample)
        b = state["breakout"]
        forecasts = b["history"]["2026-01-06"]
        self.assertGreater(forecasts["near"]["prediction"], forecasts["far"]["prediction"])
        self.assertEqual(b["scores"]["count"], 0)
        self.assertEqual(b["totals"], {})
        self.assertNotIn("paired_scores", b)
        self.assertEqual(forecasts["near"]["previous_prediction"], 0.05)

    def test_distance_and_fallback(self):
        totals = {learning.key("breakout-proximity", "near"): [12, 60],
                  learning._distance_group(game(600)): [2, 30],
                  learning._distance_group(game(970)): [10, 30]}
        high, baseline = learning.breakout_predict(game(970), totals)
        low, other_baseline = learning.breakout_predict(game(600), totals)
        self.assertEqual(baseline, other_baseline)
        self.assertGreater(high, low)
        self.assertEqual((high, baseline), learning.breakout_predict(
            game(970), totals, {"near": [100, 100]}))

    def test_gaps_excluded_from_temporary_estimate(self):
        old = dict(game(905), observations=1, hit=True)
        self.assertEqual(learning._warmup_counts(
            {"2026-01-01": {"id": old}}, "2026-01-03"), {})

    def test_only_paired_forecasts_enter_comparison(self):
        state = {}
        learning.advance_breakout(state, "2026-01-01", {"game": game(990)})
        b = state["breakout"]
        # A prediction issued by the previous release.
        del b["history"]["2026-01-01"]["game"]["previous_prediction"]
        for day in range(2, 9):
            learning.advance_breakout(state, f"2026-01-{day:02d}", {"game": game(990)})
        self.assertEqual(b["scores"]["count"], 1)
        self.assertNotIn("paired_scores", b)
        old = b["history"]["2026-01-02"]["game"].copy()
        learning.advance_breakout(state, "2026-01-09", {"game": game(1000)})
        scores = b["paired_scores"]
        self.assertEqual(scores["count"], 1)
        self.assertEqual(b["scores"]["count"], 2)
        self.assertAlmostEqual(scores["model"], (1 - old["prediction"])**2)
        self.assertAlmostEqual(scores["previous"], (1 - old["previous_prediction"])**2)
        self.assertAlmostEqual(scores["baseline"], (1 - old["baseline"])**2)
        self.assertEqual(b["crossed"], 1)

    def test_fine_band_uses_warmup_after_coarse_matures(self):
        totals = {learning.key("breakout-proximity", "near"): [62, 141]}
        warmup = {
            learning._distance_group(game(990)): [8.0, 10.0],
            learning._distance_group(game(810)): [1.0, 10.0],
        }
        high, _ = learning.breakout_predict(game(990), totals, warmup)
        low, _ = learning.breakout_predict(game(810), totals, warmup)
        self.assertGreater(high, low)
