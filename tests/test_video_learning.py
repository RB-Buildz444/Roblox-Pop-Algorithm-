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
            vl.fetch_transcript("x", which=lambda name: None,
                                command=[]), [])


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
        # Coherence guard: anchored on a real game; exploration only
        # from a same-category game, so a slot may stay empty.
        self.assertTrue(all(s["anchor_game"] for s in suggestions))
        self.assertTrue(any(s["exploration"] for s in suggestions))


class ToolAndCacheFixTests(unittest.TestCase):
    """First-live-run fix: tool reachability, cache, degraded label."""

    def test_yt_dlp_command_prefers_module_then_binary(self):
        # Module first: the venv holds yt-dlp's curl-cffi extra and
        # the bgutil PO-token plugin; a PATH binary would miss both.
        self.assertEqual(
            vl.yt_dlp_command(which=lambda name: "/usr/bin/yt-dlp",
                              executable="/opt/py/bin/python",
                              find_spec=lambda name: object()),
            ["/opt/py/bin/python", "-m", "yt_dlp"])
        self.assertEqual(
            vl.yt_dlp_command(which=lambda name: "/usr/bin/yt-dlp",
                              find_spec=lambda name: None),
            ["yt-dlp"])
        # Binary off PATH but module installed for this interpreter:
        # the exact Actions failure mode from run #1.
        self.assertEqual(
            vl.yt_dlp_command(which=lambda name: None,
                              executable="/opt/py/bin/python",
                              find_spec=lambda name: object()),
            ["/opt/py/bin/python", "-m", "yt_dlp"])
        self.assertIsNone(
            vl.yt_dlp_command(which=lambda name: None,
                              find_spec=lambda name: None))
        status = vl.tool_status(
            which=lambda name: "/usr/bin/ffmpeg"
            if name == "ffmpeg" else None,
            executable="/opt/py/bin/python",
            find_spec=lambda name: object())
        self.assertEqual(status, {"yt_dlp": True, "ffmpeg": True,
                                  "js_runtime": False})

    def test_yt_dlp_args_include_pot_server_home(self):
        args = vl._yt_dlp_args(
            lambda name: "deno" if name == "deno" else None, "mweb",
            environ={"COLLECTOR_POT_SERVER_HOME": "/pot/server"})
        self.assertIn(
            "youtubepot-bgutilscript:server_home=/pot/server", args)
        self.assertIn("youtube:player_client=mweb", args)
        args = vl._yt_dlp_args(lambda name: None, None, environ={})
        self.assertEqual(args, [])

    def test_fetch_transcript_waits_longer_after_429(self):
        sleeps = []

        class Result:
            returncode = 1
            stderr = "ERROR: HTTP Error 429: Too Many Requests"

        def runner(command, timeout):
            return Result()

        self.assertEqual(
            vl.fetch_transcript(
                "x", runner=runner, which=lambda name: None,
                command=["yt-dlp"], sleeper=sleeps.append,
                clients=(None, "tv")), [])
        self.assertEqual(sleeps, [vl.RATE_LIMIT_SLEEP_SECONDS])

    def test_fetch_transcript_uses_module_command(self):
        calls = []

        class Result:
            returncode = 1

        def runner(command, timeout):
            calls.append(command)
            return Result()

        self.assertEqual(
            vl.fetch_transcript(
                "x", runner=runner, which=lambda name: None,
                command=["/opt/py/bin/python", "-m", "yt_dlp"]), [])
        self.assertTrue(calls)
        self.assertEqual(calls[0][:3],
                         ["/opt/py/bin/python", "-m", "yt_dlp"])

    def _video(self, video_id="v1"):
        return {"video_id": video_id, "title": "Game Roblox gameplay",
                "kind": "gameplay",
                "url": f"https://www.youtube.com/watch?v={video_id}",
                "duration": "10:00"}

    def test_empty_analysis_not_cached_and_retries(self):
        state = vl.empty_state()
        analysis = vl.analyse_video(
            self._video(), state,
            fetch_transcript_fn=lambda vid: [],
            fetch_frames_fn=lambda vid, duration: [])
        self.assertTrue(analysis["empty"])
        self.assertTrue(analysis["retry_next_run"])
        self.assertNotIn("v1", state["videos"])
        # Next run retries instead of serving the empty cache entry.
        analysis = vl.analyse_video(
            self._video(), state,
            fetch_transcript_fn=lambda vid: TranscriptTests.SEGMENTS,
            fetch_frames_fn=lambda vid, duration: [])
        self.assertNotIn("cache_hit", analysis)
        self.assertIn("v1", state["videos"])

    def test_poisoned_cache_entry_invalidated(self):
        # The five run-#1 entries: transcript "none", 0 frames.
        state = vl.empty_state()
        state["videos"]["v1"] = {
            "video_id": "v1", "transcript": {"source": "none"},
            "frames": [], "frames_sampled": 0}
        analysis = vl.analyse_video(
            self._video(), state,
            fetch_transcript_fn=lambda vid: TranscriptTests.SEGMENTS,
            fetch_frames_fn=lambda vid, duration: [(30, b"frame")],
            describe=lambda data, prompt: json.dumps(
                {"setting": ["arena"], "layout": [], "buildings": [],
                 "characters": [], "ui": [], "text": [], "palette": [],
                 "landmarks": []}))
        self.assertNotIn("cache_hit", analysis)
        self.assertEqual(analysis["transcript"]["source"], "lexicon")
        self.assertEqual(len(analysis["frames"]), 1)
        self.assertEqual(state["videos"]["v1"]["frames_sampled"], 1)

    def test_real_transcript_with_no_hits_stays_cached(self):
        state = vl.empty_state()
        vl.analyse_video(
            self._video(), state,
            fetch_transcript_fn=lambda vid: [(0, "hello there friend")],
            fetch_frames_fn=lambda vid, duration: [])
        self.assertIn("v1", state["videos"])
        again = vl.analyse_video(
            self._video(), state,
            fetch_transcript_fn=lambda vid: self.fail("cache miss"),
            fetch_frames_fn=lambda vid, duration: self.fail("cache miss"))
        self.assertTrue(again["cache_hit"])

    def test_degraded_status_and_report_label(self):
        empty = {"transcript": {"source": "none"}, "frames": [],
                 "frames_sampled": 0}
        status = vl.run_status(
            [empty], {"yt_dlp": False, "ffmpeg": True},
            "2026-12-15", games_picked=3)
        self.assertTrue(status["degraded"])
        self.assertEqual(status["missing_tools"], ["yt_dlp"])
        self.assertEqual(status["empty_videos"], 1)
        state = vl.empty_state()
        state["last_run"] = "2026-12-15"
        state["last_run_status"] = status
        text = vl.report(state)
        self.assertIn("DEGRADED RUN", text)
        self.assertIn("yt-dlp MISSING", text)
        self.assertIn("transcripts: 0", text)
        healthy = vl.run_status(
            [{"transcript": {"source": "lexicon"},
              "frames": [{"timestamp": 1, "tags": {}}],
              "frames_sampled": 16}],
            {"yt_dlp": True, "ffmpeg": True}, "2026-12-15",
            games_picked=3)
        self.assertFalse(healthy["degraded"])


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

    def test_refresh_degraded_run_labelled_and_not_cached(self):
        # Run #1 replay: videos chosen, tools missing, all empty.
        directory = self._directory()

        def search(name):
            core = vl.clean_game_name(name)
            return {"gameplay": [candidate(
                f"{core}-gp", f"{core} Roblox gameplay")], "review": []}

        studied = vl.refresh(
            directory, today="2026-12-15", search=search,
            fetch_transcript_fn=lambda vid: [],
            fetch_frames_fn=lambda vid, duration: [],
            tools={"yt_dlp": False, "ffmpeg": False})
        self.assertEqual(studied, 3)
        state = json.loads(
            (directory / "reports" / "video-learning.json").read_text())
        self.assertEqual(state["videos"], {})  # nothing poisoned cached
        status = state["last_run_status"]
        self.assertTrue(status["degraded"])
        # Vision on hold: ffmpeg absence cannot degrade the run.
        self.assertEqual(status["missing_tools"], ["yt_dlp"])
        self.assertEqual(status["empty_videos"], 3)
        self.assertEqual(status["transcripts"], 0)
        report = (directory / "reports"
                  / "video-learning.md").read_text()
        self.assertIn("DEGRADED RUN", report)
        self.assertIn("vision OFF", report)


class DiagnosticFixTests(unittest.TestCase):
    """Run-#2 fix: stderr logging, JS runtime, client fallbacks."""

    class Result:
        def __init__(self, returncode=0, stderr=""):
            self.returncode = returncode
            self.stderr = stderr
            self.stdout = ""

    def _client_of(self, command):
        for arg in command:
            if arg.startswith("youtube:player_client="):
                return arg.split("=", 1)[1]
        return "default"

    def test_classify_yt_dlp_failure(self):
        cases = [
            ("ERROR: Sign in to confirm you're not a bot", 1,
             "bot_check"),
            ("HTTP Error 403: Forbidden", 1, "http_403"),
            ("HTTP Error 429: Too Many Requests", 1, "http_429"),
            ("This client requires a PO Token", 1, "po_token"),
            ("x has no automatic captions", 0, "no_captions"),
            ("Requested format is not available", 1,
             "format_unavailable"),
            ("The read operation timed out", 1, "timeout"),
            ("SSL: CERTIFICATE_VERIFY_FAILED", 1, "ssl_error"),
            ("", 0, "no_output"),
            ("something else", 1, "unknown"),
        ]
        for text, returncode, expected in cases:
            self.assertEqual(
                vl.classify_yt_dlp_failure(text, returncode), expected)

    def test_js_runtime_preference(self):
        self.assertEqual(
            vl.js_runtime(which=lambda name: "/usr/bin/node"
                          if name == "node" else None), "node")
        self.assertEqual(
            vl.js_runtime(which=lambda name: f"/usr/bin/{name}"),
            "deno")
        self.assertIsNone(vl.js_runtime(which=lambda name: None))

    def test_transcript_logs_stderr_and_falls_back_clients(self):
        calls, sleeps, failures = [], [], []

        def runner(command, timeout):
            calls.append(command)
            client = self._client_of(command)
            if client in ("default", "tv"):
                return self.Result(
                    1, "ERROR: Sign in to confirm you're not a bot")
            out = Path(command[command.index("-o") + 1])
            out.with_name(out.name.replace(
                ".%(ext)s", ".en.json3")).write_text(json.dumps(
                    {"events": [{"tStartMs": 0,
                                 "segs": [{"utf8": "hello hub"}]}]}))
            return self.Result(0)

        with self.assertLogs(level="WARNING") as logs:
            segments = vl.fetch_transcript(
                "vid1", runner=runner,
                which=lambda name: "/usr/bin/node"
                if name == "node" else None,
                command=["yt-dlp"], failures=failures,
                sleeper=sleeps.append)
        self.assertEqual(segments, [(0, "hello hub")])
        # Default -> tv -> web_safari, stopping at first success;
        # nonzero return skips the second language per client.
        self.assertEqual([self._client_of(c) for c in calls],
                         ["default", "tv", "web_safari"])
        self.assertEqual(sleeps, [vl.CLIENT_FALLBACK_SLEEP_SECONDS] * 2)
        for command in calls:
            self.assertIn("--js-runtimes", command)
            self.assertIn("node", command)
        self.assertEqual(
            [(f["client"], f["error_class"], f["returncode"])
             for f in failures],
            [("default", "bot_check", 1), ("tv", "bot_check", 1)])
        joined = "\n".join(logs.output)
        self.assertIn("class=bot_check", joined)
        self.assertIn("not a bot", joined)  # stderr tail is logged
        # Only classes are stored, never stderr text.
        self.assertNotIn("stderr", failures[0])

    def test_transcript_all_clients_fail_bounded(self):
        calls, failures = [], []

        def runner(command, timeout):
            calls.append(command)
            return self.Result(1, "HTTP Error 403: Forbidden")

        self.assertEqual(
            vl.fetch_transcript(
                "vid1", runner=runner, which=lambda name: None,
                command=["yt-dlp"], failures=failures,
                sleeper=lambda seconds: None), [])
        self.assertEqual(len(calls), len(vl.PLAYER_CLIENTS))
        self.assertEqual([f["error_class"] for f in failures],
                         ["http_403"] * len(vl.PLAYER_CLIENTS))

    def test_frames_fallback_and_failure_recording(self):
        calls, failures = [], []
        mhtml = (
            b"MIME-Version: 1.0\n"
            b"Content-type: multipart/related; boundary=\"b\"\n\n"
            b"--b\nContent-Type: image/webp\n"
            b"Content-Transfer-Encoding: base64\n\n"
            b"aGVsbG8=\n--b--\n")

        def runner(command, timeout):
            calls.append(command)
            if command[0] == "ffmpeg":
                Path(command[-1]).write_bytes(b"jpeg")
                return self.Result(0)
            if self._client_of(command) == "default":
                return self.Result(1, "HTTP Error 429: Too Many "
                                      "Requests")
            out = Path(command[command.index("-o") + 1])
            out.with_name(out.name.replace(
                ".%(ext)s", ".mhtml")).write_bytes(mhtml)
            return self.Result(0)

        frames = vl.fetch_frames(
            "vid1", 600, runner=runner,
            which=lambda name: f"/usr/bin/{name}",
            command=["yt-dlp"], failures=failures,
            sleeper=lambda seconds: None)
        self.assertEqual(len(frames), 1)  # identical crops deduped
        yt_calls = [c for c in calls if c[0] == "yt-dlp"]
        self.assertEqual([self._client_of(c) for c in yt_calls],
                         ["default"] * 3 + ["tv"])
        self.assertEqual([f["error_class"] for f in failures],
                         ["http_429"] * 3)
        self.assertTrue(all(f["stage"] == "frames" for f in failures))

    def test_failure_summary_in_status_and_report(self):
        empty = {"video_id": "v1", "transcript": {"source": "none"},
                 "frames": [], "frames_sampled": 0,
                 "fetch_failures": [
                     {"stage": "transcript", "video_id": "v1",
                      "client": "default", "returncode": 1,
                      "error_class": "bot_check"},
                     {"stage": "frames", "video_id": "v1",
                      "client": "tv", "returncode": 1,
                      "error_class": "bot_check"},
                     {"stage": "frames", "video_id": "v1",
                      "client": "mweb", "returncode": 1,
                      "error_class": "http_403"}]}
        status = vl.run_status(
            [empty], {"yt_dlp": True, "ffmpeg": True,
                      "js_runtime": False},
            "2026-12-15", games_picked=3)
        self.assertTrue(status["degraded"])
        # JS runtime absence is diagnostic, not a missing tool.
        self.assertEqual(status["missing_tools"], [])
        self.assertEqual(status["failure_classes"],
                         {"bot_check": 2, "http_403": 1})
        self.assertEqual(status["videos_with_fetch_failures"], 1)
        state = vl.empty_state()
        state["last_run"] = "2026-12-15"
        state["last_run_status"] = status
        text = vl.report(state)
        self.assertIn("JS runtime MISSING", text)
        self.assertIn("bot_check×2", text)
        self.assertIn("http_403×1", text)
        # Cache hits fetched nothing: stored failures don't recount.
        cached = {**empty, "cache_hit": True}
        status = vl.run_status(
            [cached], {"yt_dlp": True, "ffmpeg": True},
            "2026-12-15", games_picked=3)
        self.assertEqual(status["failure_classes"], {})

    def test_analyse_video_collects_fetch_failures(self):
        def fetch_transcript_fn(vid, failures=None):
            failures.append({"stage": "transcript", "video_id": vid,
                             "client": "default", "returncode": 1,
                             "error_class": "bot_check"})
            return []

        state = vl.empty_state()
        video = {"video_id": "v1", "title": "Game Roblox gameplay",
                 "kind": "gameplay",
                 "url": "https://www.youtube.com/watch?v=v1",
                 "duration": "10:00"}
        analysis = vl.analyse_video(
            video, state, fetch_transcript_fn=fetch_transcript_fn,
            fetch_frames_fn=lambda vid, duration: [])
        self.assertTrue(analysis["empty"])
        self.assertEqual(
            [f["error_class"] for f in analysis["fetch_failures"]],
            ["bot_check"])


if __name__ == "__main__":
    unittest.main()


class TranscriptFirstTests(unittest.TestCase):
    """Vision on hold: caption-gated selection, no frames, counts."""

    def _candidates(self):
        return {
            "gameplay": [
                candidate("gp-nocap", "Dodge the Bull Roblox gameplay"),
                candidate("gp-cap", "Dodge the Bull Roblox gameplay",
                          views="100 views"),
            ],
            "review": [
                candidate("rv-nocap", "Dodge the Bull Roblox review"),
            ],
        }

    def test_only_captioned_videos_chosen_and_counts(self):
        stats = {}
        chosen = vl.choose_videos(
            self._candidates(), "Dodge the Bull",
            caption_checker=lambda vid: vid == "gp-cap",
            caption_stats=stats)
        self.assertEqual([c["video_id"] for c in chosen], ["gp-cap"])
        self.assertTrue(chosen[0]["captions_listed"])
        self.assertEqual(stats["empty_slots"], ["review"])
        self.assertEqual(stats["checked"], 3)
        self.assertEqual(stats["with_captions"], 1)

    def test_cc_badge_counts_without_metadata_check(self):
        candidates = {"gameplay": [candidate(
            "gp", "Dodge the Bull Roblox gameplay", badges=["CC"])],
            "review": []}
        stats = {}
        chosen = vl.choose_videos(
            candidates, "Dodge the Bull",
            caption_checker=lambda vid: self.fail("badge should count"),
            caption_stats=stats)
        self.assertEqual([c["video_id"] for c in chosen], ["gp"])
        self.assertEqual(stats["with_captions"], 1)

    def test_check_captions_metadata(self):
        class Result:
            def __init__(self, stdout, returncode=0, stderr=""):
                self.stdout = stdout
                self.returncode = returncode
                self.stderr = stderr

        def runner(command, timeout):
            self.assertIn("--dump-single-json", command)
            return Result(json.dumps(
                {"subtitles": {}, "automatic_captions": {"en": []}}))

        self.assertTrue(vl.check_captions(
            "v1", runner=runner, command=["yt-dlp"],
            which=lambda name: None))
        self.assertFalse(vl.check_captions(
            "v2", runner=lambda c, timeout: Result("{}"),
            command=["yt-dlp"], which=lambda name: None))
        failures = []
        self.assertIsNone(vl.check_captions(
            "v3",
            runner=lambda c, timeout: Result(
                "", returncode=1, stderr="HTTP Error 429"),
            command=["yt-dlp"], which=lambda name: None,
            failures=failures))
        self.assertEqual(failures[0]["error_class"], "http_429")
        self.assertEqual(failures[0]["stage"], "captions_check")

    def test_vision_off_skips_frames(self):
        state = vl.empty_state()
        video = {"video_id": "v1", "title": "t", "kind": "review",
                 "url": "u", "duration": "10:00"}
        analysis = vl.analyse_video(
            video, state,
            fetch_transcript_fn=lambda vid: TranscriptTests.SEGMENTS,
            fetch_frames_fn=lambda vid, duration: self.fail(
                "frames fetched while vision on hold"))
        self.assertEqual(analysis["frames"], [])
        self.assertEqual(analysis["frames_sampled"], 0)
        self.assertFalse(vl.vision_enabled({}))
        self.assertTrue(vl.vision_enabled(
            {"COLLECTOR_VIDEO_VISION": "1"}))

    def test_frames_only_cache_reeligible_for_transcript(self):
        state = vl.empty_state()
        state["videos"]["v1"] = {
            "video_id": "v1", "transcript": {"source": "none"},
            "frames": [{"timestamp": 5, "tags": {"setting": ["arena"]}}],
            "frames_sampled": 1}
        video = {"video_id": "v1", "title": "t", "kind": "gameplay",
                 "url": "u", "duration": "10:00"}
        analysis = vl.analyse_video(
            video, state,
            fetch_transcript_fn=lambda vid: TranscriptTests.SEGMENTS,
            fetch_frames_fn=lambda vid, duration: self.fail("no frames"))
        self.assertEqual(analysis["transcript"]["source"], "lexicon")
        self.assertEqual(len(analysis["frames"]), 1)  # kept, merged
        self.assertEqual(
            state["videos"]["v1"]["transcript"]["source"], "lexicon")
        again = vl.analyse_video(
            video, state,
            fetch_transcript_fn=lambda vid: self.fail("cache miss"),
            fetch_frames_fn=lambda vid, duration: self.fail("cache miss"))
        self.assertTrue(again["cache_hit"])

    def test_status_vision_off_ffmpeg_not_missing_and_counts(self):
        status = vl.run_status(
            [{"transcript": {"source": "lexicon"}, "frames": [],
              "frames_sampled": 0}],
            {"yt_dlp": True, "ffmpeg": False, "js_runtime": True},
            "2026-12-15", games_picked=3, vision=False,
            caption_availability={
                "checked": 5, "with_captions": 2, "unknown": 1,
                "per_game": [{"name": "Game", "checked": 5,
                              "with_captions": 2,
                              "empty_slots": ["review"]}]})
        self.assertEqual(status["missing_tools"], [])
        self.assertFalse(status["degraded"])
        state = vl.empty_state()
        state["last_run"] = "2026-12-15"
        state["last_run_status"] = status
        text = vl.report(state)
        self.assertIn("vision OFF", text)
        self.assertIn("2 of 5 checked candidates had captions", text)
        self.assertIn("empty slots", text)

    def test_suggestions_coherent_anchor(self):
        state = vl.empty_state()
        for uid, role in (("1", "breakout"), ("9", "popular_benchmark")):
            pick, recipe = recipe_for(uid, role)
            vl.record_game(state, pick, recipe, "2026-12-15")
        # A different-category game with wild tags must not leak in.
        pick, recipe = recipe_for("2", "breakout", layout="desert ring",
                                  places=("snowman",))
        pick["genre"] = "Simulation"
        recipe["genre"] = "Simulation"
        vl.record_game(state, pick, recipe, "2026-12-15")
        for suggestion in vl.suggest_recipes(state, "2026-12-15"):
            self.assertNotEqual(suggestion.get("layout_type"),
                                "desert ring")
            self.assertNotIn("snowman",
                             str(suggestion.get("named_places")))
            if suggestion["exploration"]:
                self.assertNotIn("snowman", suggestion["exploration"])
                self.assertNotIn("desert", suggestion["exploration"])
