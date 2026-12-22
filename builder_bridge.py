"""Bridge from the Collector's reports into the game-builder / world-builder.

Contract (documented in README.md, section "Downstream contract"):
- ``game-ideas.json`` (schema_version 4): ``{"genres": {genre: [brief, ...]},
  "reserves": {...}}``. Each brief has ``id``, ``title``, ``player_action``,
  ``design_focus``, ``source_universe_ids``, ``rank_score``,
  ``source_health``, ``buildability`` (``world_builder`` / ``game_builder`` /
  ``shared``) and ``design``. The design carries ``world_shape`` (shape,
  size_x, size_z, max_height_studs — all inside Roblox limits), plus a
  split: ``design["mechanics"]`` for the game builder and
  ``design["terrain"]`` for the world builder. Each idea appears in one
  home genre only. The latest qualified winner leads its genre.
  The game-builder takes a
  brief for a genre and builds that game; ``split_brief`` hands each
  builder its half.
- ``builder-research.json``: ``{"genres": {genre: [entry, ...]}, "status",
  "games_evaluated", "trend_summary"}``. Each entry has ``universe_id``,
  ``name``, ``subgenre``, ``recent_counts``, ``listing_evidence``,
  ``derived_rates`` and ``trend``. The world-builder takes entries for a
  genre as theme/district hints (what kind of place a growing game of
  that genre promises).
- ``learning.md`` / ``learning-state.json``: the "smaller games gaining
  players" list is the "what's working now" note; the state file's
  ``pending`` games carry ``streak`` and ``delta``.

This module is importable with no Roblox access and no network: it only
reads local JSON files. A missing or stale file never raises — callers
get the documented fallback instead, so a builder run is never blocked
by a stale collector.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

GAME_IDEAS_SCHEMA_VERSION = 4
DEFAULT_STALE_DAYS = 14

_FALLBACK_SHAPE = {"shape": "town", "size_x": 640, "size_z": 640, "max_height_studs": 64,
                   "terrain": "A small coastal town with a harbour, market square and lighthouse hill."}

FALLBACK_BRIEF = {
    "id": "fallback-coastal-town",
    "title": "Coastal Town",
    "player_action": "Explore a small coastal town, help its residents, and unlock new districts.",
    "design_focus": "Make the first district readable from spawn and every errand visible from the street.",
    "source_universe_ids": [],
    "rank_score": 0.5,
    "source_health": {"avg_like_ratio": None, "avg_visits_per_day": None, "sources_with_rates": 0},
    "buildability": "shared",
    "build_note": "Town and districts are terrain; errands and reactions are mechanics.",
    "design": {"kind": "progression", "locations": ["harbour", "market square", "lighthouse hill"],
               "playtest_checks": ["Walk from spawn to each location without getting lost.",
                                   "Finish one errand and see the town react."],
               "world_shape": _FALLBACK_SHAPE,
               "mechanics": {"kind": "progression",
                             "opening": "Explore the town and finish one errand.",
                             "systems": "Errands are visible from the street; the town reacts when one is finished.",
                             "return_hook": "Unlock new districts.",
                             "playtest_checks": []},
               "terrain": {"world_shape": _FALLBACK_SHAPE,
                           "locations": ["harbour", "market square", "lighthouse hill"],
                           "playtest_checks": []}},
    "fallback": True,
}


def _load_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None


def _is_stale(path, stale_days, generated_at=None):
    if generated_at:
        try:
            stamp = datetime.fromisoformat(str(generated_at).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            return (datetime.now(timezone.utc) - stamp).days > stale_days
        except (TypeError, ValueError):
            pass
    try:
        mtime = datetime.fromtimestamp(Path(path).stat().st_mtime, tz=timezone.utc)
    except OSError:
        return True
    return (datetime.now(timezone.utc) - mtime).days > stale_days


def load_game_ideas(path):
    """Load game-ideas.json, or None when it is missing/unparseable."""
    data = _load_json(path)
    if not isinstance(data, dict) or not isinstance(data.get("genres"), dict):
        return None
    return data


def pick_brief_by_genre(ideas_path, genre, stale_days=DEFAULT_STALE_DAYS):
    """Pick the first brief for ``genre`` (case-insensitive).

    Returns (brief, status) where status is one of "ok", "fallback-missing"
    (no file / no such genre — the generic coastal-town brief is returned)
    or "fallback-stale" (the file exists but is older than ``stale_days``;
    the newest brief it has is still returned, flagged as stale).
    """
    data = load_game_ideas(ideas_path)
    if data is None:
        return dict(FALLBACK_BRIEF), "fallback-missing"
    genres = data["genres"]
    match = next((key for key in genres if key.casefold() == (genre or "").casefold()), None)
    if match is None or not genres[match]:
        return dict(FALLBACK_BRIEF), "fallback-missing"
    brief = dict(genres[match][0])
    generated_at = brief.get("generated_at_utc") or data.get("generated_at_utc")
    if _is_stale(ideas_path, stale_days, generated_at=generated_at):
        brief["stale"] = True
        return brief, "fallback-stale"
    return brief, "ok"


def split_brief(brief):
    """Split a brief into its two builder halves.

    Returns (mechanics, terrain): mechanics is what the game builder
    builds (kind, opening, systems, return hook, core playtest checks),
    terrain is what the world builder builds (world shape, locations,
    location playtest checks). Briefs written before schema 4 have no
    split, so the halves are rebuilt from the flat design fields.
    """
    design = (brief or {}).get("design") or {}
    mechanics = design.get("mechanics")
    terrain = design.get("terrain")
    if isinstance(mechanics, dict) and isinstance(terrain, dict):
        return mechanics, terrain
    checks = design.get("playtest_checks") or []
    shape = design.get("world_shape") or _FALLBACK_SHAPE
    mechanics = {"kind": design.get("kind"), "opening": design.get("opening"),
                 "systems": design.get("systems"), "return_hook": design.get("return_hook"),
                 "playtest_checks": checks[:2]}
    terrain = {"world_shape": shape, "locations": design.get("locations") or [],
               "playtest_checks": checks[2:]}
    return mechanics, terrain


def world_builder_hints(builder_research_path):
    """World-builder theme/district hints from builder-research.json.

    Returns {"status": ..., "hints": [{genre, theme, evidence, trend,
    districts}, ...]}. ``status`` mirrors the report's status
    ("growth_found" / "no_sustained_growth" / ...), or "missing" when
    the file cannot be read. Districts are derived from each entry's
    listing evidence and subgenre — the concrete things a growing
    game's listing promises, which is the closest public signal to
    "what should this world contain".
    """
    data = _load_json(builder_research_path)
    if not isinstance(data, dict):
        return {"status": "missing", "hints": []}
    hints = []
    for genre, entries in (data.get("genres") or {}).items():
        for entry in entries[:3]:
            evidence = entry.get("listing_evidence") or {}
            districts = []
            for field in ("action", "earn", "spend", "unlock"):
                if evidence.get(field):
                    districts.append(evidence[field])
            hints.append({
                "genre": genre,
                "theme": entry.get("subgenre") or genre,
                "evidence": evidence,
                "trend": entry.get("trend") or {},
                "derived_rates": entry.get("derived_rates") or {},
                "districts": districts,
                "source_universe_id": entry.get("universe_id"),
                "source_name": entry.get("name"),
            })
    return {"status": data.get("status", "unknown"), "hints": hints}


def rising_games(learning_state_path):
    """The "what's working now" list from learning-state.json.

    Returns [{universe_id, name, genre, streak, delta, start, count}]
    for pending games with at least two consecutive daily gains,
    ranked by latest absolute gain. Returns [] when the file is
    missing or has no such games.
    """
    data = _load_json(learning_state_path)
    if not isinstance(data, dict):
        return []
    rising = []
    for uid, game in (data.get("pending") or {}).items():
        if (game.get("streak", 0) >= 2 and game.get("start") is not None
                and 0 < game["start"] < 1000):
            rising.append({
                "universe_id": uid, "name": game.get("name"), "genre": game.get("genre"),
                "streak": game["streak"], "delta": game.get("delta"),
                "start": game["start"], "count": game.get("count"),
            })
    return sorted(rising, key=lambda item: (-(item["delta"] or 0), item["universe_id"]))
