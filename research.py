"""Public Roblox research sampling and weekly comparisons (standard library only)."""
import hashlib
import json
import logging
import re
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime, timedelta
from statistics import median
from urllib.error import URLError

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
)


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
    }


def optional_rows(get, url, **params):
    try:
        rows = get(url, **params)["data"]
        if not isinstance(rows, list):
            raise ValueError("missing data list")
        return rows
    except (URLError, TimeoutError, KeyError, TypeError, ValueError, RuntimeError) as err:
        logging.warning("Optional source %s unavailable: %s", url, err)
        return []


def creator_games(details, run_id, get):
    creators = {(g["creator_type"], g["creator_id"]) for g in details.values()
                if g.get("creator_type") in {"Group", "User"} and g.get("creator_id")}
    # Rotate the sampled creators so large portfolios cannot monopolize discovery.
    ordered = sorted(creators, key=lambda c: hashlib.sha256(f"{run_id}/{c}".encode()).digest())
    sources = {}
    for kind, uid in ordered[:6]:
        route = f"groups/{uid}/gamesV2" if kind == "Group" else f"users/{uid}/games"
        for row in optional_rows(get, "https://games.roblox.com/v2/" + route,
                                 accessFilter="Public", sortOrder="Desc", limit=50):
            if type(row.get("id")) is int and row["id"] > 0:
                sources.setdefault(row["id"], f"{kind.lower()}-catalog/{uid}")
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
                if all(t.get("state") == "Completed" and t.get("imageUrl") for t in thumbnails):
                    details[row["universeId"]]["thumbnail_urls"] = json.dumps(
                        [t["imageUrl"] for t in thumbnails], separators=(",", ":"))


def observed_changes(previous, game):
    if not previous or not game:
        return ""
    changes = []
    for field in ("name", "description", "updated_utc", "icon_url", "thumbnail_urls"):
        if previous.get(field) and game.get(field) and previous[field] != game[field]:
            changes.append(field)
    if previous.get("name") and game.get("name"):
        before = set(feature_tags(previous["name"], previous["description"]).split("|")) - {""}
        after = set(game["advertised_features"].split("|")) - {""}
        changes.extend("advertised +" + tag for tag in sorted(after - before))
        changes.extend("advertised -" + tag for tag in sorted(before - after))
    return "|".join(changes)


def nearest(rows, target):
    index = bisect_left(rows, target, key=lambda r: r["_time"])
    row = min(rows[max(index - 1, 0):index + 1], key=lambda r: abs(r["_time"] - target))
    if abs(row["_time"] - target) <= timedelta(minutes=90):
        return row


def label(row):
    name = " ".join(row["name"].split()).replace("[", "(").replace("]", ")").replace("|", "/")
    return f"{name} (universe {row['universe_id']})"


def category_idea(games):
    comparisons = defaultdict(list)
    for base, end in games:
        tags = set(feature_tags(base["name"], base["description"]).split("|")) - {""}
        created = base.get("created_utc")
        band = age_band(created, base["_time"])
        if band is None or not base["_count"]:
            continue
        peers = [(b, e) for b, e in games if b is not base and b["_count"] > 0
                 and age_band(b.get("created_utc"), b["_time"]) == band
                 and player_band(b["_count"]) == player_band(base["_count"])]
        for tag in tags:
            eligible = [(b, e) for b, e in peers if tag not in
                        feature_tags(b["name"], b["description"]).split("|")]
            if eligible:
                b, e = min(eligible, key=lambda p: (abs(p[0]["_count"] - base["_count"]), p[0]["universe_id"]))
                diff = 100 * (end["_count"] / base["_count"] - e["_count"] / b["_count"])
                comparisons[tag].append((diff, base, b))
    candidates = []
    for tag, pairs in comparisons.items():
        typical = median(p[0] for p in pairs)
        if len(pairs) >= 3 and len({p[2]["universe_id"] for p in pairs}) >= 2 and typical > 0:
            candidates.append((typical, tag, pairs))
    if not candidates:
        return "No design suggestion yet. More matched games or a positive comparison are needed."
    typical, tag, pairs = max(candidates, key=lambda c: (c[0], len(c[2]), c[1]))
    example = min(pairs, key=lambda p: abs(p[0] - typical))
    exceptions = [label(p[1]) for p in pairs if p[0] <= 0]
    return (f"Prototype to test: {tag}. Across {len(pairs)} games advertising it, median weekly "
            f"growth exceeded matched peers by {typical:.1f} percentage points. Example: "
            f"{label(example[1])} vs. {label(example[2])}. "
            f"Exceptions ({len(exceptions)}): {', '.join(exceptions[:3]) or 'none observed'}.")


def peer_context(history, row, later):
    age = age_band(row.get("created_utc"), row["_time"])
    if age is None:
        return ""
    deltas = []
    for uid, records in history.items():
        if uid == row["universe_id"]:
            continue
        start = nearest(records, row["_time"])
        if (not start or start["genre"] != row["genre"]
                or player_band(start["_count"]) != player_band(row["_count"])
                or age_band(start.get("created_utc"), start["_time"]) != age):
            continue
        end = nearest(records, later["_time"])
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
    for rows in history.values():
        rows.sort(key=lambda r: r["_time"])
    for rows in history.values():
        end = nearest(rows, now)
        if not end:
            continue
        genre = end["genre"] or "Unknown genre"
        base = nearest(rows, end["_time"] - timedelta(days=7))
        current_counts[genre].append(end["_count"])
        categories[genre]
        if base:
            categories[genre].append((base, end))
        for row in rows:
            changes = row.get("changes_observed")
            if changes and now - timedelta(days=14) <= row["_time"] <= now - timedelta(days=7):
                later = nearest(rows, row["_time"] + timedelta(days=7))
                if later:
                    followups[genre].append(f"- {label(row)} · {row['observed_at_utc']} · {changes} · "
                                            f"{row['_count']:,} → {later['_count']:,} concurrent players"
                                            + peer_context(history, row, later))
    lines = ["# Weekly Roblox research", "", f"Updated {now.isoformat(timespec='minutes')}.",
             "Counts are snapshots. Week-over-week comparisons match UTC times within 90 minutes. "
             "Design suggestions use advertised features, starting player-count bands and game age. "
             "Discovery is a sample. An association does not establish cause.", ""]
    for genre, games in sorted(categories.items()):
        counts = current_counts[genre]
        lines.extend([f"## {genre}", "", f"Games observed: {len(counts)}. Concurrent player counts "
                      f"range from {min(counts):,} to {max(counts):,}. "
                      f"Games with a week-over-week match: {len(games)}.", "",
                      category_idea(games), ""])
        if followups[genre]:
            lines.extend(["Observed changes with a seven-day follow-up", "", *followups[genre], ""])
    folder = directory / "reports"
    folder.mkdir(exist_ok=True)
    path = folder / f"{now:%G-W%V}.md"
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    tmp.replace(path)
