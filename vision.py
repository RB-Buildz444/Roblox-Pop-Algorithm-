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
from itertools import zip_longest

from learning import replace_text

VISION_ENV = "COLLECTOR_VISION"
MODEL_ENV = "COLLECTOR_VISION_MODEL"
DEFAULT_MODEL = "qwen2.5vl:3b"
OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
TOP_LIMIT = 25
MAX_PICTURES_PER_RUN = 40
MAX_PICTURES_PER_GAME = 2
TIME_BUDGET_SECONDS = 600
CHECKLIST = ("setting", "layout", "buildings", "characters", "ui", "text",
             "art_style", "colors", "terrain", "lighting", "architecture", "environmental_density")
TAG_VERSION = 2

PROMPT = (
    "You are tagging a Roblox game thumbnail. Answer with ONLY a JSON object "
    "with exactly these keys: " + ", ".join(CHECKLIST) + ". "
    "Each value is a list of at most 4 short lowercase tags (1-3 words each) "
    "describing only what is visible: setting = place/biome, layout = how the "
    "scene is arranged, buildings = structures shown, characters = who/what "
    "is shown, ui = interface elements, text = exact words readable in the "
    "picture. art_style = visible rendering style; colors = dominant palette; "
    "terrain = visible ground, water and landforms; lighting = visible light and mood; "
    "architecture = visible structure styles; environmental_density = sparse, moderate, or dense scene features. "
    "Order each list by prominence. Do not infer unseen map features, gameplay or materials. "
    "Use an empty list when not visible. No prose, no markdown."
)


def _download(url):
    request = urllib.request.Request(url, headers={"User-Agent": "roblox-collector"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return response.read(2_000_001)


PLACEHOLDER_TAGS = frozenset({"none", "unknown", "n/a", "na", "empty", "nothing", "null"})


def _ollama_url():
    host = (os.environ.get("OLLAMA_HOST") or OLLAMA_URL).strip()
    if "://" not in host:
        host = "http://" + host
    return host.rstrip("/")


def ollama_generate(prompt, model=DEFAULT_MODEL, timeout=180, images=None, *, schema=None, options=None):
    """One prompt (optionally with pictures) -> raw model text.

    Raises on any failure (caller catches).
    """
    body = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "format": schema or "json",
        "options": {"temperature": 0, **(options or {})},
    }
    if images:
        body["images"] = [base64.b64encode(data).decode() for data in images]
    request = urllib.request.Request(
        _ollama_url() + "/api/generate",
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
            if tag and tag not in PLACEHOLDER_TAGS and tag not in cleaned:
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
    risers = []
    for uid in watchlist_ids:
        if uid in latest and uid not in seen:
            risers.append(latest[uid])
            seen.add(uid)
    return [row for pair in zip_longest(risers, sample) for row in pair if row is not None]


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


def _current_entry(entry):
    return entry is not None and entry.get("tag_version") == TAG_VERSION


def refresh(directory, read_rows, describe=None, download=None,
            model=None, budget=TIME_BUDGET_SECONDS, now=None):
    """Tag uncached thumbnails for the sample; never raises.

    Returns the number of pictures newly described this run.
    """
    if os.environ.get(VISION_ENV) != "1" and describe is None:
        return 0
    model = model or os.environ.get(MODEL_ENV) or DEFAULT_MODEL
    describe = describe or (lambda data: ollama_describe(data, model))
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
            for game in state.get("breakout", {}).get("watchlist", []):
                uid = game.get("uid") or game.get("universe_id")
                if str(uid).isdecimal():
                    watchlist_ids.append(int(uid))
        except (OSError, ValueError, KeyError, TypeError):
            pass
        cache = load_cache(cache_path)
        # Reuse URL hashes within a UTC day, revalidate later in case the
        # content at a stable URL changes. Only retain current sample URLs.
        sample = select_sample(rows, watchlist_ids)
        stamp = str(now or max((r["observed_at_utc"] for r in rows), default=""))
        current_urls = {url for row in sample for url in picture_urls(row)}
        prev_urls = cache.get("urls", {})
        urls = {u: info for u, info in prev_urls.items() if u in current_urls}
        urls_changed = urls != prev_urls
        cache["urls"] = urls
        day_str = stamp[:10]
        prev_failed = cache.get("failed", {})
        failed = {h: d for h, d in prev_failed.items() if d == day_str}
        failed_changed = failed != prev_failed
        cache["failed"] = failed
        stopped = False
        attempts = 0
        for row in sample:
            uid = str(int(row["universe_id"]))
            hashes = []
            for url in picture_urls(row):
                saved = urls.get(url) or {}
                digest = saved.get("hash") if saved.get("day") == day_str else None
                if digest and _current_entry(cache["entries"].get(digest)):
                    hashes.append(digest)
                    continue
                # Keep old observations available while gradually enriching legacy entries.
                if digest in cache["entries"] and digest not in hashes:
                    hashes.append(digest)
                if stopped or attempts >= MAX_PICTURES_PER_RUN:
                    break
                if time.monotonic() - started >= budget:
                    logging.warning("Thumbnail vision time budget reached")
                    stopped = True
                    break
                try:
                    data = download(url)
                except Exception as err:
                    logging.warning("Vision thumbnail unavailable: %s", err)
                    if getattr(err, "code", None) == 429:
                        stopped = True
                        break
                    continue
                if not data or len(data) > 2_000_000:
                    continue
                digest = hashlib.sha256(data).hexdigest()
                if digest in failed:
                    continue
                if not _current_entry(cache["entries"].get(digest)):
                    attempts += 1
                    try:
                        tags = parse_tags(describe(data))
                    except Exception as err:
                        logging.warning("Thumbnail vision unavailable (%s), saving progress", err)
                        stopped = True
                        break
                    if tags is None:
                        failed[digest] = day_str
                        failed_changed = True
                        logging.warning("Thumbnail vision reply could not be parsed for %s; skipping today", digest[:12])
                        continue
                    old = cache["entries"].get(digest, {})
                    cache["entries"][digest] = {
                        "tags": tags, "model": model, "first_seen": old.get("first_seen", stamp),
                        "tag_version": TAG_VERSION, "analyzed_at": stamp,
                    }
                    described += 1
                urls[url] = {"hash": digest, "day": day_str}
                urls_changed = True
                if digest not in hashes:
                    hashes.append(digest)
            if hashes:
                # A bounded refresh must not erase previously analyzed pictures.
                for digest in cache["games"].get(uid, {}).get("hashes", []):
                    if digest in cache["entries"] and digest not in hashes and len(hashes) < MAX_PICTURES_PER_GAME:
                        hashes.append(digest)
                merged = {key: [] for key in CHECKLIST}
                for digest in hashes:
                    for key in CHECKLIST:
                        for tag in cache["entries"][digest]["tags"].get(key, []):
                            if tag not in merged[key]:
                                merged[key].append(tag)
                cache["games"][uid] = {
                    "name": row.get("name", ""), "hashes": hashes, "tags": merged,
                }
            if stopped or attempts >= MAX_PICTURES_PER_RUN:
                break
        if described or urls_changed or failed_changed or not cache_path.exists():
            reports.mkdir(parents=True, exist_ok=True)
            replace_text(cache_path, json.dumps(cache, indent=1, sort_keys=True))
        logging.info("Thumbnail vision: %d new pictures described, %d cached total",
                     described, len(cache["entries"]))
    except Exception:  # noqa: BLE001 - vision must never break collection
        logging.exception("Thumbnail vision failed; collection continues")
    return described
