import csv
import json
import tempfile
import unittest
from pathlib import Path

import vision

GOOD = json.dumps({
    "setting": ["City", "street"], "layout": ["central road"],
    "buildings": ["houses"], "characters": ["avatar"],
    "ui": ["buttons"], "text": ["UPDATE"],
})


def row(uid, players, thumbs=("http://img/a.png",), name="Game"):
    return {
        "universe_id": str(uid), "observed_at_utc": "2026-12-15T00:00:00Z",
        "player_count": str(players), "name": name,
        "thumbnail_urls": json.dumps(list(thumbs)), "icon_url": "",
    }


class VisionTests(unittest.TestCase):
    def test_parse_tags_checklist_and_cleanup(self):
        tags = vision.parse_tags("```json\n" + GOOD + "\n```")
        self.assertEqual(tags["setting"], ["city", "street"])
        self.assertEqual(tags["text"], ["update"])
        self.assertIsNone(vision.parse_tags("no json here"))
        self.assertIsNone(vision.parse_tags('{"setting": []}'))

    def test_sample_top_plus_watchlist(self):
        rows = [row(i, 1000 - i) for i in range(30)] + [row(999, 5)]
        sample = vision.select_sample(rows, watchlist_ids=[999, 0])
        ids = [int(r["universe_id"]) for r in sample]
        self.assertEqual(len(ids), 26)
        self.assertIn(999, ids)
        self.assertEqual(ids.count(0), 1)

    def _directory(self, rows):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        directory = Path(tmp.name)
        with (directory / "2026-12-15.csv").open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        return directory

    @staticmethod
    def _read(path):
        with Path(path).open(newline="") as handle:
            return list(csv.DictReader(handle))

    def test_refresh_caches_by_hash_and_merges_game_tags(self):
        directory = self._directory([row(1, 500), row(2, 400)])
        calls = []

        def describe(data):
            calls.append(data)
            return GOOD

        described = vision.refresh(
            directory, self._read, describe=describe,
            download=lambda url: b"same-picture")
        self.assertEqual(described, 1)  # identical picture described once
        self.assertEqual(len(calls), 1)
        cache = json.loads(
            (directory / "reports" / "thumbnail-vision.json").read_text())
        self.assertEqual(len(cache["entries"]), 1)
        self.assertEqual(cache["games"]["1"]["tags"]["buildings"], ["houses"])
        # Second run: all cache hits, model never called.
        described = vision.refresh(
            directory, self._read,
            describe=lambda data: self.fail("model called on cache hit"),
            download=lambda url: b"same-picture")
        self.assertEqual(described, 0)

    def test_refresh_fail_soft_when_model_down(self):
        directory = self._directory([row(1, 500)])

        def describe(data):
            raise OSError("connection refused")

        described = vision.refresh(
            directory, self._read, describe=describe,
            download=lambda url: b"picture")
        self.assertEqual(described, 0)  # no raise, collection unaffected

    def test_refresh_off_without_env_or_client(self):
        directory = self._directory([row(1, 500)])
        self.assertEqual(vision.refresh(directory, self._read), 0)

    def test_unparseable_reply_cached_and_skipped_same_day(self):
        directory = self._directory([row(1, 500)])
        calls = []

        def bad_describe(data):
            calls.append(data)
            return "not json"

        self.assertEqual(vision.refresh(directory, self._read, describe=bad_describe, download=lambda u: b"bad"), 0)
        self.assertEqual(len(calls), 1)
        # Same day: skipped without calling the model again.
        self.assertEqual(vision.refresh(directory, self._read, describe=bad_describe, download=lambda u: b"bad"), 0)
        self.assertEqual(len(calls), 1)
        # Next day: allowed to retry.
        self.assertEqual(
            vision.refresh(directory, self._read, describe=bad_describe, download=lambda u: b"bad", now="2026-12-16"),
            0,
        )
        self.assertEqual(len(calls), 2)

    def test_placeholder_tags_stripped_and_dynamic_ollama_host(self):
        tags = vision.parse_tags(json.dumps({"text": ["none", "SUMMON"], "setting": ["n/a", "unknown"]}))
        self.assertEqual(tags["text"], ["summon"])
        self.assertEqual(tags["setting"], [])
        self.assertIsNone(vision.parse_tags(json.dumps({"text": ["none", "empty"]})))
        import unittest.mock
        with unittest.mock.patch.dict("os.environ", {"OLLAMA_HOST": "127.0.0.1:12345"}):
            self.assertEqual(vision._ollama_url(), "http://127.0.0.1:12345")


if __name__ == "__main__":
    unittest.main()
