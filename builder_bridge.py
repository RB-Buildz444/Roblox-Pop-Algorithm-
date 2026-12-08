"""Bridge from the Collector's reports into the game-builder / world-builder.

Contract (documented in README.md, section "Downstream contract"):
- ``game-ideas.json`` (schema_version 3): ``{"genres": {genre: [brief, ...]},
  "reserves": {...}}``. Each brief has ``id``, ``title``, ``player_action``,
  ``design_focus``, ``source_universe_ids`` and ``design`` (with
  ``locations`` and ``playtest_checks``). The game-builder takes a brief
  for a genre and builds that game.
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

GAME_IDEAS_SCHEMA_VERSION = 3
DEFAULT_STALE_DAYS = 14

FALLBACK_BRIEF = {
    "id": "fallback-coastal-town",
    "title": "Coastal Town",
    "player_action": "Explore a small coastal town, help its residents, and unlock new districts.",
    "design_focus": "Make the first district readable from spawn and every errand visible from the street.",
    "source_universe_ids": [],
    "design": {"kind": "progression", "locations": ["harbour", "market square", "lighthouse hill"],
               "playtest_checks": ["Walk from spawn to each location without getting lost.",
                                   "Finish one errand and see the town react."]},
    "fallback": True,
}


def _load_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None


def _is_stale(path, stale_days):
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
    if _is_stale(ideas_path, stale_days):
        brief["stale"] = True
        return brief, "fallback-stale"
    return brief, "ok"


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
