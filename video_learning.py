"""Video learning for the Collector: learn map patterns from gameplay.

Kyle's "video bot", built as a Collector module (not a new bot, not
world-builder code). Each run picks a small mixed sample — 2 breakout
watchlist games + 1 popular benchmark in the same category where
possible, rotating categories between runs — finds one gameplay and one
review video per game on YouTube that actually has captions, and
learns ideas from the spoken transcript. Frame/vision tagging is ON
HOLD (Kyle, 2026-12-15: 16 evenly-spread frames can miss short
moments and pin the GPU at 99% tagging talking stretches); the frame
code stays dormant behind COLLECTOR_VIDEO_VISION=1. Thumbnail vision
in the main collect job is separate and untouched. The output is a map recipe the world
builder can use (layout, hub/districts, named places, paths, density,
scale, style, landmarks, backdrop, gathering flow, avoid list) with
mechanics notes kept separate for the game builder.

Learning memory (no model retraining): every analysis is saved with the
game's stats and role (breakout vs popular benchmark) at the time.
Patterns extracted from recipes are only trusted once confirmed across
2+ games; their scores move later with whether the source games kept
growing or faded (benchmark patterns act as the proven standard),
decay with age, and absorb Kyle's map feedback (fun / stuck / district
returned to) and tag corrections. Suggested recipes mostly use proven
patterns but deliberately try one new combination slot for variety —
this feeds a universal builder, so the same map every time is a bug.

Fail-soft everywhere, like vision.py: search or captions failing
skips that video/game (a slot with no captioned candidate stays
empty and is reported, never filled with a frame-only video) and
never fails collection. This runs as its own scheduled workflow
(.github/workflows/video-learning.yml), separate from the 3-hourly
collect job. Only derived tags/summaries/recipes, video ids/links,
evidence timestamps and scores are stored — never downloaded videos,
frames or full transcripts.

Opt-in via COLLECTOR_VIDEO=1 (set by its workflow) so tests and local
runs never touch the network unless asked. External tools: yt-dlp
(captions + storyboard sheets; raw timedtext/storyboard URLs return
empty/403 without it) and ffmpeg (cropping storyboard cells). Both are
optional at runtime — missing tools degrade the run, they do not fail
it — but a degraded run is labelled as such in the report and log, and
a video that produced no transcript and no tagged frames is never
cached as done: it retries on a later run (the first live run cached
five empty analyses when yt-dlp was not reachable from the script's
interpreter/PATH, which is also why yt-dlp is invoked via
`sys.executable -m yt_dlp` when the binary is not on PATH). Model:
COLLECTOR_VIDEO_MODEL, else COLLECTOR_VISION_MODEL, else
vision.DEFAULT_MODEL.
"""

import hashlib
import importlib.util
import inspect
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date, datetime, timezone
from email import policy
from email.parser import BytesParser
from pathlib import Path

import vision

VIDEO_ENV = "COLLECTOR_VIDEO"
VISION_ENV = "COLLECTOR_VIDEO_VISION"
MODEL_ENV = "COLLECTOR_VIDEO_MODEL"
# Caption checks per slot before giving up: metadata calls are paced
# and capped so selection stays light (no GPU, small network).
CAPTION_CHECK_LIMIT = 6
CAPTION_CHECK_SLEEP_SECONDS = 2
MAX_BREAKOUT_GAMES = 2
MAX_BENCHMARK_GAMES = 1
MAX_VIDEOS_PER_GAME = 2
FRAMES_PER_VIDEO = 16
MAX_TRANSCRIPT_CHARS = 24000
TIME_BUDGET_SECONDS = 2400
# yt-dlp extraction fallbacks (run #2, 2026-12-15: tools present yet
# 0 transcripts/0 frames and no cause in the log, because subprocess
# stderr was captured and discarded). Default client first, then
# alternate YouTube player clients; verified against yt-dlp
# 2026.12.12 (INNERTUBE_CLIENTS: tv/web_safari/mweb/android/ios;
# android is marked broken and ios PO-token-gated in its own tests,
# so they are not in the chain). Per-attempt timeout drops from the
# old single-client 180s to 60s so the bounded chain stays inside
# the existing time budget; a small sleep separates client retries.
PLAYER_CLIENTS = (None, "tv", "web_safari", "mweb")
YT_DLP_TIMEOUT_SECONDS = 60
CLIENT_FALLBACK_SLEEP_SECONDS = 5
# After an HTTP 429 the next client waits longer: hammering straight
# through the fallback chain is what turns a soft rate limit into a
# hard one (first local run, 2026-12-15: 429 on the default client).
RATE_LIMIT_SLEEP_SECONDS = 20
# Pause between games so transcript/storyboard fetches are spread out.
VIDEO_FETCH_SLEEP_SECONDS = 5
# Local runner sets this to the bgutil PO-token provider's server/
# folder (script mode); unset everywhere else (GitHub manual job).
POT_SERVER_HOME_ENV = "COLLECTOR_POT_SERVER_HOME"
STDERR_TAIL_CHARS = 600
DECAY_HALF_LIFE_DAYS = 30
STATE_NAME = "video-learning.json"
REPORT_NAME = "video-learning.md"
FEEDBACK_NAME = "video-feedback.json"
FRAME_CHECKLIST = ("setting", "layout", "buildings", "characters",
                   "ui", "text", "palette", "landmarks")
FRAME_PROMPT = (
    "You are tagging one sampled frame from a Roblox gameplay video. "
    "Answer with ONLY a JSON object with exactly these keys: "
    + ", ".join(FRAME_CHECKLIST) + ". Each value is a list of at most 4 "
    "short lowercase tags (1-3 words each) describing only what is "
    "visible: setting = place/biome, layout = how the scene/map area is "
    "arranged, buildings = structures shown, characters = who/what is "
    "shown, ui = interface elements, text = exact words readable, "
    "palette = dominant colours/material style, landmarks = distinctive "
    "props or focal points. Ignore facecams and channel overlays. Use "
    "an empty list when nothing applies. No prose, no markdown."
)
TRANSCRIPT_PROMPT = (
    "You are summarising a YouTube transcript about a Roblox game so a "
    "map builder can learn from it. Answer with ONLY a JSON object with "
    "exactly these keys, each a list of at most 6 short lowercase "
    "phrases: places (named areas/districts/landmarks in the game), "
    "layout (how the map is arranged: hub, roads, zones, flow), "
    "praise (what the speaker likes about the world), complaints (what "
    "they dislike: empty, confusing, lag, too big/small), gathering "
    "(where players hang out / meet / return to), mechanics "
    "(gameplay systems, kept separate from the map). Only use what the "
    "transcript says; empty list when nothing applies. No prose."
)
REVIEW_WORDS = ("review", "worth", "should you play", "opinion",
                "honest", "is it good", "explained", "beginner guide",
                "impressions", "better than", "unique", "insane",
                "not what you think", "tier list", "is it worth")
JUNK_WORDS = ("codes", "code", "script", "hack", "executor",
              "free robux", "giveaway")
GAMEPLAY_WORDS = ("gameplay", "playthrough", "full game", "playing",
                  "walkthrough", "no commentary", "first look")
# Deterministic transcript lexicon: always runs (even with no model),
# gives evidence timestamps for world/mechanics terms.
WORLD_TERMS = {
    "hub": ("hub", "lobby", "spawn", "plaza", "town square", "main area"),
    "districts": ("district", "zone", "area", "island", "world", "map"),
    "paths": ("road", "street", "path", "bridge", "sidewalk", "trail"),
    "buildings": ("house", "shop", "store", "building", "tower", "castle",
                  "school", "hospital", "base", "plot", "cafe",
                  "restaurant", "bank", "library", "station"),
    "landmarks": ("fountain", "statue", "mountain", "waterfall", "beach",
                  "forest", "cave", "arena", "park", "market", "harbor",
                  "harbour", "port", "dock", "garden", "lake", "river",
                  "desert", "snow", "volcano", "temple", "dungeon",
                  "stadium", "field", "gym", "mall", "farm", "mine"),
    "gathering": ("everyone hangs out", "hang out", "meet up",
                  "gathering spot", "main spot", "where everyone goes",
                  "afk area", "trading area", "safe zone", "checkpoint"),
    "density": ("crowded", "busy", "empty", "huge", "massive", "small map",
                "big map", "spread out", "compact"),
}
MECHANIC_TERMS = ("collect", "upgrade", "unlock", "trade", "craft",
                  "fight", "race", "quest", "level up", "rebirth",
                  "tycoon", "simulator", "obby", "boss", "pvp", "team")
PRAISE_TERMS = ("love", "amazing", "beautiful", "fun", "addicting",
                "best", "great", "awesome", "detailed", "cozy",
                "easy to navigate", "well designed", "alive", "polished")
COMPLAINT_TERMS = ("boring", "empty", "confusing", "lag", "laggy",
                   "too big", "too small", "hard to find", "lost",
                   "repetitive", "grindy", "pay to win", "broken",
                   "dead", "nothing to do", "too spread out", "cluttered")
RECIPE_FIELDS = ("layout_type", "hub", "districts", "named_places",
                 "road_path_style", "density", "building_scale",
                 "colour_material_style", "landmarks_props", "backdrop",
                 "spawn_gathering_flow", "avoid")


def vision_enabled(environ=None):
    """Frame tagging is on hold unless explicitly switched back on."""
    environ = os.environ if environ is None else environ
    return environ.get(VISION_ENV) == "1"


def model_name():
    return (os.environ.get(MODEL_ENV)
            or os.environ.get(vision.MODEL_ENV)
            or vision.DEFAULT_MODEL)


def clean_game_name(name):
    """Listing name -> searchable core name (drop update tags/emoji)."""
    text = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", name or "")
    text = re.sub(r"[^\w\s'&+-]", " ", text, flags=re.UNICODE)
    text = " ".join(text.split())
    return text[:60].strip()


def _num(value, default=0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- sample

def select_games(learning_state, video_state, today=None):
    """2 breakout + 1 popular benchmark, same category, rotating.

    Breakout order comes from the watchlist when it exists; before the
    first breakout sample lands (or for games the watchlist missed) it
    falls back to eligible pending games ranked by streak/delta/count.
    Categories used last run are penalised so runs rotate instead of
    always studying the biggest category. The benchmark is the most
    played pending game in the first breakout pick's genre (falling
    back to any genre), skipping benchmarks analysed recently so the
    standard rotates too. Every pick records its role.
    """
    pending = learning_state.get("pending") or {}
    watchlist = (learning_state.get("breakout") or {}).get("watchlist") or []
    recent_genres = set((video_state.get("rotation") or {}).get("genres") or [])
    ranked = []
    seen = set()
    for entry in watchlist:
        uid = str(entry.get("uid") or entry.get("universe_id") or "")
        game = pending.get(uid)
        if uid and game and uid not in seen:
            ranked.append((uid, game, _num(entry.get("prediction"))))
            seen.add(uid)
    fallback = [(uid, game, 0.0) for uid, game in pending.items()
                if uid not in seen and 0 < _num(game.get("count")) < 1000]
    fallback.sort(key=lambda item: (-_num(item[1].get("streak")),
                                    -_num(item[1].get("delta")),
                                    -_num(item[1].get("count")), item[0]))
    ranked.extend(fallback)

    def breakout_key(item):
        uid, game, prediction = item
        return (-prediction,
                1 if game.get("genre") in recent_genres else 0,
                -_num(game.get("streak")), -_num(game.get("delta")),
                -_num(game.get("count")), uid)

    ranked.sort(key=breakout_key)
    picks = []
    for uid, game, prediction in ranked[:MAX_BREAKOUT_GAMES]:
        picks.append(_pick(uid, game, "breakout",
                           prediction=round(prediction, 4) or None))
    if picks:
        genre = picks[0]["genre"]
        recent_benchmarks = set(
            (video_state.get("rotation") or {}).get("benchmark_uids") or [])
        pool = [(uid, game) for uid, game in pending.items()
                if uid not in {p["uid"] for p in picks}
                and _num(game.get("count")) >= 1000]
        pool.sort(key=lambda item: (
            0 if item[1].get("genre") == genre else 1,
            1 if item[0] in recent_benchmarks else 0,
            -_num(item[1].get("count")), item[0]))
        if pool:
            uid, game = pool[0]
            picks.append(_pick(uid, game, "popular_benchmark"))
    return picks


def _pick(uid, game, role, prediction=None):
    return {
        "uid": str(uid), "name": game.get("name", ""),
        "genre": game.get("genre") or "Unknown", "role": role,
        "stats": {
            "count": int(_num(game.get("count"))),
            "delta": game.get("delta"), "streak": game.get("streak"),
            "like_ratio": game.get("like_ratio"),
            "tags": game.get("tags") or [],
            "breakout_prediction": prediction,
        },
    }


# ---------------------------------------------------------------- search

def _fetch(url, timeout=25):
    request = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                      "Chrome/120 Safari/537.36",
        "Accept-Language": "en-US", "Cookie": "CONSENT=YES+1"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read(2_500_000).decode("utf-8", "ignore")


def parse_search_results(html):
    """YouTube results page -> candidate video dicts (stdlib only)."""
    marker = "var ytInitialData = "
    start = html.find(marker)
    if start < 0:
        return []
    try:
        data, _ = json.JSONDecoder().raw_decode(html[start + len(marker):])
    except ValueError:
        return []
    found = []

    def text_of(node):
        if not isinstance(node, dict):
            return ""
        if node.get("simpleText"):
            return node["simpleText"]
        return "".join(run.get("text", "") for run in node.get("runs") or [])

    def walk(node):
        if isinstance(node, dict):
            renderer = node.get("videoRenderer")
            if isinstance(renderer, dict) and renderer.get("videoId"):
                badges = [((b.get("metadataBadgeRenderer") or {}).get("label")
                           or "") for b in renderer.get("badges") or []]
                found.append({
                    "video_id": renderer["videoId"],
                    "title": text_of(renderer.get("title")),
                    "duration": text_of(renderer.get("lengthText")),
                    "published": text_of(renderer.get("publishedTimeText")),
                    "views": text_of(renderer.get("viewCountText")),
                    "badges": [b for b in badges if b],
                    "live": bool(renderer.get("badges") and any(
                        "live" in b.lower() for b in badges)),
                })
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(data)
    return found


def duration_seconds(text):
    parts = (text or "").strip().split(":")
    if not parts or not all(p.isdigit() for p in parts):
        return None
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + int(part)
    return seconds


def _age_days(published):
    match = re.search(
        r"(\d+)\s*(hour|day|week|month|year|mo|w|d|y|h)\b",
        (published or "").lower())
    if not match:
        return 3650
    factor = {"hour": 0, "h": 0, "day": 1, "d": 1, "week": 7, "w": 7,
              "month": 30, "mo": 30, "year": 365, "y": 365}
    return int(match.group(1)) * factor[match.group(2)]


def _views(text):
    match = re.search(r"([\d,.]+)\s*([KMB]?)", (text or "").replace(",", ""))
    if not match:
        return 0
    scale = {"": 1, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000}
    return int(float(match.group(1)) * scale[match.group(2)])


def score_video(candidate, game_name, kind):
    """Rank a candidate for the gameplay/review slot; None = reject.

    Rejects shorts, livestreams and unreasonable lengths. Prefers
    titles that name the game and Roblox, the right kind keywords,
    recent uploads, captions badges and some views.
    """
    seconds = duration_seconds(candidate.get("duration"))
    if candidate.get("live") or seconds is None:
        return None
    if seconds < 180 or seconds > 1800:
        return None
    title = (candidate.get("title") or "").lower()
    core = clean_game_name(game_name).lower()
    tokens = [t for t in re.split(r"\W+", core)
              if len(t) > 2 and t not in ("the", "and", "for", "with")]
    named = sum(1 for t in tokens if t in title)
    # Short names must match fully ("Anime" alone is not Anime
    # Genesis); longer names need at least two distinctive tokens.
    if tokens and named < min(len(tokens), 2):
        return None
    if any(re.search(rf"\b{re.escape(w)}\b", title) for w in JUNK_WORDS):
        return None  # codes/script videos teach nothing about the map
    score = named * 3.0
    reasons = []
    if named:
        reasons.append("title names the game")
    if "roblox" in title:
        score += 2
        reasons.append("Roblox in title")
    words = REVIEW_WORDS if kind == "review" else GAMEPLAY_WORDS
    hits = [w for w in words if w in title]
    score += len(hits) * 2.5
    if hits:
        reasons.append(f"{kind} wording: {hits[0]}")
    other = GAMEPLAY_WORDS if kind == "review" else REVIEW_WORDS
    if any(w in title for w in other) and not hits:
        score -= 2
    if kind == "review" and not hits:
        return None  # no opinion/review signal: leave the slot empty
                       # rather than mislabel a second gameplay video
    if any("caption" in b.lower() or b.upper() == "CC"
           for b in candidate.get("badges") or []):
        score += 1.5
        reasons.append("captions badge")
    age = _age_days(candidate.get("published"))
    score += max(0.0, 3.0 - age / 180.0)
    if age <= 365:
        reasons.append(f"published {candidate.get('published')}")
    views = _views(candidate.get("views"))
    score += min(3.0, math.log10(views + 1) / 2)
    if 300 <= seconds <= 1200:
        score += 1
        reasons.append(f"length {candidate.get('duration')}")
    return score, "; ".join(reasons)


def _has_caption_badge(candidate):
    return any("caption" in b.lower() or b.upper() == "CC"
               for b in candidate.get("badges") or [])


def choose_videos(candidates_by_kind, game_name, caption_checker=None,
                  caption_stats=None,
                  check_limit=CAPTION_CHECK_LIMIT):
    """One review + one gameplay video, both with captions.

    Transcript-first (Kyle, 2026-12-15): when a caption_checker is
    given (live runs), candidates are checked for listed captions
    before choosing — CC badge from search counts, otherwise the
    checker asks yt-dlp metadata — and only captioned videos are
    chosen. Review/commentary is picked first. A slot with no
    captioned candidate (within the capped, paced checks) stays
    empty; there is no frame-only fallback while vision is on hold.
    caption_stats, when given, is filled with checked/with_captions
    counts and empty_slots so the report can say how many related
    videos actually have transcripts. Without a checker (unit tests
    with injected search) selection is ungated as before.
    """
    stats = caption_stats if caption_stats is not None else {}
    stats.setdefault("checked", 0)
    stats.setdefault("with_captions", 0)
    stats.setdefault("unknown", 0)
    stats.setdefault("empty_slots", [])
    chosen_by_kind, used = {}, set()
    for kind in ("review", "gameplay"):
        scored = []
        for candidate in candidates_by_kind.get(kind) or []:
            if candidate["video_id"] in used:
                continue
            result = score_video(candidate, game_name, kind)
            if result:
                scored.append((result[0], candidate, result[1]))
        scored.sort(key=lambda item: (-item[0], item[1]["video_id"]))
        picked = None
        checks = 0
        for score, candidate, reason in scored:
            if caption_checker is None:
                picked = (score, candidate, reason)
                break
            if checks >= check_limit:
                break
            checks += 1
            stats["checked"] += 1
            if _has_caption_badge(candidate):
                captioned = True
            else:
                try:
                    captioned = caption_checker(candidate["video_id"])
                except Exception:  # noqa: BLE001 - fail-soft
                    captioned = None
            if captioned:
                stats["with_captions"] += 1
                picked = (score, candidate,
                          reason + "; captions listed")
                break
            if captioned is None:
                stats["unknown"] += 1
        if picked:
            score, candidate, reason = picked
            used.add(candidate["video_id"])
            chosen_by_kind[kind] = {
                **candidate, "kind": kind, "score": round(score, 2),
                "chosen_because": reason,
                "captions_listed": caption_checker is not None,
                "url": "https://www.youtube.com/watch?v="
                       + candidate["video_id"]}
        elif caption_checker is not None:
            stats["empty_slots"].append(kind)
    chosen = [chosen_by_kind[kind] for kind in ("gameplay", "review")
              if kind in chosen_by_kind]
    return chosen[:MAX_VIDEOS_PER_GAME]

def search_videos(game_name, fetch=None):
    """Search both slots; any failure returns what it has (maybe {})."""
    fetch = fetch or _fetch
    core = clean_game_name(game_name)
    results = {}
    queries = {"gameplay": [f'"{core}" Roblox gameplay'],
               "review": [f'"{core}" Roblox review',
                          f'"{core}" Roblox explained worth playing']}
    for kind, searches in queries.items():
        found, seen_ids = [], set()
        for search in searches:
            query = urllib.parse.quote(search)
            # sp=EgIQAQ== filters to videos (no shorts/playlists).
            url = (f"https://www.youtube.com/results?search_query={query}"
                   "&sp=EgIQAQ%253D%253D")
            try:
                for candidate in parse_search_results(fetch(url)):
                    if candidate["video_id"] not in seen_ids:
                        seen_ids.add(candidate["video_id"])
                        found.append(candidate)
            except Exception as err:  # noqa: BLE001 - fail-soft
                logging.warning("Video search failed for %s (%s): %s",
                                core, kind, err)
        results[kind] = found
    return results


# ------------------------------------------------------------- transcript

def _run(command, timeout):
    return subprocess.run(command, capture_output=True, text=True,
                          timeout=timeout, check=False)


def yt_dlp_command(which=shutil.which, executable=None, find_spec=None):
    """How to invoke yt-dlp from this interpreter, or None.

    The first live Actions run installed yt-dlp with bare `pip` and
    the binary was not reachable from the script at runtime, so every
    video degraded silently. Prefer the installed module with the
    very interpreter running this script (`sys.executable -m
    yt_dlp`): the local runner installs yt-dlp's extras (curl-cffi
    impersonation) and the bgutil PO-token plugin into that venv, and
    a stray yt-dlp binary elsewhere on PATH would silently miss both
    (first local run: "no impersonate target is available"). The
    PATH binary is only a fallback when the module is absent.
    """
    find_spec = find_spec or importlib.util.find_spec
    try:
        if find_spec("yt_dlp") is not None:
            return [executable or sys.executable, "-m", "yt_dlp"]
    except (ImportError, ValueError):
        pass
    if which("yt-dlp"):
        return ["yt-dlp"]
    return None


def js_runtime(which=shutil.which):
    """JS runtime yt-dlp can use for YouTube extraction, or None.

    yt-dlp 2026.12.12 enables only deno by default and warns that
    extraction without a JS runtime is deprecated (some formats may
    be missing); node/quickjs/bun work when passed explicitly via
    --js-runtimes. The workflow installs deno; this also lets a
    local run use an existing node instead of degrading silently.
    """
    for name in ("deno", "node", "quickjs", "bun"):
        if which(name):
            return name
    return None


def tool_status(which=shutil.which, executable=None, find_spec=None):
    """External-tool availability for the degraded-run report.

    js_runtime is reported for diagnosis but is not a missing-tool
    degraded trigger on its own: extraction can still succeed
    without it, and an empty run is already labelled degraded.
    """
    return {"yt_dlp": yt_dlp_command(which, executable, find_spec)
            is not None,
            "ffmpeg": bool(which("ffmpeg")),
            "js_runtime": js_runtime(which) is not None}


def _yt_dlp_args(which, client, environ=None):
    """Extra yt-dlp args: JS runtime, PO-token provider, client.

    When the local runner has set up the bgutil PO-token provider
    (script mode) it exports COLLECTOR_POT_SERVER_HOME pointing at
    the provider's server/ folder; pass it through so the plugin
    can mint PO tokens for the clients YouTube gates behind them
    (web_safari/mweb subtitles). Unset = no provider, old behaviour.
    """
    args = []
    runtime = js_runtime(which)
    if runtime:
        args += ["--js-runtimes", runtime]
    environ = os.environ if environ is None else environ
    pot_home = environ.get(POT_SERVER_HOME_ENV)
    if pot_home:
        args += ["--extractor-args",
                 f"youtubepot-bgutilscript:server_home={pot_home}"]
    if client:
        args += ["--extractor-args",
                 f"youtube:player_client={client}"]
    return args


def classify_yt_dlp_failure(text, returncode=None):
    """yt-dlp stderr/exception text -> short failure class.

    Only the class is stored in committed state; the stderr tail
    itself goes to the run log (see _record_fetch_failure), never
    into video-learning.json, so reports stay small and no
    transcript text can leak into them.
    """
    low = (text or "").lower()
    if "tool missing" in low:
        return "tool_missing"
    if "not a bot" in low or "sign in to confirm" in low:
        return "bot_check"
    if "po token" in low or "po_token" in low:
        return "po_token"
    if "http error 429" in low or "too many requests" in low:
        return "http_429"
    if "http error 403" in low or "403: forbidden" in low:
        return "http_403"
    if "no subtitles" in low or "no automatic captions" in low \
            or "subtitles are disabled" in low:
        return "no_captions"
    if "requested format is not available" in low \
            or "no video formats found" in low:
        return "format_unavailable"
    if "private video" in low or "video unavailable" in low \
            or "this video is unavailable" in low:
        return "video_unavailable"
    if "javascript runtime" in low or "js runtime" in low:
        return "js_runtime"
    if "certificate" in low or "ssl" in low:
        return "ssl_error"
    if "timed out" in low or "timeout" in low:
        return "timeout"
    if "urlopen error" in low or "connection" in low \
            or "network" in low or "temporary failure" in low:
        return "network"
    if returncode == 0:
        return "no_output"
    return "unknown"


def _exception_detail(err):
    """Short exception text for failure logs (no command dump)."""
    if isinstance(err, subprocess.TimeoutExpired):
        return f"timed out after {err.timeout}s"
    return f"{type(err).__name__}: {err}"


def _record_fetch_failure(failures, stage, video_id, client,
                          returncode=None, stderr="", detail=""):
    """Log one failed yt-dlp attempt; append its class summary.

    Run #2 gave no cause because stderr was swallowed. Every failed
    attempt now logs returncode, player client, failure class and a
    truncated stderr tail, so the next degraded log names the cause
    (bot check vs 403 vs no captions vs timeout). `failures`, when
    given, collects only {stage, video_id, client, returncode,
    error_class} dicts for the run-status summary.
    """
    text = stderr or detail
    error_class = classify_yt_dlp_failure(text, returncode)
    tail = " ".join((text or "").split())[-STDERR_TAIL_CHARS:]
    logging.warning(
        "yt-dlp %s failed for %s (client=%s, returncode=%s, "
        "class=%s): %s", stage, video_id, client or "default",
        returncode, error_class, tail or "(no stderr)")
    if failures is not None:
        failures.append({
            "stage": stage, "video_id": video_id,
            "client": client or "default",
            "returncode": returncode, "error_class": error_class})
    return error_class


def fetch_transcript(video_id, runner=None, which=shutil.which,
                     command=None, failures=None, sleeper=time.sleep,
                     clients=PLAYER_CLIENTS):
    """Captions via yt-dlp -> [(start_seconds, text)] or [].

    Raw timedtext URLs return empty bodies without a PO token, so
    yt-dlp is the clean route; missing tool/captions degrade to [].
    The transcript itself is never stored — only derived tags and
    evidence timestamps leave this function via analyse_transcript.

    Attempts: default player client, then PLAYER_CLIENTS fallbacks
    (small sleep between clients, stop at first success). English
    first per client; if the speech was not recognised as English,
    the original-language track is tried so the model summary still
    has something to work from. A nonzero return skips the second
    language for that client (a block/error will not change with
    --sub-langs) and moves to the next client. Every failed attempt
    logs its stderr tail and records a failure class.
    """
    runner = runner or _run
    command = command if command is not None else yt_dlp_command(which)
    if not command:
        logging.warning("yt-dlp not available (no binary on PATH and "
                        "no yt_dlp module for %s); transcript skipped",
                        sys.executable)
        _record_fetch_failure(failures, "transcript", video_id, None,
                              detail="yt-dlp tool missing")
        return []
    last_class = None
    with tempfile.TemporaryDirectory() as tmp:
        for index, client in enumerate(clients):
            if index:
                sleeper(RATE_LIMIT_SLEEP_SECONDS
                        if last_class == "http_429"
                        else CLIENT_FALLBACK_SLEEP_SECONDS)
            for lang_index, langs in enumerate(("en.*,en", ".*-orig")):
                stem = f"captions-{index}-{lang_index}"
                try:
                    result = runner(command + _yt_dlp_args(which, client) + [
                        "--no-playlist", "--skip-download",
                        "--write-subs", "--write-auto-subs",
                        "--sub-langs", langs, "--sub-format", "json3",
                        "-o", str(Path(tmp) / f"{stem}.%(ext)s"),
                        f"https://www.youtube.com/watch?v={video_id}"],
                        timeout=YT_DLP_TIMEOUT_SECONDS)
                except Exception as err:  # noqa: BLE001 - fail-soft
                    last_class = _record_fetch_failure(
                        failures, "transcript", video_id, client,
                        detail=_exception_detail(err))
                    break
                files = sorted(Path(tmp).glob(f"{stem}*.json3"))
                if result.returncode == 0 and files:
                    segments = parse_json3(
                        files[0].read_text(errors="ignore"))
                    if segments:
                        return segments
                    last_class = _record_fetch_failure(
                        failures, "transcript", video_id, client,
                        returncode=0,
                        detail="captions file parsed to no segments")
                    continue
                last_class = _record_fetch_failure(
                    failures, "transcript", video_id, client,
                    returncode=result.returncode,
                    stderr=getattr(result, "stderr", "") or "")
                if result.returncode != 0:
                    break
    return []


def check_captions(video_id, runner=None, which=shutil.which,
                   command=None, failures=None):
    """True/False/None: does yt-dlp metadata list captions?

    Flat search results carry no caption info (only an occasional CC
    badge), so selection asks yt-dlp for the video's metadata
    (--dump-single-json, no download) and looks at subtitles /
    automatic_captions. One default-client attempt only, to keep
    selection light; a failed check returns None (unknown), never
    a guessed False, and records its failure class.
    """
    runner = runner or _run
    command = command if command is not None else yt_dlp_command(which)
    if not command:
        _record_fetch_failure(failures, "captions_check", video_id,
                              None, detail="yt-dlp tool missing")
        return None
    try:
        result = runner(command + _yt_dlp_args(which, None) + [
            "--no-playlist", "--skip-download", "--dump-single-json",
            "--no-warnings",
            f"https://www.youtube.com/watch?v={video_id}"],
            timeout=YT_DLP_TIMEOUT_SECONDS)
    except Exception as err:  # noqa: BLE001 - fail-soft
        _record_fetch_failure(failures, "captions_check", video_id,
                              None, detail=_exception_detail(err))
        return None
    if result.returncode != 0:
        _record_fetch_failure(
            failures, "captions_check", video_id, None,
            returncode=result.returncode,
            stderr=getattr(result, "stderr", "") or "")
        return None
    try:
        info = json.loads(getattr(result, "stdout", "") or "")
    except ValueError:
        _record_fetch_failure(failures, "captions_check", video_id,
                              None, returncode=0,
                              detail="metadata JSON did not parse")
        return None
    return bool(info.get("subtitles") or info.get("automatic_captions"))


def parse_json3(text):
    try:
        events = json.loads(text).get("events") or []
    except (ValueError, AttributeError):
        return []
    segments = []
    for event in events:
        words = "".join(seg.get("utf8", "")
                        for seg in event.get("segs") or []).strip()
        if words:
            segments.append((int(event.get("tStartMs", 0)) // 1000, words))
    return segments


def analyse_transcript(segments, generate=None, model=None):
    """Transcript -> derived places/layout/praise/complaints/mechanics.

    Deterministic lexicon matching always runs and records evidence
    timestamps; the model summary (when available) adds named places
    and phrasing the lexicon cannot see. Neither stores transcript text.
    """
    analysis = {"places": [], "layout": [], "praise": [],
                "complaints": [], "gathering": [], "mechanics": [],
                "evidence": {},
                "source": "lexicon" if segments else "none"}
    if not segments:
        return analysis
    full = " ".join(text for _, text in segments).lower()

    def hits(terms):
        found = []
        for term in terms:
            match = re.search(rf"\b{re.escape(term)}\b", full)
            if match:
                found.append(term)
        return found

    def evidence_for(terms):
        stamps = {}
        for start, text in segments:
            lowered = text.lower()
            for term in terms:
                if term not in stamps and re.search(
                        rf"\b{re.escape(term)}\b", lowered):
                    stamps[term] = start
        return stamps

    world_hits = {group: hits(terms) for group, terms in WORLD_TERMS.items()}
    analysis["layout"] = world_hits["hub"] + world_hits["paths"]
    analysis["places"] = world_hits["landmarks"] + world_hits["buildings"]
    analysis["praise"] = hits(PRAISE_TERMS)
    analysis["complaints"] = hits(COMPLAINT_TERMS)
    analysis["gathering"] = world_hits.get("gathering") or []
    analysis["mechanics"] = hits(MECHANIC_TERMS)
    analysis["evidence"] = evidence_for(
        [t for group in world_hits.values() for t in group]
        + analysis["complaints"])
    if generate is not None:
        excerpt = " ".join(text for _, text in segments)
        excerpt = excerpt[:MAX_TRANSCRIPT_CHARS]
        try:
            reply = generate(TRANSCRIPT_PROMPT + "\n\nTranscript:\n" + excerpt,
                             model=model or model_name())
            summary = vision.parse_tags(
                reply, checklist=("places", "layout", "praise",
                                  "complaints", "gathering",
                                  "mechanics"))
        except Exception as err:  # noqa: BLE001 - fail-soft
            logging.warning("Transcript summary unavailable: %s", err)
            summary = None
        if summary:
            analysis["source"] = "lexicon+model"
            for key in ("places", "layout", "praise", "complaints",
                        "gathering", "mechanics"):
                for tag in summary.get(key) or []:
                    if tag not in analysis[key]:
                        analysis[key].append(tag)
                analysis[key] = analysis[key][:10]
    return analysis


# ----------------------------------------------------------------- frames

# yt-dlp storyboard formats: format -> (cell w, cell h, cols, rows).
STORYBOARDS = {"sb0": (320, 180, 3, 3), "sb1": (160, 90, 5, 5),
               "sb2": (80, 45, 10, 10)}
FRAME_INTERVAL_SECONDS = 5


def sample_frame_indices(total, wanted=FRAMES_PER_VIDEO):
    """Evenly spaced frame indices, skipping intro/outro edges."""
    if total <= 0:
        return []
    if total <= wanted:
        return list(range(total))
    low, high = int(total * 0.05), int(total * 0.95)
    step = (high - low) / max(1, wanted - 1)
    return sorted({int(low + step * i) for i in range(wanted)})


def parse_storyboard_mhtml(data):
    """mhtml storyboard download -> [sheet image bytes] in order."""
    try:
        message = BytesParser(policy=policy.default).parsebytes(data)
    except Exception:  # noqa: BLE001 - fail-soft
        return []
    sheets = []
    for part in message.walk():
        if part.get_content_type().startswith("image/"):
            payload = part.get_payload(decode=True)
            if payload:
                sheets.append(payload)
    return sheets


def crop_cell(sheet_bytes, cell, index, runner=None, which=shutil.which):
    """One storyboard cell -> jpeg bytes via ffmpeg, or None."""
    runner = runner or _run
    if not which("ffmpeg"):
        return None
    width, height, cols, rows = cell
    row, col = divmod(index % (cols * rows), cols)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            sheet = Path(tmp) / "sheet.img"
            frame = Path(tmp) / "frame.jpg"
            sheet.write_bytes(sheet_bytes)
            result = runner([
                "ffmpeg", "-v", "error", "-i", str(sheet),
                "-vf", f"crop={width}:{height}:{col * width}:{row * height}",
                "-frames:v", "1", str(frame)], timeout=60)
            if result.returncode != 0 or not frame.exists():
                return None
            return frame.read_bytes()
    except Exception as err:  # noqa: BLE001 - fail-soft
        logging.warning("Frame crop failed: %s", err)
        return None


def fetch_frames(video_id, duration, runner=None, which=shutil.which,
                 wanted=FRAMES_PER_VIDEO, command=None, failures=None,
                 sleeper=time.sleep, clients=PLAYER_CLIENTS):
    """Sampled frames -> [(timestamp_seconds, jpeg_bytes)] or [].

    Uses YouTube storyboard sheets (small, fast) instead of downloading
    the video itself, which is heavily throttled. Missing yt-dlp or
    ffmpeg, or a blocked storyboard, degrades to no frames.

    Attempts mirror fetch_transcript: default player client, then
    PLAYER_CLIENTS fallbacks with a small sleep between clients,
    stopping at the first storyboard that parses. Every failed
    attempt logs its stderr tail and records a failure class.
    """
    runner = runner or _run
    command = command if command is not None else yt_dlp_command(which)
    missing = [name for name, present in
               (("yt-dlp", bool(command)), ("ffmpeg", bool(which("ffmpeg"))))
               if not present]
    if missing:
        logging.warning("%s unavailable; frames skipped",
                        " and ".join(missing))
        _record_fetch_failure(
            failures, "frames", video_id, None,
            detail=f"{' and '.join(missing)} tool missing")
        return []
    sheets, cell = [], None
    with tempfile.TemporaryDirectory() as tmp:
        for index, client in enumerate(clients):
            if sheets:
                break
            if index:
                sleeper(CLIENT_FALLBACK_SLEEP_SECONDS)
            for fmt in ("sb0", "sb1", "sb2"):
                stem = f"sb-{index}-{fmt}"
                try:
                    result = runner(command + _yt_dlp_args(which, client) + [
                        "--no-playlist", "-f", fmt,
                        "-o", str(Path(tmp) / f"{stem}.%(ext)s"),
                        f"https://www.youtube.com/watch?v={video_id}"],
                        timeout=YT_DLP_TIMEOUT_SECONDS)
                except Exception as err:  # noqa: BLE001 - fail-soft
                    _record_fetch_failure(
                        failures, "frames", video_id, client,
                        detail=_exception_detail(err))
                    break
                files = sorted(Path(tmp).glob(f"{stem}.*"))
                if result.returncode == 0 and files:
                    sheets = parse_storyboard_mhtml(files[0].read_bytes())
                    if sheets:
                        cell = STORYBOARDS[fmt]
                        break
                    _record_fetch_failure(
                        failures, "frames", video_id, client,
                        returncode=0,
                        detail="storyboard file parsed to no sheets")
                    continue
                _record_fetch_failure(
                    failures, "frames", video_id, client,
                    returncode=result.returncode,
                    stderr=getattr(result, "stderr", "") or "")
    if not sheets or cell is None:
        return []
    per_sheet = cell[2] * cell[3]
    total = per_sheet * len(sheets)
    if duration:
        total = min(total, max(1, int(duration) // FRAME_INTERVAL_SECONDS))
    frames, seen_hashes = [], set()
    for index in sample_frame_indices(total, wanted):
        sheet = sheets[min(index // per_sheet, len(sheets) - 1)]
        data = crop_cell(sheet, cell, index, runner=runner, which=which)
        if not data:
            continue
        digest = hashlib.sha256(data).hexdigest()
        if digest in seen_hashes:
            continue  # static/menu frame repeated; describe once
        seen_hashes.add(digest)
        frames.append((index * FRAME_INTERVAL_SECONDS, data))
    return frames


def tag_frames(frames, describe=None, model=None, corrections=()):
    """Frames -> [{timestamp, tags}]; model failure stops, keeps prior."""
    describe = describe or (
        lambda data, prompt: vision.ollama_describe(
            data, model=model or model_name(), prompt=prompt))
    prompt = FRAME_PROMPT
    if corrections:
        examples = "; ".join(
            f"not '{c.get('wrong')}', use '{c.get('correct')}'"
            for c in corrections[-5:] if c.get("correct"))
        if examples:
            prompt += f" Past corrections from the owner: {examples}."
    tagged = []
    for timestamp, data in frames:
        try:
            tags = vision.parse_tags(describe(data, prompt),
                                     checklist=FRAME_CHECKLIST)
        except Exception as err:  # noqa: BLE001 - fail-soft
            logging.warning("Frame vision unavailable (%s); "
                            "keeping %d tagged frames", err, len(tagged))
            break
        if tags:
            tagged.append({"timestamp": timestamp, "tags": tags})
    return tagged


# ----------------------------------------------------------------- recipe

def _top_tags(tagged_frames, key, limit=4):
    counter = Counter()
    for frame in tagged_frames:
        for tag in frame["tags"].get(key) or []:
            counter[tag] += 1
    return [tag for tag, _ in counter.most_common(limit)]


def build_recipe(pick, video_analyses, thumbnail_tags=None):
    """Game pick + per-video analyses -> usable map recipe.

    Deterministic aggregation: frame-tag frequency, transcript places/
    praise/complaints, thumbnail tags as a weak extra vote. Mechanics
    stay in their own field for the game builder. Confidence reflects
    how much real evidence (transcript + tagged frames) backed it.
    """
    frames = [f for v in video_analyses for f in v.get("frames") or []]
    transcripts = [v.get("transcript") or {} for v in video_analyses]

    def merged(key, limit=8):
        out = []
        for transcript in transcripts:
            for tag in transcript.get(key) or []:
                if tag not in out:
                    out.append(tag)
        return out[:limit]

    places = merged("places")
    layout_words = merged("layout")
    complaints = merged("complaints")
    setting = _top_tags(frames, "setting")
    layout = _top_tags(frames, "layout")
    buildings = _top_tags(frames, "buildings")
    palette = _top_tags(frames, "palette")
    landmarks = _top_tags(frames, "landmarks")
    if thumbnail_tags:
        for tag in thumbnail_tags.get("setting") or []:
            if tag not in setting:
                setting.append(tag)
        for tag in thumbnail_tags.get("buildings") or []:
            if tag not in buildings:
                buildings.append(tag)
    hub = next((w for w in layout_words
                if w in ("hub", "lobby", "spawn", "plaza", "town square",
                         "main area")), None)
    density = next((w for w in merged("layout", 20) + complaints
                    if w in ("crowded", "busy", "empty", "compact",
                             "spread out")), None)
    evidence = []
    for video in video_analyses:
        stamps = sorted({f["timestamp"] for f in video.get("frames") or []}
                        | set((video.get("transcript") or {})
                              .get("evidence", {}).values()))
        evidence.append({"video_id": video["video_id"],
                         "kind": video.get("kind"),
                         "url": video.get("url"),
                         "timestamps": stamps[:20]})
    def _backed(video):
        if video.get("frames"):
            return True
        transcript = video.get("transcript") or {}
        return any(transcript.get(key) for key in
                   ("places", "layout", "praise", "complaints",
                    "gathering", "mechanics"))

    backed = sum(1 for v in video_analyses if _backed(v))
    recipe = {
        "uid": pick["uid"], "name": pick["name"], "genre": pick["genre"],
        "role": pick["role"],
        "layout_type": layout[:3] or layout_words[:3],
        "hub": hub or (layout[0] if layout else None),
        "districts": setting[:4],
        "named_places": places[:6],
        "road_path_style": [w for w in layout_words
                            if w in ("road", "street", "path", "bridge",
                                     "sidewalk", "trail")][:3],
        "density": density,
        "building_scale": buildings[:3],
        "colour_material_style": palette[:4],
        "landmarks_props": (landmarks + places)[:6],
        "backdrop": setting[0] if setting else None,
        "spawn_gathering_flow": (
            f"spawn at {hub}, gather around "
            f"{places[0] if places else 'the hub'}"
            if hub else (f"gathering: {merged('gathering')[0]}"
                         if merged("gathering") else None)),
        "avoid": complaints[:5],
        "mechanics_notes": merged("mechanics"),
        "praise": merged("praise"),
        "evidence": evidence,
        "confidence": round(backed / max(1, len(video_analyses)), 2)
        if video_analyses else 0.0,
    }
    return recipe


def recipe_patterns(recipe):
    """Recipe -> pattern keys like 'layout_type:central hub'."""
    patterns = []
    for field in RECIPE_FIELDS:
        value = recipe.get(field)
        values = value if isinstance(value, list) else [value]
        for item in values:
            if item:
                patterns.append(f"{field}:{str(item).lower()}")
    return patterns


# ---------------------------------------------------------- learning state

def empty_state():
    return {"schema_version": 1, "videos": {}, "games": {},
            "patterns": {}, "feedback": [], "corrections": [],
            "rotation": {"genres": [], "benchmark_uids": []},
            "suggested_recipes": [], "last_run": None,
            "last_run_status": None}


def load_state(path):
    try:
        state = json.loads(Path(path).read_text())
        if isinstance(state, dict):
            base = empty_state()
            base.update(state)
            return base
    except (OSError, ValueError):
        pass
    return empty_state()


def record_game(state, pick, recipe, today):
    """Save analysis + stats snapshot; register its patterns."""
    uid = pick["uid"]
    game = state["games"].setdefault(uid, {"snapshots": []})
    game.update({"name": pick["name"], "genre": pick["genre"],
                 "role": pick["role"], "recipe": recipe,
                 "analysed_at": today})
    game["snapshots"].append({"date": today, "role": pick["role"],
                              **pick["stats"]})
    game["snapshots"] = game["snapshots"][-12:]
    for pattern in recipe_patterns(recipe):
        entry = state["patterns"].setdefault(pattern, {
            "games": [], "roles": {}, "score": 0.0,
            "first_seen": today, "last_seen": today,
            "last_decay": today})
        if uid not in entry["games"]:
            entry["games"].append(uid)
        entry["roles"][pick["role"]] = entry["roles"].get(
            pick["role"], 0) + 1
        entry["last_seen"] = today
        # A popular benchmark is the proven standard: small baseline
        # credit. Breakout patterns earn their score from later growth.
        if pick["role"] == "popular_benchmark":
            entry["score"] += 0.25
    return game


def confirmed_patterns(state):
    """Patterns seen in 2+ games — the only ones recipes may trust."""
    return {key: entry for key, entry in state["patterns"].items()
            if len(entry.get("games") or []) >= 2}


def decay_scores(state, today):
    """Recency decay: halve pattern scores every half-life."""
    today_date = date.fromisoformat(today)
    for entry in state["patterns"].values():
        last = entry.get("last_decay") or entry.get("last_seen") or today
        days = (today_date - date.fromisoformat(last)).days
        if days > 0:
            entry["score"] *= 0.5 ** (days / DECAY_HALF_LIFE_DAYS)
            entry["last_decay"] = today


def update_scores_from_growth(state, pending, today):
    """Move pattern scores by whether source games grew or faded.

    Compares each analysed game's latest snapshot with its current
    pending count. Benchmark games barely move (they are the standard,
    not the signal), so their patterns get a tenth of the weight.
    Returns how many games were scored.
    """
    scored = 0
    for uid, game in state["games"].items():
        current = pending.get(uid)
        snapshots = game.get("snapshots") or []
        if not current or not snapshots:
            continue
        snapshot = snapshots[-1]
        if snapshot.get("date") == today:
            continue
        start = _num(snapshot.get("count"))
        now = _num(current.get("count"))
        if start <= 0:
            continue
        growth = math.tanh(math.log((now + 1) / (start + 1)))
        weight = 0.1 if game.get("role") == "popular_benchmark" else 1.0
        for pattern in recipe_patterns(game.get("recipe") or {}):
            entry = state["patterns"].get(pattern)
            if entry:
                entry["score"] += growth * weight
        snapshot["scored_on"] = today
        snapshot["scored_count"] = int(now)
        scored += 1
    return scored


def apply_feedback(state, feedback_entries):
    """Kyle's map feedback + tag corrections, consumed idempotently.

    Feedback entry: {id, patterns: [...], rating: -1..1, fun, stuck,
    district_returned}. Correction entry: {id, video_id, field,
    wrong, correct} — applied to the cached analysis and kept as an
    example for future vision prompts.
    """
    applied = 0
    known = ({entry.get("id") for entry in state["feedback"]}
             | {entry.get("id") for entry in state["corrections"]})
    for entry in feedback_entries or []:
        entry_id = entry.get("id")
        if not entry_id or entry_id in known:
            continue
        if entry.get("correct") and entry.get("video_id"):
            state["corrections"].append({
                "id": entry_id, "video_id": entry["video_id"],
                "field": entry.get("field"), "wrong": entry.get("wrong"),
                "correct": entry["correct"]})
            cached = state["videos"].get(entry["video_id"]) or {}
            for frame in cached.get("frames") or []:
                tags = frame["tags"].get(entry.get("field")) or []
                frame["tags"][entry.get("field")] = [
                    entry["correct"] if tag == entry.get("wrong") else tag
                    for tag in tags]
        else:
            rating = max(-1.0, min(1.0, _num(entry.get("rating"))))
            for pattern in entry.get("patterns") or []:
                record = state["patterns"].get(pattern)
                if record:
                    record["score"] += rating
            state["feedback"].append({
                "id": entry_id, "rating": rating,
                "fun": entry.get("fun"), "stuck": entry.get("stuck"),
                "district_returned": entry.get("district_returned"),
                "patterns": entry.get("patterns") or []})
        known.add(entry_id)
        applied += 1
    return applied


def suggest_recipes(state, today, count=3):
    """Proven patterns anchored on one real game + exploration slot.

    Coherence guard (2026-12-15): suggestions used to mix the top
    pattern per field across unrelated games (indoor + desert +
    snowman). Now each suggestion anchors on one studied game and
    only uses confirmed (2+ games) patterns that game actually had,
    so every field was co-seen in one place. The exploration slot
    may add one unconfirmed pattern, but only from another game in
    the same category as the anchor, clearly labelled; with no
    same-category candidate the slot stays empty rather than
    inventing an incoherent mix. Deterministic rotation by date.
    """
    confirmed = confirmed_patterns(state)
    games = [(uid, game) for uid, game in sorted(state["games"].items())
             if game.get("recipe")]
    if not games or not confirmed:
        return []
    seed = date.fromisoformat(today).toordinal()
    suggestions = []
    for slot in range(count):
        anchor_uid, anchor = games[(seed + slot) % len(games)]
        recipe = {"generated_on": today, "exploration": None,
                  "anchor_game": anchor.get("name"),
                  "anchor_genre": anchor.get("genre")}
        for pattern in recipe_patterns(anchor["recipe"]):
            if pattern in confirmed:
                field, _, value = pattern.partition(":")
                recipe.setdefault(field, value)
        candidates = []
        for uid, game in games:
            if uid == anchor_uid or game.get("genre") != anchor.get("genre"):
                continue
            for pattern in recipe_patterns(game["recipe"]):
                if pattern not in confirmed:
                    candidates.append(pattern)
        candidates = sorted(set(candidates))
        if candidates:
            pattern = candidates[(seed + slot) % len(candidates)]
            field, _, value = pattern.partition(":")
            recipe["exploration"] = pattern
            recipe[field] = value
        suggestions.append(recipe)
    return suggestions

# ---------------------------------------------------------------- refresh

def analysis_is_empty(analysis):
    """True when an analysis carries no evidence at all.

    No transcript (source "none"/missing) and no tagged frames means
    the run learned nothing from this video — usually a missing tool
    or a blocked fetch, not a property of the video. Such analyses
    must never be cached as done; they retry on a later run. A real
    transcript that simply matched no lexicon terms (source
    "lexicon") is evidence and stays cached.
    """
    transcript = (analysis or {}).get("transcript") or {}
    return (transcript.get("source") in (None, "none")
            and not (analysis or {}).get("frames"))


def analyse_video(video, state, fetch_transcript_fn=None,
                  fetch_frames_fn=None, generate=None, describe=None,
                  model=None, budget_deadline=None, vision=None):
    """One chosen video -> analysis dict (never raises).

    Cache hit by video id returns the stored analysis untouched, so a
    video with real evidence is processed once, ever. An empty cached
    analysis (e.g. the five poisoned entries from the first live run,
    when yt-dlp was unreachable) is invalidated and re-analysed, and a
    fresh empty result is not stored, so it retries next run instead
    of being remembered as done.
    """
    if vision is None:
        # Injected describe (tests) implies vision; live runs need
        # COLLECTOR_VIDEO_VISION=1 — frame tagging is on hold.
        vision = describe is not None or vision_enabled()
    cached = state["videos"].get(video["video_id"])
    cached_frames = []
    if cached and not analysis_is_empty(cached):
        transcript_source = (cached.get("transcript") or {}).get("source")
        if transcript_source not in (None, "none"):
            return {**cached, "cache_hit": True}
        # Cached from the vision era: frames but no transcript.
        # Re-eligible for a transcript fetch; frames are kept and
        # merged, never re-tagged while vision is on hold.
        cached_frames = cached.get("frames") or []
        logging.warning("Cached analysis for %s has frames but no "
                        "transcript; retrying transcript only",
                        video["video_id"])
    if cached:
        logging.warning("Cached analysis for %s is empty (no transcript, "
                        "no tagged frames); invalidating and retrying",
                        video["video_id"])
        del state["videos"][video["video_id"]]
    fetch_transcript_fn = fetch_transcript_fn or fetch_transcript
    fetch_frames_fn = fetch_frames_fn or fetch_frames
    analysis = {key: video.get(key) for key in
                ("video_id", "title", "kind", "url", "duration",
                 "published", "views", "chosen_because")}
    analysis["transcript"] = {"source": "none"}
    analysis["frames"] = []
    analysis["frames_sampled"] = 0
    # Failure classes only (no stderr text): why fetches came back
    # empty, summarised into last_run_status and the report.
    failures = []
    analysis["fetch_failures"] = failures

    def _call_fetch(fn, *args):
        # Real fetchers accept failures=; injected test doubles may
        # not, so only pass it when the signature allows.
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            params = {}
        if "failures" in params or any(
                p.kind is inspect.Parameter.VAR_KEYWORD
                for p in params.values()):
            return fn(*args, failures=failures)
        return fn(*args)

    try:
        segments = _call_fetch(fetch_transcript_fn, video["video_id"])
    except Exception as err:  # noqa: BLE001 - fail-soft
        logging.warning("Transcript failed for %s: %s",
                        video["video_id"], err)
        _record_fetch_failure(
            failures, "transcript", video["video_id"], None,
            detail=_exception_detail(err))
        segments = []
    analysis["transcript"] = analyse_transcript(
        segments, generate=generate, model=model)
    if cached_frames:
        analysis["frames"] = cached_frames
        analysis["frames_sampled"] = len(cached_frames)
    if vision and (budget_deadline is None
                   or time.monotonic() < budget_deadline):
        try:
            frames = _call_fetch(
                fetch_frames_fn, video["video_id"],
                duration_seconds(video.get("duration")))
        except Exception as err:  # noqa: BLE001 - fail-soft
            logging.warning("Frames failed for %s: %s",
                            video["video_id"], err)
            _record_fetch_failure(
                failures, "frames", video["video_id"], None,
                detail=_exception_detail(err))
            frames = []
        if frames and (generate is not None or describe is not None
                       or os.environ.get(VIDEO_ENV)):
            analysis["frames"] = tag_frames(
                frames, describe=describe, model=model,
                corrections=state.get("corrections") or [])
        analysis["frames_sampled"] = len(frames)
    if analysis_is_empty(analysis):
        # Learned nothing (missing tool, blocked fetch, model down):
        # do not cache as done. The recipe built from it this run is
        # honestly empty, and the video retries on a later run.
        analysis["empty"] = True
        analysis["retry_next_run"] = True
        logging.warning("Analysis for %s is empty (no transcript, no "
                        "tagged frames); not caching, will retry",
                        video["video_id"])
        if not cached_frames:
            state["videos"].pop(video["video_id"], None)
    else:
        state["videos"][video["video_id"]] = analysis
    return analysis


def run_status(analyses, tools, today, games_picked=0, vision=False,
               caption_availability=None):
    """Last-run health record: counts + degraded flag for the report.

    Degraded means the run cannot be read as a good one: a tool was
    missing, any chosen video came back empty, or no video produced
    a transcript or a tagged frame at all.
    """
    transcripts = sum(
        1 for a in analyses
        if (a.get("transcript") or {}).get("source") not in (None, "none"))
    frames_tagged = sum(len(a.get("frames") or []) for a in analyses)
    # Why fetches failed this run (attempts, classes only — full
    # yt-dlp stderr is in the run log). Cache hits fetched nothing,
    # so their stored failures do not count against this run.
    failure_classes = Counter()
    videos_with_failures = 0
    for a in analyses:
        if a.get("cache_hit"):
            continue
        entries = a.get("fetch_failures") or []
        if entries:
            videos_with_failures += 1
        for entry in entries:
            failure_classes[entry.get("error_class") or "unknown"] += 1
    status = {
        "date": today,
        "tools": tools,
        "vision": bool(vision),
        "caption_availability": caption_availability or {},
        # js_runtime is diagnostic only (see tool_status); ffmpeg is
        # only needed for frames, so it cannot degrade a
        # transcript-first run while vision is on hold.
        "missing_tools": [name for name, present in tools.items()
                          if not present and name != "js_runtime"
                          and (vision or name != "ffmpeg")],
        "failure_classes": dict(sorted(failure_classes.items())),
        "videos_with_fetch_failures": videos_with_failures,
        "videos_chosen": len(analyses),
        "cache_hits": sum(1 for a in analyses if a.get("cache_hit")),
        "transcripts": transcripts,
        "frames_sampled": sum(a.get("frames_sampled") or 0
                              for a in analyses),
        "frames_tagged": frames_tagged,
        "empty_videos": sum(1 for a in analyses
                            if analysis_is_empty(a)),
    }
    status["games_picked"] = games_picked
    status["degraded"] = bool(
        status["missing_tools"] or status["empty_videos"]
        or (games_picked and not status["videos_chosen"])
        or (status["videos_chosen"] and not transcripts
            and not frames_tagged))
    return status


def report(state):
    lines = ["# Video learning", "",
             "Map ideas learned from transcripts of captioned "
             "gameplay/review videos of breakout games, checked "
             "against a popular benchmark (frame/vision tagging on "
             "hold). Patterns are trusted only once confirmed across "
             "2+ games; suggestions anchor on one real game so fields "
             "were actually co-seen, with one labelled same-category "
             "exploration slot so maps stay varied.", ""]
    if state.get("last_run"):
        lines += [f"Last run: {state['last_run']}", ""]
    status = state.get("last_run_status") or {}
    if status:
        lines += ["## Last run health", ""]
        if status.get("degraded"):
            lines.append(
                "**DEGRADED RUN — little or nothing was learned.** "
                f"Missing tools: {status.get('missing_tools') or 'none'}; "
                f"{status.get('empty_videos', 0)} of "
                f"{status.get('videos_chosen', 0)} videos came back "
                "empty (no transcript, no tagged frames) and will "
                "retry next run; empty recipes below are not evidence "
                "about those games.")
        else:
            lines.append("Healthy run — tools present, every chosen "
                         "video produced evidence.")
        tools = status.get("tools") or {}
        js_runtime_text = (
            f", JS runtime "
            f"{'present' if tools.get('js_runtime') else 'MISSING'}"
            if "js_runtime" in tools else "")
        vision_text = ("vision ON (frames tagged)" if status.get("vision")
                       else "vision OFF (on hold, transcript-first)")
        lines.append(
            f"Mode: {vision_text}. Tools: yt-dlp "
            f"{'present' if tools.get('yt_dlp') else 'MISSING'}"
            f"{js_runtime_text}. "
            f"Videos chosen: {status.get('videos_chosen', 0)} "
            f"({status.get('cache_hits', 0)} cache hits); transcripts: "
            f"{status.get('transcripts', 0)}; frames sampled: "
            f"{status.get('frames_sampled', 0)}, tagged: "
            f"{status.get('frames_tagged', 0)}; empty videos: "
            f"{status.get('empty_videos', 0)}.")
        captions = status.get("caption_availability") or {}
        if captions:
            lines.append(
                f"Caption availability: {captions.get('with_captions', 0)} "
                f"of {captions.get('checked', 0)} checked candidates had "
                f"captions listed ({captions.get('unknown', 0)} unknown).")
            for game in captions.get("per_game") or []:
                empty = game.get("empty_slots") or []
                lines.append(
                    f"- {game.get('name')}: "
                    f"{game.get('with_captions', 0)}/"
                    f"{game.get('checked', 0)} captioned"
                    + (f"; empty slots (no captioned video): "
                       f"{', '.join(empty)}" if empty else "") + ".")
        failure_classes = status.get("failure_classes") or {}
        if failure_classes:
            summary = ", ".join(
                f"{name}×{count}"
                for name, count in sorted(failure_classes.items()))
            lines.append(
                f"Fetch failures by class (attempts, "
                f"{status.get('videos_with_fetch_failures', 0)} videos "
                f"affected): {summary}. Full yt-dlp errors are in "
                "the workflow run log.")
        lines.append("")
    lines += ["## Games studied", ""]
    for uid, game in sorted(state["games"].items()):
        recipe = game.get("recipe") or {}
        lines.append(
            f"- **{game.get('name')}** ({uid}, {game.get('genre')}, "
            f"{game.get('role')}): layout {recipe.get('layout_type')}, "
            f"hub {recipe.get('hub')}, places "
            f"{recipe.get('named_places')}, style "
            f"{recipe.get('colour_material_style')}, avoid "
            f"{recipe.get('avoid')} "
            f"(confidence {recipe.get('confidence')}).")
    confirmed = confirmed_patterns(state)
    lines += ["", "## Confirmed patterns (2+ games)", ""]
    if confirmed:
        for pattern, entry in sorted(
                confirmed.items(), key=lambda item: -item[1]["score"]):
            lines.append(
                f"- `{pattern}` score {entry['score']:.2f}, "
                f"{len(entry['games'])} games, roles {entry.get('roles')}")
    else:
        lines.append("None yet — patterns need a second game to confirm.")
    lines += ["", "## Suggested recipe combinations", ""]
    for suggestion in state.get("suggested_recipes") or []:
        lines.append(f"- {json.dumps(suggestion, sort_keys=True)}")
    return "\n".join(lines) + "\n"


def refresh(directory, today=None, search=None, fetch_transcript_fn=None,
            fetch_frames_fn=None, generate=None, describe=None,
            model=None, budget=TIME_BUDGET_SECONDS, tools=None,
            sleeper=None, caption_checker=None, vision=None):
    """Run one video-learning pass; never raises. Returns games studied.

    Opt-in: without COLLECTOR_VIDEO=1 (and no injected clients, which
    is how tests drive it) this is a no-op.
    """
    injected = any(fn is not None for fn in
                   (search, fetch_transcript_fn, fetch_frames_fn,
                    generate, describe))
    if not os.environ.get(VIDEO_ENV) and not injected:
        return 0
    directory = Path(directory)
    reports = directory / "reports"
    today = today or datetime.now(timezone.utc).date().isoformat()
    started = time.monotonic()
    try:
        learning_state = {}
        try:
            learning_state = json.loads(
                (reports / "learning-state.json").read_text())
        except (OSError, ValueError):
            pass
        state = load_state(reports / STATE_NAME)
        decay_scores(state, today)
        update_scores_from_growth(
            state, learning_state.get("pending") or {}, today)
        try:
            feedback = json.loads((reports / FEEDBACK_NAME).read_text())
            apply_feedback(state, feedback if isinstance(feedback, list)
                           else feedback.get("entries") or [])
        except (OSError, ValueError):
            pass
        thumbnail_games = {}
        try:
            cache = json.loads(
                (reports / "thumbnail-vision.json").read_text())
            thumbnail_games = cache.get("games") or {}
        except (OSError, ValueError):
            pass
        if vision is None:
            vision = describe is not None or vision_enabled()
        if generate is None and os.environ.get(VIDEO_ENV) and (
                vision or os.environ.get(MODEL_ENV)):
            # Transcript summary model only when one is already
            # configured/available; transcript-first runs download
            # no model and use the lexicon alone.
            generate = lambda prompt, model=None: vision.ollama_generate(  # noqa: E731
                prompt, model=model or model_name(), timeout=300)
        if caption_checker is None and os.environ.get(VIDEO_ENV):
            def caption_checker(video_id):
                time.sleep(CAPTION_CHECK_SLEEP_SECONDS)
                return check_captions(video_id)
        picks = select_games(learning_state, state, today=today)
        if tools is None:
            # Injected fetch clients (tests) bypass the real tools;
            # a live run probes what this interpreter can actually run.
            tools = ({"yt_dlp": True, "ffmpeg": True,
                      "js_runtime": True}
                     if fetch_transcript_fn is not None
                     or fetch_frames_fn is not None else tool_status())
        missing = [name for name, present in tools.items()
                   if not present and name != "js_runtime"
                   and (vision or name != "ffmpeg")]
        if missing:
            logging.warning(
                "Video learning DEGRADED: missing tools %s — transcripts/"
                "frames will be empty and those videos will retry",
                missing)
        if not tools.get("js_runtime", True):
            logging.warning(
                "No JS runtime (deno/node) found; yt-dlp YouTube "
                "extraction is deprecated without one and some "
                "formats may be missing")
        studied = 0
        all_analyses = []
        caption_totals = {"checked": 0, "with_captions": 0,
                          "unknown": 0, "per_game": []}
        # Spread fetches out on live runs; injected test clients do
        # not sleep unless a sleeper is passed explicitly.
        sleep_between = sleeper or (
            time.sleep if os.environ.get(VIDEO_ENV) else lambda s: None)
        for pick_index, pick in enumerate(picks):
            if pick_index:
                sleep_between(VIDEO_FETCH_SLEEP_SECONDS)
            if time.monotonic() - started > budget:
                logging.warning("Video learning time budget reached; "
                                "remaining games catch up next run")
                break
            try:
                candidates = (search or search_videos)(pick["name"])
                game_captions = {}
                videos = choose_videos(
                    candidates, pick["name"],
                    caption_checker=caption_checker,
                    caption_stats=game_captions)
                for key in ("checked", "with_captions", "unknown"):
                    caption_totals[key] += game_captions.get(key, 0)
                caption_totals["per_game"].append({
                    "uid": pick["uid"], "name": pick["name"],
                    "checked": game_captions.get("checked", 0),
                    "with_captions": game_captions.get("with_captions", 0),
                    "unknown": game_captions.get("unknown", 0),
                    "empty_slots": game_captions.get("empty_slots", [])})
                analyses = [
                    analyse_video(
                        video, state,
                        fetch_transcript_fn=fetch_transcript_fn,
                        fetch_frames_fn=fetch_frames_fn,
                        generate=generate, describe=describe, model=model,
                        budget_deadline=started + budget, vision=vision)
                    for video in videos]
                all_analyses.extend(analyses)
                recipe = build_recipe(
                    pick, analyses,
                    thumbnail_tags=(thumbnail_games.get(pick["uid"]) or {})
                    .get("tags"))
                record_game(state, pick, recipe, today)
                studied += 1
            except Exception:  # noqa: BLE001 - one game must not stop rest
                logging.exception("Video learning failed for %s; skipping",
                                  pick.get("name"))
        if picks:
            state["rotation"] = {
                "genres": sorted({p["genre"] for p in picks}),
                "benchmark_uids": [p["uid"] for p in picks
                                   if p["role"] == "popular_benchmark"]}
        state["suggested_recipes"] = suggest_recipes(state, today)
        state["last_run"] = today
        state["last_run_status"] = run_status(
            all_analyses, tools, today, games_picked=len(picks),
            vision=vision, caption_availability=caption_totals)
        reports.mkdir(parents=True, exist_ok=True)
        (reports / STATE_NAME).write_text(
            json.dumps(state, indent=1, sort_keys=True) + "\n")
        (reports / REPORT_NAME).write_text(report(state))
        status = state["last_run_status"]
        log = logging.warning if status["degraded"] else logging.info
        log("Video learning%s: %d games studied, %d videos chosen "
            "(%d cache hits), %d transcripts, %d frames sampled, "
            "%d tagged, %d empty (retry next run), missing tools %s, "
            "fetch failures %s, %d videos cached, "
            "%d confirmed patterns",
            " DEGRADED" if status["degraded"] else "", studied,
            status["videos_chosen"], status["cache_hits"],
            status["transcripts"], status["frames_sampled"],
            status["frames_tagged"], status["empty_videos"],
            status["missing_tools"] or "none",
            status.get("failure_classes") or "none",
            len(state["videos"]),
            len(confirmed_patterns(state)))
        return studied
    except Exception:  # noqa: BLE001 - never break collection
        logging.exception("Video learning failed; collection continues")
        return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO,
                        format="%(levelname)s %(message)s")
    refresh(Path(__file__).resolve().parent / "data/observations")
