import csv
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import collector
import research


class ResearchTests(unittest.TestCase):
    def test_new_zero_player_creator_game_and_enrichment(self):
        calls = []

        def get(url, **params):
            calls.append(url)
            if url == collector.EXPLORE:
                return {"sorts": [{"sortId": collector.TOP_CHART, "games": [{"universeId": 1}]}]}
            if url == collector.GAMES:
                uid = int(params["universeIds"])
                return {"data": [{"id": uid, "name": "Game", "genre_l1": "RPG",
                                  "playing": 400 if uid == 1 else 0, "description": "Trade gems",
                                  "created": collector.utc_now(), "creator": {"type": "Group", "id": 12}}]}
            if url.endswith("/gamesV2"):
                return {"data": [{"id": 2}]}
            if url.endswith("/votes"):
                return {"data": [{"id": 2, "upVotes": 0, "downVotes": 0}]}
            if url.endswith("/icons"):
                return {"data": [{"targetId": 2, "state": "Completed", "imageUrl": "icon-url"}]}
            return {"data": [{"universeId": 2, "thumbnails": []}]}

        with tempfile.TemporaryDirectory() as temp, patch("collector.get_json", side_effect=get):
            result = collector.collect(Path(temp), "abc")
            new = next(row for row in result if row["universe_id"] == 2)
            self.assertEqual(new["selection_group"], "recently-created")
            self.assertEqual(new["selection_player_count"], 0)
            self.assertEqual(new["upvotes"], 0)
            self.assertEqual(new["icon_url"], "icon-url")
            self.assertEqual(new["advertised_features"], "trading")
            self.assertEqual(new["selection_chart"], "group-catalog/12")

    def test_legacy_csv_upgrade_and_weekly_evidence(self):
        before = research.moment("2026-12-04T10:00:00Z")
        after = before + timedelta(days=7)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            old = path / "2026-12-03.csv"
            with old.open("w", newline="") as file:
                writer = csv.DictWriter(file, collector.LEGACY_FIELDS)
                writer.writeheader()
                writer.writerow({"universe_id": "100", "name": "Old", "player_count": 0,
                                 "observed_at_utc": "2026-12-03T10:00:00Z"})
            collector.write_rows(old, [])
            self.assertEqual(next(collector.read_rows(old))["player_count"], "0")
            for time in (before, after):
                rows = []
                for uid, count in enumerate([10, 22, 35, 12, 30], 1):
                    row = {"universe_id": uid, "name": f"Game {uid}", "genre": "RPG",
                           "description": "Trading" if uid <= 3 else "Win prizes",
                           "observed_at_utc": time.isoformat(), "created_utc": "2026-03-01T00:00:00Z",
                           "player_count": count * (2 if time == after and uid <= 3 else 1),
                           "changes_observed": "advertised +trading" if time == before and uid == 1 else ""}
                    rows.append(row)
                collector.write_rows(path / f"{time.date()}.csv", rows)
            research.weekly_report(path, after, collector.read_rows)
            report = next((path / "reports").glob("*.md")).read_text()
            self.assertIn("Prototype to test: trading", report)
            self.assertIn("10 → 20 concurrent players", report)
            self.assertIn("matched peers:", report)

    def test_weekly_report_uses_latest_snapshot_within_a_day(self):
        # Item 9: a report run 3 hours after the last snapshot used to
        # see zero games (nearest() had a 90-minute tolerance).
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            rows = [{"universe_id": "1", "name": "Game 1", "genre": "RPG",
                     "description": "Trading", "observed_at_utc": "2026-12-08T09:00:00Z",
                     "created_utc": "2026-03-01T00:00:00Z", "player_count": 10,
                     "changes_observed": ""}]
            collector.write_rows(path / "2026-12-08.csv", rows)
            research.weekly_report(path, research.moment("2026-12-08T12:00:00Z"), collector.read_rows)
            report = next((path / "reports").glob("*.md")).read_text()
            self.assertIn("Games observed: 1", report)
            self.assertIn("Games per discovery chart: none recorded", report)

    def test_advertised_change_from_older_schema(self):
        old = {"name": "Hello", "description": "Build a home"}
        game = {"name": "Hello", "description": "Build a home and trade", "advertised_features": "trading|building"}
        self.assertEqual(research.observed_changes(old, game), "description|advertised +trading")

    def test_metadata_keeps_root_place_price_and_creator(self):
        game = {"id": 7, "name": "G", "description": "", "genre_l1": "RPG", "playing": 1,
                "rootPlaceId": 123, "price": 25,
                "creator": {"type": "User", "id": 9, "name": "Dev", "hasVerifiedBadge": True}}
        data = research.metadata(game)
        self.assertEqual(data["root_place_id"], 123)
        self.assertEqual(data["price"], 25)
        self.assertEqual(data["creator_name"], "Dev")
        self.assertIs(data["creator_verified"], True)

    def test_derived_rates_and_quality_cohort(self):
        now = research.moment("2026-12-08T00:00:00Z")
        game = {"upvotes": 80, "downvotes": 20, "visits": 1000, "favorites": 100,
                "created_utc": "2026-12-03T00:00:00Z", "updated_utc": "2026-12-07T00:00:00Z",
                "player_count": 10}
        rates = research.derived_rates(game, now)
        self.assertEqual(rates["like_ratio"], 0.8)
        self.assertEqual(rates["visits_per_day"], 200.0)
        self.assertEqual(rates["days_since_update"], 1)
        self.assertEqual(research.quality_cohort(game, now), "new")
        # Zero denominators and missing data give None, never an exception.
        self.assertEqual(research.derived_rates({}, now)["like_ratio"], None)
        abandoned = {"player_count": 0, "updated_utc": "2020-01-01T00:00:00Z",
                     "created_utc": "2020-01-01T00:00:00Z"}
        self.assertEqual(research.quality_cohort(abandoned, now), "abandoned")
        low = {"player_count": 5, "upvotes": 1, "downvotes": 9,
               "created_utc": "2020-01-01T00:00:00Z", "updated_utc": "2026-12-07T00:00:00Z"}
        self.assertEqual(research.quality_cohort(low, now), "low_rated")

    def test_nearest_on_day_and_daily_summary(self):
        base = research.moment("2026-12-01T18:00:00Z")
        rows = [{"_time": base + timedelta(days=offset), "_count": count}
                for offset, count in ((0, 100), (1, 120), (7, 200))]
        self.assertIs(research.nearest_on_day(rows, base + timedelta(days=7, hours=5)), rows[2])
        self.assertIsNone(research.nearest_on_day(rows, base + timedelta(days=3)))
        summary = research.daily_summary(rows, base + timedelta(days=7))
        self.assertEqual(summary["playing_now"], 200)
        self.assertEqual(summary["playing_24h_ago"], None)
        self.assertEqual(summary["change_7d_pct"], 100.0)

    def test_creator_games_follow_cursor(self):
        calls = []

        def get(url, **params):
            calls.append(params.get("cursor", ""))
            page = {"data": [{"id": 10}, {"id": 11}], "nextPageCursor": "abc"} if not params.get("cursor") else {
                "data": [{"id": 12}], "nextPageCursor": ""}
            return page

        sources = research.creator_games(
            {1: {"creator_type": "Group", "creator_id": 5}}, "run-1", get)
        self.assertEqual(sources, {10: "group-catalog/5", 11: "group-catalog/5", 12: "group-catalog/5"})
        self.assertEqual(calls, ["", "abc"])

    def test_keyword_search_extracts_universe_ids(self):
        seen_calls = []

        def get(url, **params):
            seen_calls.append((url, params))
            self.assertIn("omni-search", url)
            self.assertEqual(params["searchQuery"], "military")
            self.assertEqual(params["pageType"], "all")
            self.assertTrue(params["sessionId"])
            return {"searchResults": [{"universeId": 42}, {"universeId": 43}]}

        self.assertEqual(research.keyword_search(["military"], get=get),
                         {42: "keyword/military", 43: "keyword/military"})
        self.assertEqual(len(seen_calls), 1)
        self.assertEqual(research.keyword_search(["x"], get=lambda u, **p: (_ for _ in ()).throw(RuntimeError("down"))), {})

    def test_enrich_keeps_completed_thumbnails_only(self):
        details = {1: {"player_count": 100}}

        def get(url, **params):
            if url.endswith("/multiget/thumbnails"):
                return {"data": [{"universeId": 1, "thumbnails": [
                    {"state": "Completed", "imageUrl": "https://img/ok1.png"},
                    {"state": "Pending", "imageUrl": ""},
                    {"state": "Completed", "imageUrl": "https://img/ok2.png"},
                ]}]}
            return {"data": []}

        research.enrich({1: {}}, details, get)
        self.assertEqual(details[1]["thumbnail_urls"], '["https://img/ok1.png","https://img/ok2.png"]')

    def test_enrich_badges_gamepasses_social_and_creators(self):
        details = {1: {"player_count": 100, "creator_type": "Group", "creator_id": 5}}

        def get(url, **params):
            if "badges" in url:
                return {"data": [{"name": "Win 100 rounds", "awardedCount": 50},
                                 {"name": "Reach Level 50", "awardedCount": 5}], "nextPageCursor": ""}
            if "game-passes" in url:
                # Live shape: {"gamePasses": [...]}, no "data" key.
                return {"gamePasses": [{"name": "VIP", "price": 100},
                                       {"name": "2x Speed", "price": 25}],
                        "nextPageToken": ""}
            if "social-links" in url:
                self.fail("The retired endpoint must never be requested")
            if url.endswith("/media"):
                # Live shape: assetType is the string "Video"/"Image".
                return {"data": [{"assetType": "Video", "videoHash": "abc"}]}
            if url.startswith("https://groups.roblox.com"):
                return {"memberCount": 1234}
            return {"data": []}

        research.enrich_badges(details, get, [1])
        self.assertEqual(details[1]["badge_count"], 2)
        self.assertIn("Win 100 rounds", details[1]["top_badges"])
        research.enrich_gamepasses(details, get, [1])
        self.assertEqual(details[1]["gamepass_count"], 2)
        self.assertEqual(details[1]["gamepass_min_price"], 25)
        self.assertEqual(details[1]["gamepass_max_price"], 100)
        research.enrich_media(details, get, [1])
        self.assertNotIn("social_links", details[1])
        self.assertIs(details[1]["has_video"], True)
        research.enrich_creators(details, get)
        self.assertEqual(details[1]["creator_member_count"], 1234)
        # Image-only media means no video.
        image_only = {1: {"player_count": 100}}
        research.enrich_media(
            image_only, lambda u, **p: {"data": [{"assetType": "Image"}]}, [1])
        self.assertIs(image_only[1]["has_video"], False)
        # The old {"data": [...]} game-passes shape still works as a fallback.
        legacy = {1: {"player_count": 100}}
        research.enrich_gamepasses(
            legacy, lambda u, **p: {"data": [{"name": "VIP", "price": 50}],
                                    "nextPageToken": ""}, [1])
        self.assertEqual(legacy[1]["gamepass_count"], 1)
        # A failing optional source leaves the fields blank, not an exception.
        research.enrich_badges(details, lambda u, **p: (_ for _ in ()).throw(RuntimeError("down")), [1])
        self.assertEqual(details[1]["badge_count"], 2)

    def test_enrich_creators_prefers_sampled_top_games(self):
        # 7 group creators; the sample names the 3 smallest games by
        # player count, which are NOT the first 6 alphabetically.
        details = {uid: {"player_count": 100 - uid, "creator_type": "Group",
                         "creator_id": uid} for uid in range(1, 8)}

        def get(url, **params):
            return {"memberCount": int(url.rsplit("/", 1)[-1]) * 10}

        research.enrich_creators(details, get, sample_ids=[7, 6, 5])
        self.assertEqual(details[7]["creator_member_count"], 70)
        self.assertEqual(details[6]["creator_member_count"], 60)
        self.assertEqual(details[5]["creator_member_count"], 50)
        for uid in (1, 2, 3, 4):
            self.assertNotIn("creator_member_count", details[uid])

    def test_thumbnail_analysis_png(self):
        import struct
        import zlib

        def chunk(kind, body):
            return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

        # 2x1 red/green RGB PNG, no filtering.
        raw = b"\x00\xff\x00\x00\x00\xff\x00"
        png = (b"\x89PNG\r\n\x1a\n"
               + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 1, 8, 2, 0, 0, 0))
               + chunk(b"IDAT", zlib.compress(raw))
               + chunk(b"IEND", b""))
        result = research.analyze_image_bytes(png)
        self.assertEqual(result["format"], "png")
        self.assertEqual(result["width"], 2)
        self.assertIn(result["dominant_color"], ("#f01010", "#10f010"))
        self.assertGreater(result["brightness"], 0)
        self.assertIsNone(research.analyze_image_bytes(b"not an image"))
        self.assertIsNone(research.analyze_image_bytes(b""))

        details = {1: {"player_count": 10, "icon_url": "https://example.invalid/icon.png"}}
        research.analyze_thumbnails(details, download=lambda url: png, sample_ids=[1])
        self.assertEqual(details[1]["thumbnail_dominant_color"], result["dominant_color"])


def _pair(uid, genre, description, base_count, end_count, base_day, end_day,
          created="2026-03-01T00:00:00Z"):
    """One (base, end) pair for category_idea, both rows sharing a genre."""
    base = {"universe_id": uid, "name": f"Game {uid}", "genre": genre,
            "description": description, "created_utc": created,
            "_time": research.moment(f"{base_day}T10:00:00Z"), "_count": base_count}
    end = dict(base)
    end["_time"] = research.moment(f"{end_day}T10:00:00Z")
    end["_count"] = end_count
    return (base, end)


def _trading_pool():
    """3 trading games (one per combat genre) doubling, plus 2 flat peers."""
    games = [
        _pair(1, "Action", "Trading", 10, 20, "2026-12-03", "2026-12-10"),
        _pair(2, "Shooter", "Trading", 12, 24, "2026-12-03", "2026-12-10"),
        _pair(3, "FPS", "Trading", 15, 30, "2026-12-03", "2026-12-10"),
        _pair(101, "Action", "Win prizes", 11, 11, "2026-12-03", "2026-12-10"),
        _pair(102, "Shooter", "Win prizes", 13, 13, "2026-12-03", "2026-12-10"),
    ]
    return games


class CrossGenreTests(unittest.TestCase):
    def test_related_genre_groups_do_not_overlap(self):
        seen = set()
        for group in research.RELATED_GENRE_GROUPS:
            self.assertEqual(len(group), len(set(group)))
            self.assertFalse(seen & set(group))
            seen |= set(group)
        self.assertEqual(research.related_genres("Action"),
                         frozenset({"Action", "Fighting", "FPS", "Shooter"}))
        self.assertEqual(research.related_genres("Puzzle"), frozenset({"Puzzle"}))

    def test_cross_genre_pooling_suggests_where_single_genre_would_not(self):
        games = _trading_pool()
        action_only = [pair for pair in games if pair[0]["genre"] == "Action"]
        self.assertIn("No design suggestion yet", research.category_idea(action_only))
        pooled = research.category_idea(games)
        self.assertIn("Prototype to test: trading", pooled)
        self.assertIn("3 distinct games", pooled)
        self.assertIn("Evidence across Action, FPS, Shooter", pooled)
        self.assertIn("2026-12-03 to 2026-12-10", pooled)

    def test_previous_week_pairs_are_used_by_weekly_report(self):
        # Traders double Dec 3 -> Dec 10; their Dec 11 snapshot has no
        # Dec 4 base, so only the previous week's pair can suggest.
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            for day, multiplier in (("2026-12-03", 1), ("2026-12-10", 2), ("2026-12-11", 2)):
                rows = []
                for uid, count in ((1, 10), (2, 12), (3, 15), (101, 11), (102, 13)):
                    trading = uid <= 3
                    rows.append({"universe_id": uid, "name": f"Game {uid}", "genre": "RPG",
                                 "description": "Trading" if trading else "Win prizes",
                                 "observed_at_utc": f"{day}T10:00:00Z",
                                 "created_utc": "2026-03-01T00:00:00Z",
                                 "player_count": count * (multiplier if trading else 1),
                                 "changes_observed": ""})
                collector.write_rows(path / f"{day}.csv", rows)
            research.weekly_report(path, research.moment("2026-12-11T12:00:00Z"),
                                   collector.read_rows)
            report = next((path / "reports").glob("*.md")).read_text()
            self.assertIn("Prototype to test: trading", report)
            self.assertIn("Evidence across RPG, 2026-12-03 to 2026-12-10", report)

    def test_same_game_repeated_across_weeks_alone_does_not_reach_threshold(self):
        games = []
        for end_day, base_day in (("2026-12-10", "2026-12-03"),
                                  ("2026-12-11", "2026-12-04"),
                                  ("2026-12-12", "2026-12-05")):
            games.append(_pair(1, "Action", "Trading", 10, 20, base_day, end_day))
            games.append(_pair(201, "Action", "Win prizes", 11, 11, base_day, end_day))
            games.append(_pair(202, "Shooter", "Win prizes", 13, 13, base_day, end_day))
        self.assertIn("No design suggestion yet", research.category_idea(games))

    def test_peer_age_and_player_band_matching_still_applies(self):
        games = _trading_pool()
        # Peers in a different player band (counts in the thousands).
        wrong_band = [pair for pair in games if pair[0]["universe_id"] <= 3]
        wrong_band += [_pair(101, "Action", "Win prizes", 1000, 1000,
                             "2026-12-03", "2026-12-10"),
                       _pair(102, "Shooter", "Win prizes", 1200, 1200,
                             "2026-12-03", "2026-12-10")]
        self.assertIn("No design suggestion yet", research.category_idea(wrong_band))
        # Peers created recently (age band 0) vs traders (age band 2).
        wrong_age = [pair for pair in games if pair[0]["universe_id"] <= 3]
        wrong_age += [_pair(101, "Action", "Win prizes", 11, 11,
                            "2026-12-03", "2026-12-10", created="2026-12-01T00:00:00Z"),
                      _pair(102, "Shooter", "Win prizes", 13, 13,
                            "2026-12-03", "2026-12-10", created="2026-12-01T00:00:00Z")]
        self.assertIn("No design suggestion yet", research.category_idea(wrong_age))

    def test_ungrouped_genre_is_unchanged(self):
        solo = [_pair(1, "Puzzle", "Trading", 10, 20, "2026-12-03", "2026-12-10"),
                _pair(101, "Puzzle", "Win prizes", 11, 11, "2026-12-03", "2026-12-10")]
        self.assertIn("No design suggestion yet", research.category_idea(solo))
        three = solo + [_pair(2, "Puzzle", "Trading", 12, 24, "2026-12-03", "2026-12-10"),
                        _pair(3, "Puzzle", "Trading", 15, 30, "2026-12-03", "2026-12-10"),
                        _pair(102, "Puzzle", "Win prizes", 13, 13, "2026-12-03", "2026-12-10")]
        pooled = research.category_idea(three)
        self.assertIn("Prototype to test: trading", pooled)
        self.assertIn("Evidence across Puzzle, 2026-12-03 to 2026-12-10", pooled)

    def test_category_idea_deduplicates_exceptions(self):
        games = [
            _pair(1, "Action", "Trading", 10, 20, "2026-12-03", "2026-12-10"),
            _pair(2, "Action", "Trading", 12, 24, "2026-12-03", "2026-12-10"),
            _pair(3, "Action", "Trading", 15, 30, "2026-12-03", "2026-12-10"),
            _pair(4, "Action", "Trading", 14, 10, "2026-12-03", "2026-12-10"),
            _pair(4, "Action", "Trading", 14, 10, "2026-12-04", "2026-12-11"),
            _pair(101, "Action", "Win prizes", 11, 11, "2026-12-03", "2026-12-10"),
            _pair(102, "Action", "Win prizes", 13, 13, "2026-12-03", "2026-12-10"),
            _pair(101, "Action", "Win prizes", 11, 11, "2026-12-04", "2026-12-11"),
        ]
        text = research.category_idea(games)
        self.assertIn("Exceptions (1): Game 4 (universe 4).", text)

    def test_peer_context_tolerates_clock_drift_same_day(self):
        base = research.moment("2026-12-01T10:00:00Z")
        later = base + timedelta(days=7)
        target = {"universe_id": "1", "genre": "RPG", "created_utc": "2025-01-01T00:00:00Z",
                  "_time": base, "_count": 100}
        target_later = dict(target, _time=later, _count=120)
        # Peer is 4 hours later on the same calendar days (outside old 90-min window).
        peer_start = {"universe_id": "2", "genre": "RPG", "created_utc": "2025-01-01T00:00:00Z",
                      "_time": base + timedelta(hours=4), "_count": 110}
        peer_end = dict(peer_start, _time=later + timedelta(hours=4), _count=135)
        summary = research.peer_context({"1": [target, target_later], "2": [peer_start, peer_end]},
                                        target, target_later)
        self.assertIn("1 matched peers: +25 players", summary)

    def test_image_parser_bounds_keyword_dedupe_and_observed_changes_safe(self):
        import struct
        import zlib

        def chunk(kind, body):
            return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

        # Interlaced PNG (interlace=1) must be rejected.
        interlaced = (b"\x89PNG\r\n\x1a\n"
                      + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 1, 8, 2, 0, 0, 1))
                      + chunk(b"IDAT", zlib.compress(b"\x00" * 7))
                      + chunk(b"IEND", b""))
        self.assertIsNone(research._png_pixels(interlaced))
        # Truncated chunk length must be rejected cleanly.
        self.assertIsNone(research._png_pixels(b"\x89PNG\r\n\x1a\n\x00\x00\x01\x00IHDR"))
        # JPEG with standalone RST0 marker (0xD0) before SOF0 must still parse.
        jpeg = b"\xff\xd8\xff\xd0\xff\xc0\x00\x11\x08\x00\x20\x00\x40\x03\x01\x11\x00\x02\x11\x00\x03\x11\x00"
        self.assertEqual(research._jpeg_dimensions(jpeg), (64, 32))
        # Duplicate universe IDs in one response must not shrink the unique limit.
        payload = {"searchResults": [{"universeId": 1}, {"universeId": 1}, {"universeId": 2}]}
        self.assertEqual(research.keyword_search(["sim"], get=lambda u, **p: payload, limit=2),
                         {1: "keyword/sim", 2: "keyword/sim"})
        # Missing advertised_features / description keys must not raise.
        self.assertEqual(research.observed_changes({"name": "A"}, {"name": "A"}), "")
