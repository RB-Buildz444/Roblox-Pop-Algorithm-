import json
import tempfile
import unittest
from pathlib import Path

import video_learning as vl


def game(name, genre, count, delta=0, streak=0):
    return {"name": name, "genre": genre, "count": count,
            "delta": delta, "streak": streak, "like_ratio": 0.9,
            "tags": []}


def learning_state():
    return {
        "pending": {
            "1": game("Dodge the Bull", "Action", 525, 239, 6),
            "2": game("Anime Genesis", "Action", 55, 44, 3),
            "3": game("Illegal Bugs", "Simulation", 152, 14, 3),
            "9": game("Jujutsu Shenanigans", "Action", 103874),
            "10": game("Grow a Garden", "Simulation", 200000),
        },
        "breakout": {"watchlist": [
            {"uid": "1", "prediction": 0.05},
            {"uid": "2", "prediction": 0.05},
            {"uid": "3", "prediction": 0.05}]},
    }


def candidate(video_id, title, duration="10:00", published="2 weeks ago",
              views="5,000 views", badges=()):
    return {"video_id": video_id, "title": title, "duration": duration,
            "published": published, "views": views,
            "badges": list(badges), "live": False}


class SelectionTests(unittest.TestCase):
    def test_two_breakout_one_popular_same_category(self):
        picks = vl.select_games(learning_state(), vl.empty_state())
        self.assertEqual([p["role"] for p in picks],
                         ["breakout", "breakout", "popular_benchmark"])
        self.assertEqual([p["uid"] for p in picks], ["1", "2", "9"])
        self.assertEqual(picks[2]["genre"], "Action")

    def test_category_rotation_penalises_recent_genre(self):
        state = vl.empty_state()
        state["rotation"] = {"genres": ["Action"], "benchmark_uids": ["9"]}
        picks = vl.select_games(learning_state(), state)
        self.assertEqual(picks[0]["uid"], "3")  # Simulation surfaces
        self.assertNotEqual(picks[-1]["uid"], "9")  # benchmark rotates

    def test_fallback_without_watchlist(self):
        state = learning_state()
        del state["breakout"]
        picks = vl.select_games(state, vl.empty_state())
        self.assertEqual(picks[0]["uid"], "1")  # streak/delta ranking
        self.assertEqual(len(picks), 3)

    def test_clean_game_name(self):
        self.assertEqual(
            vl.clean_game_name("[ UPDATE 1.0 ] Anime Genesis"),
            "Anime Genesis")
        self.assertEqual(vl.clean_game_name("Dodge the Bull 🐂"),
                         "Dodge the Bull")


class SearchTests(unittest.TestCase):
    def test_parse_search_results(self):
        payload = {"contents": [{"videoRenderer": {
            "videoId": "abc123",
            "title": {"runs": [{"text": "Dodge the Bull gameplay"}]},
            "lengthText": {"simpleText": "10:39"},
            "publishedTimeText": {"simpleText": "3 days ago"},
            "viewCountText": {"simpleText": "1,234 views"},
            "badges": [{"metadataBadgeRenderer": {"label": "CC"}}],
        }}]}
        html = f"<script>var ytInitialData = {json.dumps(payload)};</script>"
        results = vl.parse_search_results(html)
        self.assertEqual(results[0]["video_id"], "abc123")
        self.assertEqual(results[0]["badges"], ["CC"])
        self.assertEqual(vl.parse_search_results("no data"), [])

    def test_choose_videos_rejects_shorts_live_and_wrong_game(self):
        candidates = {
            "gameplay": [
                candidate("short", "Dodge the Bull Roblox", "0:45"),
                candidate("wrong", "Some Other Game Roblox gameplay"),
                candidate("good", "Dodge the Bull Roblox gameplay",
                          badges=["CC"]),
            ],
            "review": [
                candidate("good", "Dodge the Bull Roblox gameplay"),
                candidate("rev", "Dodge the Bull Roblox review - worth it?"),
            ],
        }
        chosen = vl.choose_videos(candidates, "Dodge the Bull")
        self.assertEqual([c["video_id"] for c in chosen], ["good", "rev"])
        self.assertIn("gameplay wording", chosen[0]["chosen_because"])
        self.assertTrue(chosen[0]["url"].endswith("good"))

    def test_search_fail_soft(self):
        def boom(url):
            raise OSError("blocked")
        self.assertEqual(vl.search_videos("Dodge the Bull", fetch=boom),
                         {"gameplay": [], "review": []})


class TranscriptTests(unittest.TestCase):
    SEGMENTS = [(0, "Welcome to the hub by the fountain"),
                (30, "the market district is busy but the roads are "
                     "confusing and laggy"),
                (60, "you collect and upgrade to unlock the castle")]

    def test_lexicon_analysis_with_evidence(self):
        analysis = vl.analyse_transcript(self.SEGMENTS)
        self.assertIn("hub", analysis["layout"])
        self.assertIn("fountain", analysis["places"])
        self.assertIn("confusing", analysis["complaints"])
        self.assertIn("collect", analysis["mechanics"])
        self.assertEqual(analysis["evidence"]["hub"], 0)
        self.assertEqual(analysis["source"], "lexicon")

    def test_model_summary_merges_and_failure_degrades(self):
        reply = json.dumps({"places": ["sky island"], "layout": [],
                            "praise": ["cozy"], "complaints": [],
                            "mechanics": []})
        analysis = vl.analyse_transcript(
            self.SEGMENTS, generate=lambda prompt, model=None: reply)
        self.assertIn("sky island", analysis["places"])
        self.assertEqual(analysis["source"], "lexicon+model")

        def boom(prompt, model=None):
            raise OSError("model down")
        analysis = vl.analyse_transcript(self.SEGMENTS, generate=boom)
        self.assertEqual(analysis["source"], "lexicon")

    def test_parse_json3_and_missing_tool(self):
        text = json.dumps({"events": [
            {"tStartMs": 1500, "segs": [{"utf8": "hello "},
                                        {"utf8": "hub"}]}]})
        self.assertEqual(vl.parse_json3(text), [(1, "hello hub")])
        self.assertEqual(
            vl.fetch_transcript("x", which=lambda name: None), [])


class FrameTests(unittest.TestCase):
    def test_sample_indices(self):
        indices = vl.sample_frame_indices(200, wanted=16)
        self.assertEqual(len(indices), 16)
        self.assertGreaterEqual(indices[0], 10)
        self.assertLessEqual(indices[-1], 190)
        self.assertEqual(vl.sample_frame_indices(3), [0, 1, 2])
        self.assertEqual(vl.sample_frame_indices(0), [])

    def test_parse_storyboard_mhtml(self):
        mhtml = (
            b"MIME-Version: 1.0\n"
            b"Content-type: multipart/related; boundary=\"b\"\n\n"
            b"--b\nContent-Type: text/html\n\n<html></html>\n"
            b"--b\nContent-Type: image/webp\n"
            b"Content-Transfer-Encoding: base64\n\n"
            b"aGVsbG8=\n--b--\n")
        self.assertEqual(vl.parse_storyboard_mhtml(mhtml), [b"hello"])
        self.assertEqual(vl.parse_storyboard_mhtml(b"junk"), [])

    def test_tag_frames_fail_soft_keeps_prior(self):
        frames = [(0, b"a"), (30, b"b"), (60, b"c")]
        calls = []

        def describe(data, prompt):
            calls.append(data)
            if data == b"b":
                raise OSError("model down")
            return json.dumps({"setting": ["arena"], "layout": ["ring"],
                               "buildings": [], "characters": [],
                               "ui": [], "text": [], "palette": ["red"],
                               "landmarks": ["bull"]})

        tagged = vl.tag_frames(frames, describe=describe)
        self.assertEqual(len(tagged), 1)
        self.assertEqual(tagged[0]["tags"]["landmarks"], ["bull"])

    def test_fetch_frames_missing_tools(self):
        self.assertEqual(
            vl.fetch_frames("x", 600, which=lambda name: None), [])


def recipe_for(uid, role, layout="central hub", places=("market",)):
    pick = {"uid": uid, "name": f"Game {uid}", "genre": "Action",
            "role": role, "stats": {"count": 100}}
    analyses = [{
        "video_id": f"v{uid}", "kind": "gameplay",
        "url": f"https://www.youtube.com/watch?v=v{uid}",
        "transcript": {"source": "lexicon", "places": list(places),
                       "layout": ["hub", "road"], "praise": ["fun"],
                       "complaints": ["lag"], "mechanics": ["collect"],
                       "evidence": {"hub": 5}},
        "frames": [{"timestamp": 30, "tags": {
            "setting": ["arena"], "layout": [layout],
            "buildings": ["towers"], "characters": [], "ui": [],
            "text": [], "palette": ["bright"], "landmarks": ["gate"]}}],
    }]
    return pick, vl.build_recipe(pick, analyses)


class RecipeAndLearningTests(unittest.TestCase):
    def test_recipe_schema_and_mechanics_separate(self):
        pick, recipe = recipe_for("1", "breakout")
        for field in vl.RECIPE_FIELDS:
            self.assertIn(field, recipe)
        self.assertEqual(recipe["role"], "breakout")
        self.assertEqual(recipe["mechanics_notes"], ["collect"])
        self.assertNotIn("collect", recipe["named_places"])
        self.assertEqual(recipe["evidence"][0]["timestamps"], [5, 30])
        self.assertEqual(recipe["confidence"], 1.0)

    def test_pattern_confirmation_needs_two_games(self):
        state = vl.empty_state()
        pick, recipe = recipe_for("1", "breakout")
        vl.record_game(state, pick, recipe, "2026-12-15")
        self.assertEqual(vl.confirmed_patterns(state), {})
        pick, recipe = recipe_for("9", "popular_benchmark")
        vl.record_game(state, pick, recipe, "2026-12-15")
        confirmed = vl.confirmed_patterns(state)
        self.assertIn("layout_type:central hub", confirmed)
        entry = confirmed["layout_type:central hub"]
        self.assertEqual(entry["roles"],
                         {"breakout": 1, "popular_benchmark": 1})
        self.assertGreater(entry["score"], 0)  # benchmark baseline

    def test_growth_scores_and_decay(self):
        state = vl.empty_state()
        pick, recipe = recipe_for("1", "breakout")
        vl.record_game(state, pick, recipe, "2026-12-15")
        before = state["patterns"]["layout_type:central hub"]["score"]
        pending = {"1": game("Game 1", "Action", 400)}
        scored = vl.update_scores_from_growth(state, pending, "2026-12-22")
        self.assertEqual(scored, 1)
        grown = state["patterns"]["layout_type:central hub"]["score"]
        self.assertGreater(grown, before)
        vl.decay_scores(state, "2027-01-14")  # 30 days after last decay
        decayed = state["patterns"]["layout_type:central hub"]["score"]
        self.assertAlmostEqual(decayed, grown / 2, delta=0.05)

    def test_feedback_and_corrections_idempotent(self):
        state = vl.empty_state()
        pick, recipe = recipe_for("1", "breakout")
        vl.record_game(state, pick, recipe, "2026-12-15")
        state["videos"]["v1"] = {"frames": [
            {"timestamp": 0, "tags": {"setting": ["city"]}}]}
        entries = [
            {"id": "f1", "patterns": ["layout_type:central hub"],
             "rating": 1, "fun": "market", "stuck": "gate",
             "district_returned": "market"},
            {"id": "c1", "video_id": "v1", "field": "setting",
             "wrong": "city", "correct": "arena"},
        ]
        self.assertEqual(vl.apply_feedback(state, entries), 2)
        self.assertEqual(vl.apply_feedback(state, entries), 0)
        self.assertEqual(
            state["videos"]["v1"]["frames"][0]["tags"]["setting"],
            ["arena"])
        self.assertEqual(state["corrections"][0]["correct"], "arena")
        self.assertEqual(state["feedback"][0]["district_returned"],
                         "market")

    def test_suggestions_vary_and_label_exploration(self):
        state = vl.empty_state()
        for uid, role in (("1", "breakout"), ("9", "popular_benchmark")):
            pick, recipe = recipe_for(uid, role)
            vl.record_game(state, pick, recipe, "2026-12-15")
        pick, recipe = recipe_for("2", "breakout", layout="ring road",
                                  places=("dock",))
        vl.record_game(state, pick, recipe, "2026-12-15")
        suggestions = vl.suggest_recipes(state, "2026-12-15")
        self.assertEqual(len(suggestions), 3)
        self.assertTrue(all(s["exploration"] for s in suggestions))


class RefreshTests(unittest.TestCase):
    def _directory(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        directory = Path(tmp.name)
        reports = directory / "reports"
        reports.mkdir()
        (reports / "learning-state.json").write_text(
            json.dumps(learning_state()))
        return directory

    def test_refresh_end_to_end_with_mocks_and_cache(self):
        directory = self._directory()
        searches = []

        def search(name):
            searches.append(name)
            core = vl.clean_game_name(name)
            return {
                "gameplay": [candidate(f"{core}-gp",
                                       f"{core} Roblox gameplay")],
                "review": [candidate(f"{core}-rv",
                                     f"{core} Roblox review")],
            }

        studied = vl.refresh(
            directory, today="2026-12-15", search=search,
            fetch_transcript_fn=lambda vid: TranscriptTests.SEGMENTS,
            fetch_frames_fn=lambda vid, duration: [(30, b"frame")],
            generate=lambda prompt, model=None: json.dumps(
                {"places": [], "layout": [], "praise": [],
                 "complaints": [], "mechanics": []}),
            describe=lambda data, prompt: json.dumps(
                {"setting": ["arena"], "layout": ["central hub"],
                 "buildings": [], "characters": [], "ui": [], "text": [],
                 "palette": ["bright"], "landmarks": []}))
        self.assertEqual(studied, 3)
        state = json.loads(
            (directory / "reports" / "video-learning.json").read_text())
        self.assertEqual(len(state["videos"]), 6)
        roles = {g["role"] for g in state["games"].values()}
        self.assertEqual(roles, {"breakout", "popular_benchmark"})
        self.assertIn("layout_type:central hub",
                      vl.confirmed_patterns(state))
        self.assertTrue(
            (directory / "reports" / "video-learning.md").exists())
        # Second run: same picks rotate, cached videos not re-fetched.
        studied = vl.refresh(
            directory, today="2026-12-22", search=search,
            fetch_transcript_fn=lambda vid: self.fail("cache miss"),
            fetch_frames_fn=lambda vid, duration: self.fail("cache miss"),
            generate=lambda prompt, model=None: "{}",
            describe=lambda data, prompt: "{}")
        self.assertGreaterEqual(studied, 1)

    def test_refresh_off_without_env_or_clients(self):
        directory = self._directory()
        self.assertEqual(vl.refresh(directory), 0)

    def test_refresh_fail_soft_when_search_blocked(self):
        directory = self._directory()

        def search(name):
            raise OSError("youtube blocked")

        studied = vl.refresh(
            directory, today="2026-12-15", search=search,
            fetch_transcript_fn=lambda vid: [],
            fetch_frames_fn=lambda vid, duration: [])
        self.assertEqual(studied, 0)  # no raise; games skipped cleanly


if __name__ == "__main__":
    unittest.main()
