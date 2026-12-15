"""Automatic thumbnail vision for the Collector.

Runs inside the GitHub Actions collect job (never on Kyle's PC): a small
CPU vision model (Ollama qwen2.5vl:3b by default) tags the thumbnails of
the top games plus breakout-watchlist risers with a fixed checklist —
setting, layout, buildings, characters, UI, text — producing clean tags,
not free paragraphs.

Every picture is cached by content hash in
``data/observations/reports/thumbnail-vision.json`` so each thumbnail is
described once, ever; a changed thumbnail gets a new hash and is
re-described. Everything here is fail-soft: a missing model, a timeout or
a bad reply logs a warning and leaves collection untouched, and the next
run catches up on whatever is still uncached.

Opt-in via COLLECTOR_VISION=1 (set by the workflow) so unit tests and
local runs never touch a model unless asked.
"""

import base64
import hashlib
import json
import logging
import os
import time
import urllib.request
from pathlib import Path

VISION_ENV = "COLLECTOR_VISION"
MODEL_ENV = "COLLECTOR_VISION_MODEL"
DEFAULT_MODEL = "qwen2.5vl:3b"
OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
TOP_LIMIT = 25
MAX_PICTURES_PER_RUN = 40
MAX_PICTURES_PER_GAME = 2
TIME_BUDGET_SECONDS = 600
CHECKLIST = ("setting", "layout", "buildings", "characters", "ui", "text")

PROMPT = (
    "You are tagging a Roblox game thumbnail. Answer with ONLY a JSON object "
    "with exactly these keys: " + ", ".join(CHECKLIST) + ". "
    "Each value is a list of at most 4 short lowercase tags (1-3 words each) "
    "describing only what is visible: setting = place/biome, layout = how the "
    "scene is arranged, buildings = structures shown, characters = who/what "
    "is shown, ui = interface elements, text = exact words readable in the "
    "picture. Use an empty list when nothing applies. No prose, no markdown."
)


def _download(url):
    request = urllib.request.Request(url, headers={"User-Agent": "roblox-collector"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return response.read(2_000_001)


def ollama_generate(prompt, model=DEFAULT_MODEL, timeout=180, images=None):
    """One prompt (optionally with pictures) -> raw model text.

    Raises on any failure (caller catches). Shared with video_learning,
    which reuses the same swappable model for frame tags and transcript
    summaries.
    """
    body = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0},
    }
    if images:
        body["images"] = [base64.b64encode(data).decode() for data in images]
    request = urllib.request.Request(
        OLLAMA_URL.rstrip("/") + "/api/generate",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())["response"]


def ollama_describe(image_bytes, model=DEFAULT_MODEL, timeout=180, prompt=PROMPT):
    """One picture -> raw model text. Raises on any failure (caller catches)."""
    return ollama_generate(prompt, model=model, timeout=timeout,
                           images=[image_bytes])


def parse_tags(text, checklist=CHECKLIST):
    """Model reply -> {checklist key: [tags]} or None if unusable."""
    try:
        start, end = text.index("{"), text.rindex("}") + 1
        raw = json.loads(text[start:end])
    except (ValueError, AttributeError):
        return None
    if not isinstance(raw, dict):
        return None
    tags = {}
    for key in checklist:
        values = raw.get(key) or []
        if isinstance(values, str):
            values = [values]
        cleaned = []
        for value in values if isinstance(values, list) else []:
            tag = " ".join(str(value).lower().split())[:40].strip(" .")
            if tag and tag not in cleaned:
                cleaned.append(tag)
        tags[key] = cleaned[:4]
    return tags if any(tags.values()) else None


def select_sample(rows, watchlist_ids=(), top_limit=TOP_LIMIT):
    """Top games by players plus breakout-watchlist risers, deduped."""
    latest = {}
    for row in rows:
        uid = int(row["universe_id"])
        if uid not in latest or row["observed_at_utc"] >= latest[uid]["observed_at_utc"]:
            latest[uid] = row

    def players(row):
        try:
            return int(float(row.get("player_count") or 0))
        except (TypeError, ValueError):
            return 0

    ranked = sorted(latest.values(), key=lambda r: (-players(r), int(r["universe_id"])))
    sample, seen = [], set()
    for row in ranked[:top_limit]:
        sample.append(row)
        seen.add(int(row["universe_id"]))
    for uid in watchlist_ids:
        if uid in latest and uid not in seen:
            sample.append(latest[uid])
            seen.add(uid)
    return sample


def picture_urls(row):
    urls = []
    try:
        urls.extend(json.loads(row.get("thumbnail_urls") or "[]"))
    except (TypeError, ValueError):
        pass
    if not urls and row.get("icon_url"):
        urls.append(row["icon_url"])
    return [u for u in urls if u][:MAX_PICTURES_PER_GAME]


def load_cache(path):
    try:
        cache = json.loads(Path(path).read_text())
        if isinstance(cache, dict) and isinstance(cache.get("entries"), dict):
            cache.setdefault("games", {})
            return cache
    except (OSError, ValueError):
        pass
    return {"schema_version": 1, "entries": {}, "games": {}}


def refresh(directory, read_rows, describe=None, download=None,
            model=None, budget=TIME_BUDGET_SECONDS, now=None):
    """Tag uncached thumbnails for the sample; never raises.

    Returns the number of pictures newly described this run.
    """
    if not os.environ.get(VISION_ENV) and describe is None:
        return 0
    describe = describe or (lambda data: ollama_describe(data, model or DEFAULT_MODEL))
    download = download or _download
    directory = Path(directory)
    reports = directory / "reports"
    cache_path = reports / "thumbnail-vision.json"
    started = time.monotonic()
    described = 0
    try:
        rows = []
        for path in sorted(directory.glob("????-??-??.csv"))[-2:]:
            rows.extend(read_rows(path))
        watchlist_ids = []
        try:
            state = json.loads((reports / "learning-state.json").read_text())
            watchlist_ids = [int(g["universe_id"])
                             for g in state.get("breakout", {}).get("watchlist", [])]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        cache = load_cache(cache_path)
        for row in select_sample(rows, watchlist_ids):
            uid = str(int(row["universe_id"]))
            hashes = []
            for url in picture_urls(row):
                if described >= MAX_PICTURES_PER_RUN:
                    break
                if time.monotonic() - started > budget:
                    logging.warning("Thumbnail vision time budget reached; "
                                    "remaining pictures catch up next run")
                    break
                try:
                    data = download(url)
                except Exception as err:  # noqa: BLE001 - fail-soft
                    logging.warning("Vision thumbnail %s unavailable: %s", url, err)
                    continue
                if not data or len(data) > 2_000_000:
                    continue
                digest = hashlib.sha256(data).hexdigest()
                hashes.append(digest)
                if digest in cache["entries"]:
                    continue
                try:
                    tags = parse_tags(describe(data))
                except Exception as err:  # noqa: BLE001 - fail-soft
                    logging.warning("Thumbnail vision unavailable (%s); "
                                    "collection continues, retry next run", err)
                    return described
                if tags is None:
                    logging.warning("Thumbnail vision reply unusable for %s; skipping", uid)
                    continue
                cache["entries"][digest] = {
                    "tags": tags, "model": model or DEFAULT_MODEL,
                    "first_seen": now or row.get("observed_at_utc", ""),
                }
                described += 1
            if hashes:
                merged = {key: [] for key in CHECKLIST}
                for digest in hashes:
                    entry = cache["entries"].get(digest)
                    if entry:
                        for key in CHECKLIST:
                            for tag in entry["tags"].get(key, []):
                                if tag not in merged[key]:
                                    merged[key].append(tag)
                cache["games"][uid] = {
                    "name": row.get("name", ""), "hashes": hashes, "tags": merged,
                }
        if described or cache_path.exists():
            reports.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(cache, indent=1, sort_keys=True))
        logging.info("Thumbnail vision: %d new pictures described, %d cached total",
                     described, len(cache["entries"]))
    except Exception:  # noqa: BLE001 - vision must never break collection
        logging.exception("Thumbnail vision failed; collection continues")
    return described
