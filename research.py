"""Public Roblox research sampling and weekly comparisons (standard library only).

All Roblox calls here are public, keyless JSON GETs (plus one POST to the
official omni-search API for keyword discovery). Anything Roblox has
withdrawn (such as the social links endpoint) is skipped. Nothing here scrapes HTML, downloads place files,
or uses cookies.
"""
import hashlib
import json
import logging
import re
import struct
import uuid
import zlib
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from statistics import median
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen as _urlopen

# CSV schema version. Rows written by this code carry schema_version "2";
# readers accept version "1" files (the pre-change header) and fill any
# missing new columns with "".
SCHEMA_VERSION = 2
BADGES_URL = "https://badges.roblox.com/v1/universes/{id}/badges"
GAMEPASSES_URL = "https://apis.roblox.com/game-passes/v1/universes/{id}/game-passes"
MEDIA_URL = "https://games.roblox.com/v1/games/{id}/media"
OMNI_SEARCH_URL = "https://apis.roblox.com/search-api/omni-search"
# Weekly sampled enrichment is capped so it cannot 429 the whole run.
ENRICHMENT_SAMPLE_LIMIT = 25
BADGE_PAGE_LIMIT = 100
BADGE_TOTAL_LIMIT = 300
THUMBNAIL_MAX_BYTES = 2_000_000

FEATURES = {
    "co-op": r"\b(?:co-?op|cooperative|team up)\b",
    "trading": r"\b(?:trade|trading)\b",
    "collecting": r"\bcollect(?:ing|ion|ibles)?\b",
    "building": r"\bbuild(?:ing)?\b",
    "upgrades": r"\bupgrad(?:e|es|ing)\b",
    "boss fights": r"\bboss(?:es| fights?)?\b",
    "checkpoints": r"\bcheckpoints?\b",
    "rounds": r"\brounds?\b",
    "limited-time events": r"\b(?:limited[- ]time|seasonal event)\b",
}
NEW_FIELDS = (
    "created_utc", "updated_utc", "subgenre", "visits", "favorites", "upvotes", "downvotes",
    "creator_type", "creator_id", "max_players", "advertised_features", "icon_url",
    "thumbnail_urls", "chart_positions", "changes_observed",
    # Item 1: fields the /v1/games API already returns but were discarded.
    "root_place_id", "price", "creator_name", "creator_verified",
    # Item 2: derived rates, computed from already-stored fields.
    "like_ratio", "visits_per_day", "favorites_per_day", "days_since_update",
    # Items 5-7: weekly sampled enrichment (badges, gamepasses, social/media).
    "badge_count", "top_badges", "gamepass_count", "gamepass_min_price",
    "gamepass_max_price", "gamepass_names", "social_links", "has_video",
    # Item 8: creator size.
    "creator_member_count", "creator_age_days",
    # Item 10: quality cohort ("new" / "established" / "low_rated" / "abandoned").
    "quality_cohort",
    # Item 14: stdlib-only thumbnail analysis (see analyze_thumbnails).
    "thumbnail_colors", "thumbnail_brightness", "thumbnail_dominant_color",
    # Item 13: schema version carried on every row.
    "schema_version",
)


RATE_LIMIT_HEADERS = ("Retry-After", "x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset")


class RateLimited(Exception):
    def __init__(self, endpoint, wait_seconds):
        super().__init__(f"{endpoint} returned HTTP 429. Wait at least {wait_seconds:.0f}s.")
        self.wait_seconds = wait_seconds


def retry_delay(error, attempt):
    delay = 2 ** (attempt + 1)
    header = (error.headers or {}).get("Retry-After") if isinstance(error, HTTPError) else None
    if header:
        try:
            seconds = int(header) if header.isdigit() else (
                parsedate_to_datetime(header) - datetime.now(timezone.utc)
            ).total_seconds()
            delay = max(delay, seconds)
        except (ValueError, TypeError, OverflowError):
            pass
    return delay


def rate_limit(endpoint, error, attempt=0):
    response = error.headers or {}
    headers = {k: response[k] for k in RATE_LIMIT_HEADERS if k in response}
    logging.warning("Roblox rate limit at %s. Headers: %s", endpoint, headers)
    reset = headers.get("x-ratelimit-reset", "")
    wait = max(retry_delay(error, attempt), int(reset) if reset.isdigit() else 0)
    if "Retry-After" not in headers and not reset.isdigit():
        wait = max(wait, 900)
    return RateLimited(endpoint, wait)


def moment(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def feature_tags(name, description):
    words = f"{name or ''} {description or ''}".casefold()
    return "|".join(tag for tag, pattern in FEATURES.items() if re.search(pattern, words))


def metadata(game):
    creator = game.get("creator") or {}
    return {
        "created_utc": game.get("created"), "updated_utc": game.get("updated"),
        "subgenre": game.get("genre_l2"), "visits": game.get("visits"),
        "favorites": game.get("favoritedCount"), "max_players": game.get("maxPlayers"),
        "creator_type": creator.get("type"), "creator_id": creator.get("id"),
        "advertised_features": feature_tags(game.get("name"), game.get("description")),
        # Item 1: keep what /v1/games already returns. root_place_id is the
        # key to the servers/media endpoints; price and creator identity are
        # free quality/trust signals.
        "root_place_id": game.get("rootPlaceId"),
        "price": game.get("price"),
        "creator_name": creator.get("name"),
        "creator_verified": creator.get("hasVerifiedBadge"),
    }


def _to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def derived_rates(game, now=None):
    """Item 2: rates computed from already-stored fields; no new endpoint.

    Returns floats/ints or None when the inputs are missing or the
    denominator is zero. ``now`` defaults to the game's updated time's
    date context — callers should pass the observation time.
    """
    now = now or datetime.now(timezone.utc)
    up, down = _to_int(game.get("upvotes")), _to_int(game.get("downvotes"))
    like_ratio = None
    if up is not None and down is not None and up + down > 0:
        like_ratio = round(up / (up + down), 4)
    age_days = None
    created = game.get("created_utc")
    if created:
        try:
            age_days = max(0, (now - moment(created)).days)
        except (TypeError, ValueError):
            age_days = None
    visits, favorites = _to_int(game.get("visits")), _to_int(game.get("favorites"))
    visits_per_day = favorites_per_day = None
    if age_days is not None and age_days > 0:
        if visits is not None:
            visits_per_day = round(visits / age_days, 2)
        if favorites is not None:
            favorites_per_day = round(favorites / age_days, 2)
    days_since_update = None
    updated = game.get("updated_utc")
    if updated:
        try:
            days_since_update = max(0, (now - moment(updated)).days)
        except (TypeError, ValueError):
            days_since_update = None
    return {
        "like_ratio": like_ratio, "visits_per_day": visits_per_day,
        "favorites_per_day": favorites_per_day, "days_since_update": days_since_update,
    }


def quality_cohort(game, now=None):
    """Item 10: which cohort a game belongs in.

    "abandoned" — 0 players and no update in over a year (excluded from
    learning). "new" means created within 30 days. "low_rated" — like-ratio
    below 0.5; otherwise "established". Missing data never yields
    "abandoned": a game is only abandoned on positive evidence.
    """
    now = now or datetime.now(timezone.utc)
    rates = derived_rates(game, now)
    count = _to_int(game.get("player_count"))
    created = game.get("created_utc")
    age_days = None
    if created:
        try:
            age_days = (now - moment(created)).days
        except (TypeError, ValueError):
            age_days = None
    if count == 0 and rates["days_since_update"] is not None and rates["days_since_update"] > 365:
        return "abandoned"
    if age_days is not None and age_days <= 30:
        return "new"
    if rates["like_ratio"] is not None and rates["like_ratio"] < 0.5:
        return "low_rated"
    return "established"


def optional_rows(get, url, *, missing=(), **params):
    try:
        rows = get(url, **params)["data"]
        if not isinstance(rows, list):
            raise ValueError("missing data list")
        return rows
    except (URLError, TimeoutError, KeyError, TypeError, ValueError, RuntimeError) as err:
        logging.warning("Optional source %s unavailable: %s", url, err)
        return missing


def creator_games(details, run_id, get):
    creators = {(g["creator_type"], g["creator_id"]) for g in details.values()
                if g.get("creator_type") in {"Group", "User"} and g.get("creator_id")}
    # Rotate the sampled creators so large portfolios cannot monopolize discovery.
    ordered = sorted(creators, key=lambda c: hashlib.sha256(f"{run_id}/{c}".encode()).digest())
    sources = {}
    for kind, uid in ordered[:6]:
        route = f"groups/{uid}/gamesV2" if kind == "Group" else f"users/{uid}/games"
        # Item 12: follow the cursor instead of taking only the first 50
        # games; cap at 200 per creator (4 pages) so a huge portfolio
        # cannot stall the run.
        cursor, seen = "", 0
        while seen < 200:
            params = {"accessFilter": "Public", "sortOrder": "Desc", "limit": 50}
            if cursor:
                params["cursor"] = cursor
            try:
                payload = get("https://games.roblox.com/v2/" + route, **params)
            except RateLimited:
                raise
            except Exception as err:  # noqa: BLE001 - optional source, never fatal
                logging.warning("Optional creator catalog %s unavailable: %s", route, err)
                break
            rows = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(rows, list):
                break
            for row in rows:
                if type(row.get("id")) is int and row["id"] > 0:
                    sources.setdefault(row["id"], f"{kind.lower()}-catalog/{uid}")
            seen += len(rows)
            cursor = payload.get("nextPageCursor") or ""
            if not cursor or not rows:
                break
    return sources


def enrich_creators(details, get, sample_ids=None, now=None):
    """Item 8: creator size for the sampled creators (optional, non-fatal).

    Group creators get memberCount; user creators get account age in days
    (from ``created``) plus their verified flag. Only the first 6 distinct
    creators of the sampled top games are queried, in player-count order,
    so the creators of the biggest sampled games are covered first —
    not the first 6 creators alphabetically.
    """
    reference_now = now or datetime.now(timezone.utc)
    if sample_ids is None:
        sample_ids = top_sample_ids(details)
    creators = {}
    for game_uid in sample_ids:
        game = details.get(game_uid)
        if game is None:
            continue
        kind, creator_id = game.get("creator_type"), game.get("creator_id")
        if kind in {"Group", "User"} and creator_id:
            creators.setdefault((kind, creator_id), game)
        if len(creators) >= 6:
            break
    for (kind, creator_id), _game in creators.items():
        url = (f"https://groups.roblox.com/v1/groups/{creator_id}" if kind == "Group"
               else f"https://users.roblox.com/v1/users/{creator_id}")
        # These endpoints return a single object, not a "data" list.
        try:
            info = get(url)
        except RateLimited:
            raise
        except Exception as err:  # noqa: BLE001 - optional source, never fatal
            logging.warning("Optional creator info %s unavailable: %s", url, err)
            continue
        if not isinstance(info, dict):
            continue
        for game in details.values():
            if game.get("creator_type") == kind and game.get("creator_id") == creator_id:
                if kind == "Group":
                    game["creator_member_count"] = info.get("memberCount")
                else:
                    created = info.get("created")
                    if created:
                        try:
                            game["creator_age_days"] = max(0, (reference_now - moment(created)).days)
                        except (TypeError, ValueError):
                            pass
                    if info.get("hasVerifiedBadge") is not None:
                        game["creator_verified"] = info.get("hasVerifiedBadge")


def _collect_universe_ids(payload):
    """Recursively collect integer universeId/id values from a JSON payload."""
    found = []
    if isinstance(payload, dict):
        for key, value in payload.items():
            if key in {"universeId", "universe_id"} and type(value) is int and value > 0:
                found.append(value)
            else:
                found.extend(_collect_universe_ids(value))
    elif isinstance(payload, list):
        for value in payload:
            found.extend(_collect_universe_ids(value))
    return found


def _get_json(url, **params):
    """GET a JSON endpoint with the standard library; used by omni-search."""
    full_url = url + ("?" + urlencode(params) if params else "")
    request = Request(
        full_url,
        headers={"Accept": "application/json", "User-Agent": "RobloxPopularityResearch/1.0"},
        method="GET",
    )
    try:
        with _urlopen(request, timeout=25) as response:
            return json.load(response)
    except HTTPError as error:
        if error.code == 429:
            raise rate_limit(url, error) from error
        raise


def _post_json(url, payload):
    """POST a JSON body with the standard library (kept for compatibility)."""
    request = Request(
        url, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json",
                 "User-Agent": "RobloxPopularityResearch/1.0"}, method="POST")
    try:
        with _urlopen(request, timeout=25) as response:
            return json.load(response)
    except HTTPError as error:
        if error.code == 429:
            raise rate_limit(url, error) from error
        raise


def keyword_search(keywords, post=None, limit=10, get=None):
    """Item 12: a second, keyword discovery source for under-served genres.

    Uses the official omni-search API that powers roblox.com/search
    (GET ``apis.roblox.com/search-api/omni-search`` with ``searchQuery``,
    ``sessionId`` and ``pageType=all``). The old POST form returns HTTP 404
    and the old ``games.roblox.com/v1/games/list`` keyword endpoint was
    retired. One GET per keyword, sampled and optional: any failure only
    logs a warning and returns what was found so far. Universe ids are
    extracted recursively, so the result is robust to the exact response
    shape. Returns {universe_id: "keyword/<keyword>"}.
    """
    fetch_get = get or _get_json
    sources = {}
    for keyword in keywords:
        try:
            if post is not None and get is None:
                payload = post(OMNI_SEARCH_URL, {"searchQuery": keyword, "searchType": "Games"})
            else:
                payload = fetch_get(
                    OMNI_SEARCH_URL,
                    searchQuery=keyword,
                    sessionId=str(uuid.uuid4()),
                    pageType="all",
                )
        except RateLimited:
            raise
        except Exception as err:  # noqa: BLE001 - optional source, never fatal
            logging.warning("Optional keyword search %r unavailable: %s", keyword, err)
            continue
        seen_in_response = list(dict.fromkeys(_collect_universe_ids(payload)))
        for uid in seen_in_response[:limit]:
            sources.setdefault(uid, f"keyword/{keyword}")
    return sources


def player_band(count):
    return 0 if not count else len(str(count))


def age_band(created, when):
    if not created:
        return None
    age = (when - moment(created)).days
    return 0 if age <= 30 else 1 if age <= 365 else 2


def broaden(tracked, details, sources, now):
    buckets = defaultdict(list)
    for uid, (source, rank) in sources.items():
        game = details.get(uid, {})
        count, genre = game.get("player_count"), game.get("genre")
        if count is None or not genre:
            continue
        is_new = age_band(game.get("created_utc"), now) == 0
        bucket = (genre, "recent" if is_new else "size", player_band(count))
        buckets[bucket].append((uid, source, rank))
    for (_, age, band), entries in sorted(buckets.items()):
        # Select a stable sample from each available stratum, including games at zero.
        entries.sort(key=lambda e: hashlib.sha256(str(e[0]).encode()).digest())
        for uid, source, rank in entries[:2]:
            game = details[uid]
            tracked.setdefault(uid, {
                "selection_group": "recently-created" if age == "recent" else f"comparison-band-{band}",
                "selection_chart": source, "selection_rank": rank,
                "selected_at_utc": game["observed_at_utc"], "selection_genre": game["genre"],
                "selection_player_count": game["player_count"],
            })


def enrich(tracked, details, get):
    ids = sorted(tracked.keys() & details.keys())
    for start in range(0, len(ids), 50):
        batch = ",".join(map(str, ids[start:start+50]))
        for row in optional_rows(get, "https://games.roblox.com/v1/games/votes", universeIds=batch):
            if row.get("id") in details:
                details[row["id"]].update(upvotes=row.get("upVotes"), downvotes=row.get("downVotes"))
        for row in optional_rows(get, "https://thumbnails.roblox.com/v1/games/icons",
                                 universeIds=batch, size="150x150", format="Png", isCircular="false"):
            if row.get("targetId") in details and row.get("state") == "Completed":
                details[row["targetId"]]["icon_url"] = row.get("imageUrl")

        for row in optional_rows(get, "https://thumbnails.roblox.com/v1/games/multiget/thumbnails",
                                 universeIds=batch, countPerUniverse=3, size="768x432",
                                 format="Png", isCircular="false"):
            thumbnails = row.get("thumbnails")
            if row.get("universeId") in details and isinstance(thumbnails, list):
                completed = [t["imageUrl"] for t in thumbnails
                             if t.get("state") == "Completed" and t.get("imageUrl")]
                if completed:
                    details[row["universeId"]]["thumbnail_urls"] = json.dumps(
                        completed, separators=(",", ":"))


def top_sample_ids(details, limit=ENRICHMENT_SAMPLE_LIMIT):
    """Top ``limit`` games by player count — the sampled enrichment cohort."""
    ranked = sorted(details.items(),
                    key=lambda item: (-(item[1].get("player_count") or 0), item[0]))
    return [uid for uid, _game in ranked[:limit]]


def enrich_badges(details, get, sample_ids=None):
    """Item 5: badges, weekly and sampled (optional, non-fatal).

    Badge names are a direct readout of a game's progression/goals
    ("Reach Level 50"). Follows the cursor up to BADGE_TOTAL_LIMIT
    badges per game. Stores badge_count and top_badges (top 5 by
    awardedCount, as a JSON list of names).
    """
    for uid in top_sample_ids(details) if sample_ids is None else sample_ids:
        game = details.get(uid)
        if game is None:
            continue
        badges, cursor = [], ""
        try:
            while len(badges) < BADGE_TOTAL_LIMIT:
                params = {"limit": BADGE_PAGE_LIMIT}
                if cursor:
                    params["cursor"] = cursor
                payload = get(BADGES_URL.format(id=uid), **params)
                rows = payload.get("data") if isinstance(payload, dict) else None
                if not isinstance(rows, list):
                    raise ValueError("Invalid badges response")
                badges.extend(rows)
                cursor = payload.get("nextPageCursor") or ""
                if not cursor or not rows:
                    break
        except RateLimited:
            raise
        except Exception as err:  # noqa: BLE001 - optional source, never fatal
            logging.warning("Optional badges for universe %s unavailable: %s", uid, err)
            continue
        game["badge_count"] = len(badges)
        ranked = sorted(badges, key=lambda b: -(b.get("awardedCount") or 0))[:5]
        game["top_badges"] = json.dumps(
            [b.get("name") for b in ranked if b.get("name")], separators=(",", ":"))


def enrich_gamepasses(details, get, sample_ids=None):
    """Item 6: gamepasses / monetisation, weekly and sampled.

    Uses the current endpoint
    ``apis.roblox.com/game-passes/v1/universes/{id}/game-passes`` — the
    old ``games.roblox.com/v1/games/{id}/game-passes`` endpoint was
    deprecated 31 Aug 2025 and must not be used. The live endpoint
    returns ``{"gamePasses": [...], "nextPageToken": ...}`` — there is
    no ``"data"`` key (``"data"`` is kept only as a fallback). Stores
    gamepass_count, cheapest/most-expensive Robux price, and pass names
    (JSON list).
    """
    for uid in top_sample_ids(details) if sample_ids is None else sample_ids:
        game = details.get(uid)
        if game is None:
            continue
        passes, token = [], ""
        try:
            while len(passes) < 200:
                params = {"passView": "Full"}
                if token:
                    params["pageToken"] = token
                payload = get(GAMEPASSES_URL.format(id=uid), **params)
                rows = payload.get("gamePasses") if isinstance(payload, dict) else None
                if rows is None:
                    rows = payload.get("data") if isinstance(payload, dict) else None
                if not isinstance(rows, list):
                    raise ValueError("Invalid passes response")
                passes.extend(rows)
                token = payload.get("nextPageToken") or ""
                if not token or not rows:
                    break
        except RateLimited:
            raise
        except Exception as err:  # noqa: BLE001 - optional source, never fatal
            logging.warning("Optional gamepasses for universe %s unavailable: %s", uid, err)
            continue
        prices = [p.get("price") for p in passes
                  if isinstance(p.get("price"), (int, float)) and p["price"] >= 0]
        game["gamepass_count"] = len(passes)
        game["gamepass_min_price"] = min(prices) if prices else None
        game["gamepass_max_price"] = max(prices) if prices else None
        game["gamepass_names"] = json.dumps(
            [p.get("name") for p in passes if p.get("name")][:20], separators=(",", ":"))


def enrich_media(details, get, sample_ids=None):
    """Keep legacy social_links columns but skip the retired endpoint."""
    for uid in top_sample_ids(details) if sample_ids is None else sample_ids:
        if uid not in details:
            continue
        rows = optional_rows(get, MEDIA_URL.format(id=uid), missing=None)
        if rows is not None:
            details[uid]["has_video"] = any(
                row.get("assetType") == "Video" or row.get("videoHash")
                for row in rows if isinstance(row, dict))


def _png_pixels(data):
    """Stdlib-only PNG pixel sampler. Returns (width, height, [rgb, ...]).

    Handles colour types 0 (greyscale), 2 (RGB), 3 (palette) and 6
    (RGBA), 8-bit depth only, with PNG unfiltering. Returns None for
    unsupported PNGs and for JPEGs (dimensions are parsed separately).
    Pillow is deliberately not required: the GitHub Actions runner
    runs plain ``python3 collector.py`` with no pip install step.
    """
    if len(data) < 8 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos, width = 8, None
    height, bit_depth, color_type = 0, 0, 0
    palette, idat = None, b""
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        if pos + 12 + length > len(data):
            return None
        chunk = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        if chunk == b"IHDR":
            if len(body) < 13:
                return None
            width, height, bit_depth, color_type, _comp, _filt, interlace = struct.unpack(">IIBBBBB", body[:13])
            if bit_depth != 8 or color_type not in (0, 2, 3, 6) or interlace != 0:
                return None
        elif chunk == b"PLTE":
            palette = [tuple(body[i:i + 3]) for i in range(0, len(body) - 2, 3)]
        elif chunk == b"IDAT":
            idat += body
        elif chunk == b"IEND":
            break
        pos += 12 + length
    if not width or not height or not idat:
        return None
    channels = {0: 1, 2: 3, 3: 1, 6: 4}[color_type]
    stride = width * channels
    expected_size = height * (1 + stride)
    if expected_size > 16_000_000:
        return None
    try:
        decompressor = zlib.decompressobj()
        raw = decompressor.decompress(idat, expected_size + 1)
        if len(raw) > expected_size or not decompressor.eof:
            return None
    except zlib.error:
        return None
    pixels, prev = [], bytearray(stride)
    offset = 0
    for _y in range(height):
        if offset + 1 + stride > len(raw):
            return None
        filter_type, line = raw[offset], bytearray(raw[offset + 1:offset + 1 + stride])
        offset += 1 + stride
        for i, value in enumerate(line):
            left = line[i - channels] if i >= channels else 0
            up, up_left = prev[i], prev[i - channels] if i >= channels else 0
            if filter_type == 1:
                line[i] = (value + left) & 0xFF
            elif filter_type == 2:
                line[i] = (value + up) & 0xFF
            elif filter_type == 3:
                line[i] = (value + (left + up) // 2) & 0xFF
            elif filter_type == 4:
                pred = left + up - up_left
                pa, pb, pc = abs(pred - left), abs(pred - up), abs(pred - up_left)
                line[i] = (value + (left if pa <= pb and pa <= pc else up if pb <= pc else up_left)) & 0xFF
        prev = line
        for x in range(width):
            px = line[x * channels:(x + 1) * channels]
            if color_type == 0:
                pixels.append((px[0], px[0], px[0]))
            elif color_type == 2:
                pixels.append(tuple(px[:3]))
            elif color_type == 3:
                pixels.append(tuple(palette[px[0]]) if palette and px[0] < len(palette) else (0, 0, 0))
            else:
                pixels.append(tuple(px[:3]))
    return width, height, pixels


def _jpeg_dimensions(data):
    """Parse width/height from a JPEG SOF marker; returns None if not a JPEG."""
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return None
    pos = 2
    while pos + 2 <= len(data):
        if data[pos] != 0xFF:
            pos += 1
            continue
        while pos + 1 < len(data) and data[pos + 1] == 0xFF:
            pos += 1
        if pos + 1 >= len(data):
            return None
        marker = data[pos + 1]
        if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
            pos += 2
            continue
        if marker in (0xC0, 0xC1, 0xC2):
            if pos + 9 > len(data):
                return None
            height, width = struct.unpack(">HH", data[pos + 5:pos + 9])
            return width, height
        if pos + 4 > len(data):
            return None
        length = struct.unpack(">H", data[pos + 2:pos + 4])[0]
        if length < 2:
            return None
        pos += 2 + length
    return None


def analyze_image_bytes(data):
    """Item 14: analyse one downloaded thumbnail with the stdlib only.

    Returns {"width", "height", "format", "dominant_color", "colors",
    "brightness"}. PNGs get full pixel sampling (dominant colours +
    brightness). JPEGs get dimensions only — stdlib JPEG decoding is
    not practical, and that limit is stated here rather than faked.
    Text/character detection is not attempted: it needs an OCR/vision
    model, not pixel statistics.
    """
    if not data:
        return None
    png = _png_pixels(data)
    if png is not None:
        width, height, pixels = png
        sampled = pixels[::max(1, len(pixels) // 2000)]
        buckets = defaultdict(int)
        total_luma = 0
        for r, g, b in sampled:
            buckets[(r // 32, g // 32, b // 32)] += 1
            total_luma += 0.299 * r + 0.587 * g + 0.114 * b
        top = sorted(buckets.items(), key=lambda item: -item[1])[:3]
        colors = [f"#{(r * 32 + 16):02x}{(g * 32 + 16):02x}{(b * 32 + 16):02x}"
                  for (r, g, b), _ in top]
        return {"width": width, "height": height, "format": "png",
                "dominant_color": colors[0] if colors else None, "colors": colors,
                "brightness": round(total_luma / max(1, len(sampled)))}
    dims = _jpeg_dimensions(data)
    if dims is not None:
        return {"width": dims[0], "height": dims[1], "format": "jpeg",
                "dominant_color": None, "colors": [], "brightness": None}
    return None


def analyze_thumbnails(details, download=None, sample_ids=None):
    """Item 14: analyse the already-stored icon/thumbnail URLs.

    Downloads at most the icon + 3 thumbnails per sampled game (top 25
    by player count), capped at 2 MB per image, and stores the top
    dominant colours, mean brightness and dominant colour. Optional and
    non-fatal: a failed download leaves the fields blank. ``download``
    is an injectable ``url -> bytes`` callable (tests pass a fake).
    """
    download = download or (lambda url: _urlopen(url, timeout=10).read(THUMBNAIL_MAX_BYTES + 1))
    for uid in top_sample_ids(details) if sample_ids is None else sample_ids:
        game = details.get(uid)
        if game is None:
            continue
        urls = []
        if game.get("icon_url"):
            urls.append(game["icon_url"])
        try:
            urls.extend(json.loads(game.get("thumbnail_urls") or "[]"))
        except (TypeError, ValueError):
            pass
        colors, brightnesses = [], []
        for url in urls[:4]:
            try:
                data = download(url)
            except RateLimited:
                raise
            except HTTPError as err:
                if err.code == 429:
                    raise rate_limit(url, err) from err
                logging.warning("Thumbnail download %s unavailable: %s", url, err)
                continue
            except Exception as err:  # noqa: BLE001 - optional, never fatal
                logging.warning("Thumbnail download %s unavailable: %s", url, err)
                continue
            if len(data) > THUMBNAIL_MAX_BYTES:
                continue
            result = analyze_image_bytes(data)
            if result and result["colors"]:
                colors.extend(result["colors"])
            if result and result["brightness"] is not None:
                brightnesses.append(result["brightness"])
        if colors:
            game["thumbnail_colors"] = json.dumps(colors[:3], separators=(",", ":"))
            game["thumbnail_dominant_color"] = colors[0]
        if brightnesses:
            game["thumbnail_brightness"] = round(sum(brightnesses) / len(brightnesses))


def observed_changes(previous, game):
    if not previous or not game:
        return ""
    changes = []
    for field in ("name", "description", "updated_utc", "icon_url", "thumbnail_urls"):
        if previous.get(field) and game.get(field) and previous[field] != game[field]:
            changes.append(field)
    if previous.get("name") and game.get("name"):
        before = set(feature_tags(previous.get("name"), previous.get("description") or "").split("|")) - {""}
        after = set((game.get("advertised_features") or "").split("|")) - {""}
        changes.extend("advertised +" + tag for tag in sorted(after - before))
        changes.extend("advertised -" + tag for tag in sorted(before - after))
    return "|".join(changes)


def nearest(rows, target, tolerance=timedelta(minutes=90)):
    """Closest row to ``target`` within ``tolerance`` (default 90 minutes).

    Item 9: callers that match across days pass a wider tolerance, or
    use nearest_on_day below, which matches on calendar day instead of
    clock time — the old 90-minute window failed whenever GitHub
    queueing drifted a run's start time.
    """
    if not rows:
        return None
    index = bisect_left(rows, target, key=lambda r: r["_time"])
    row = min(rows[max(index - 1, 0):index + 1], key=lambda r: abs(r["_time"] - target))
    if abs(row["_time"] - target) <= tolerance:
        return row
    return None


def nearest_on_day(rows, target):
    """Item 9: the row on ``target``'s calendar date closest to its time.

    Returns None when the game has no snapshot that day. Matching on
    calendar day is robust to the run-time drift that broke the old
    clock-time matching.
    """
    same_day = [row for row in rows if row["_time"].date() == target.date()]
    if not same_day:
        return None
    return min(same_day, key=lambda row: abs(row["_time"] - target))


def daily_summary(rows, now):
    """Item 9: a derived time-series summary for one universe.

    ``rows`` are that universe's rows (with _time/_count set), ``now``
    is the reference time. Returns playing now, 24 h ago, 7 d ago, and
    the % changes, plus visits/day. Missing points are None rather
    than zero — a missing snapshot is not a zero-player day.
    """
    if not rows:
        return {"playing_now": None, "playing_24h_ago": None, "playing_7d_ago": None,
                "change_24h_pct": None, "change_7d_pct": None, "visits_per_day": None}
    rows = sorted(rows, key=lambda row: row["_time"])
    latest = rows[-1]
    day_ago = nearest_on_day(rows, now - timedelta(days=1))
    week_ago = nearest_on_day(rows, now - timedelta(days=7))

    def pct(later, earlier):
        if later is None or earlier is None or earlier == 0:
            return None
        return round(100 * (later - earlier) / earlier, 1)

    rates = derived_rates(latest, now)
    return {
        "playing_now": latest["_count"],
        "playing_24h_ago": day_ago["_count"] if day_ago else None,
        "playing_7d_ago": week_ago["_count"] if week_ago else None,
        "change_24h_pct": pct(latest["_count"], day_ago["_count"] if day_ago else None),
        "change_7d_pct": pct(latest["_count"], week_ago["_count"] if week_ago else None),
        "visits_per_day": rates["visits_per_day"],
    }


def label(row):
    name = " ".join(row["name"].split()).replace("[", "(").replace("]", ")").replace("|", "/")
    return f"{name} (universe {row['universe_id']})"


# Cross-genre design suggestions (2026-12-11): a suggestion pools the
# related genres in one group, instead of waiting for 3 matched games
# inside a single small genre. Each genre is in at most one group.
# Genres not listed here (Military, Puzzle, Shopping, Utility & Other,
# blank/Unknown) stay solo — pooling them would mix unrelated play.
RELATED_GENRE_GROUPS = (
    ("Action", "Fighting", "FPS", "Shooter"),  # combat
    ("Adventure", "Obby & Platformer", "RPG"),  # exploration / progression
    ("Entertainment", "Party & Casual", "Roleplay & Avatar Sim", "Social"),  # social / roleplay
    ("Simulation", "Sports", "Sports & Racing", "Strategy", "Survival"),  # simulation / strategy
)


def related_genres(genre):
    """The genres pooled with ``genre`` for design suggestions."""
    for group in RELATED_GENRE_GROUPS:
        if genre in group:
            return frozenset(group)
    return frozenset((genre,))


def _window_label(games):
    """'YYYY-MM-DD to YYYY-MM-DD' over the (base, end) pairs, or None."""
    bases = [b["_time"].date() for b, _e in games if b.get("_time")]
    ends = [e["_time"].date() for _b, e in games if e.get("_time")]
    if not bases or not ends:
        return None
    return f"{min(bases).isoformat()} to {max(ends).isoformat()}"


def category_idea(games, source_genres=None, window_label=None):
    """One design suggestion from (base, end) pairs, possibly pooled.

    ``games`` may mix related genres and earlier weeks: a base game is
    only compared with peers from the same 7-day window (same end
    calendar day), with the same age band and player-count band, and
    without the tag. A tag is a candidate only when it has pairs from
    at least 3 distinct base universes (the same game repeated across
    weeks cannot reach the threshold alone), at least 2 distinct peer
    universes, and a positive median growth difference.
    """
    entries = []
    by_stratum = defaultdict(list)
    for base, end in games:
        tags = frozenset(feature_tags(base["name"], base["description"]).split("|")) - {""}
        band = age_band(base.get("created_utc"), base["_time"])
        if band is None or not base["_count"]:
            continue
        p_band = player_band(base["_count"])
        base_day = base["_time"].date() if base.get("_time") else None
        end_day = end["_time"].date() if end.get("_time") else None
        item = (base, end, tags, band, p_band, base_day, end_day)
        entries.append(item)
        by_stratum[(base_day, end_day, band, p_band)].append(item)

    comparisons = defaultdict(list)
    for base, end, tags, band, p_band, base_day, end_day in entries:
        if not tags:
            continue
        peers = [peer for peer in by_stratum[(base_day, end_day, band, p_band)]
                 if peer[0].get("universe_id") != base.get("universe_id")]
        for tag in tags:
            eligible = [peer for peer in peers if tag not in peer[2]]
            if eligible:
                b, e = min(eligible, key=lambda p: (abs(p[0]["_count"] - base["_count"]), p[0]["universe_id"]))[:2]
                diff = 100 * (end["_count"] / base["_count"] - e["_count"] / b["_count"])
                comparisons[tag].append((diff, base, b))
    candidates = []
    for tag, pairs in comparisons.items():
        distinct_bases = {p[1].get("universe_id") for p in pairs}
        distinct_peers = {p[2].get("universe_id") for p in pairs}
        typical = median(p[0] for p in pairs)
        if len(pairs) >= 3 and len(distinct_bases) >= 3 and len(distinct_peers) >= 2 and typical > 0:
            candidates.append((typical, tag, pairs))
    if not candidates:
        return "No design suggestion yet. More matched games or a positive comparison are needed."
    typical, tag, pairs = max(candidates, key=lambda c: (c[0], len(c[2]), c[1]))
    example = min(pairs, key=lambda p: abs(p[0] - typical))
    seen_exceptions = set()
    exceptions = []
    for p in pairs:
        if p[0] <= 0:
            uid = p[1].get("universe_id")
            if uid not in seen_exceptions:
                seen_exceptions.add(uid)
                exceptions.append(label(p[1]))
    distinct_games = len({p[1].get("universe_id") for p in pairs})
    text = (f"Prototype to test: {tag}. Across {distinct_games} distinct games advertising it, median weekly "
            f"growth exceeded matched peers by {typical:.1f} percentage points. Example: "
            f"{label(example[1])} vs. {label(example[2])}. "
            f"Exceptions ({len(exceptions)}): {', '.join(exceptions[:3]) or 'none observed'}.")
    genres = sorted(source_genres) if source_genres else sorted(
        {e.get("genre") or b.get("genre") for b, e in games if e.get("genre") or b.get("genre")})
    window = window_label if window_label is not None else _window_label(games)
    if genres and window:
        text += f" Evidence across {', '.join(genres)}, {window}."
    return text


def peer_context(history, row, later):
    age = age_band(row.get("created_utc"), row["_time"])
    if age is None:
        return ""
    deltas = []
    for uid, records in history.items():
        if uid == row["universe_id"]:
            continue
        start = nearest_on_day(records, row["_time"])
        if (not start or start["genre"] != row["genre"]
                or player_band(start["_count"]) != player_band(row["_count"])
                or age_band(start.get("created_utc"), start["_time"]) != age):
            continue
        end = nearest_on_day(records, later["_time"])
        if end:
            deltas.append(end["_count"] - start["_count"])
    if not deltas:
        return " · no matched peers"
    return f" · median change among {len(deltas)} matched peers: {median(deltas):+,.0f} players"


def weekly_report(directory, now, read_rows):
    history = defaultdict(list)
    cutoff = now.date() - timedelta(days=15)
    for file in sorted(directory.glob("????-??-??.csv")):
        if file.stem < cutoff.isoformat():
            continue
        for row in read_rows(file):
            if row["player_count"] != "":
                row["_time"] = moment(row["observed_at_utc"])
                row["_count"] = int(row["player_count"])
                history[row["universe_id"]].append(row)
    categories = defaultdict(list)
    current_counts = defaultdict(list)
    followups = defaultdict(list)
    followup_limit = 25
    # Item 4: per-chart movement (top-revisited is the retention chart).
    chart_counts = defaultdict(int)
    quality_counts = defaultdict(int)
    for rows in history.values():
        rows.sort(key=lambda r: r["_time"])
    for rows in history.values():
        # Item 9: the "current" snapshot is the latest one within a day,
        # not a row within 90 minutes of ``now`` — a report run an hour
        # late used to see zero games.
        end = rows[-1] if rows and now - rows[-1]["_time"] <= timedelta(days=1) else None
        if not end:
            continue
        genre = end["genre"] or "Unknown genre"
        current_counts[genre].append(end["_count"])
        categories[genre]
        quality_counts[quality_cohort(end, now)] += 1
        try:
            for chart in json.loads(end.get("chart_positions") or "{}"):
                chart_counts[chart] += 1
        except (TypeError, ValueError):
            pass
        # Previous information: one (base, end) pair per end calendar
        # day, not just the latest end — every snapshot day in the
        # window that has a 7-day-earlier match. The last row of a day
        # is that day's end; base matches on calendar day, not clock
        # time, so drifted run times no longer break matching.
        by_day = {}
        for row in rows:
            by_day[row["_time"].date()] = row
        for end_row in by_day.values():
            base = nearest_on_day(rows, end_row["_time"] - timedelta(days=7))
            if base:
                pair_genre = end_row["genre"] or "Unknown genre"
                categories[pair_genre].append((base, end_row))
        # One latest event per game/day; prefer substantive listing changes.
        # Defer expensive peer comparisons until after selecting bounded examples.
        events = {}
        for row in rows:
            changes = row.get("changes_observed")
            if not changes or not now - timedelta(days=14) <= row["_time"] <= now - timedelta(days=7):
                continue
            later = nearest_on_day(rows, row["_time"] + timedelta(days=7))
            if not later:
                continue
            day = row["_time"].date()
            priority = (changes.strip() != "updated_utc", row["_time"])
            if day not in events or priority > events[day][0]:
                events[day] = (priority, row, later)
        followups[genre].extend(events.values())
    lines = ["# Weekly Roblox research", "", f"Updated {now.isoformat(timespec='minutes')}.",
             "Counts are snapshots. Week-over-week comparisons match by calendar day, "
             "not clock time, so drifted run times no longer break matching. "
             "Design suggestions pool related genres and earlier 7-day windows; they use "
             "advertised features, starting player-count bands and game age. "
             "Discovery is a sample. An association does not establish cause.", ""]
    total = sum(len(counts) for counts in current_counts.values())
    lines.extend(["## Coverage", "",
                  f"Games observed: {total}. Quality cohorts — " +
                  ", ".join(f"{cohort}: {quality_counts[cohort]}"
                            for cohort in ("established", "new", "low_rated", "abandoned")
                            if quality_counts[cohort]) + ".",
                  "Games per discovery chart: " +
                  (", ".join(f"{chart}: {chart_counts[chart]}" for chart in sorted(chart_counts))
                   or "none recorded") + ".", ""])
    suggestions = {}
    for genre, games in sorted(categories.items()):
        counts = current_counts.get(genre, [])
        if not counts:
            continue  # pairs only from an earlier genre label; no current games
        # The suggestion pools this genre's related genres; the match
        # count below is this genre's own distinct matched games.
        group = related_genres(genre)
        if group not in suggestions:
            pooled = [pair for name in sorted(group) for pair in categories.get(name, [])]
            suggestions[group] = category_idea(pooled)
        matched_games = len({b.get("universe_id") for b, _e in games})
        lines.extend([f"## {genre}", "", f"Games observed: {len(counts)}. Concurrent player counts "
                      f"range from {min(counts):,} to {max(counts):,}. "
                      f"Games with a week-over-week match: {matched_games}.", "",
                      suggestions[group], ""])
        if followups[genre]:
            # Prefer distinct games and substantive events, then recent examples.
            ordered = sorted(followups[genre], key=lambda event: event[0], reverse=True)
            unique = {}
            for event in ordered:
                unique.setdefault(event[1]["universe_id"], event)
            selected = list(unique.values())[:followup_limit]
            lines.extend(["Observed changes with a seven-day follow-up", "",
                          f"Showing {len(selected)} distinct games out of {len(unique)}; "
                          f"{len(ordered)} game-day events matched. Raw observations retain full history.", ""])
            for _, row, later in selected:
                lines.append(f"- {label(row)} · {row['observed_at_utc']} · {row['changes_observed']} · "
                             f"{row['_count']:,} → {later['_count']:,} concurrent players"
                             + peer_context(history, row, later))
            lines.append("")
    folder = directory / "reports"
    folder.mkdir(exist_ok=True)
    path = folder / f"{now:%G-W%V}.md"
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    tmp.replace(path)
