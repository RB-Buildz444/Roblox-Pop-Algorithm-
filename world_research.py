"""Environment-only research for World Builder. No extra network or model calls."""
import json
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path

from learning import replace_text
from research import moment

ENV_FIELDS = ("setting", "layout", "buildings", "art_style", "colors", "terrain",
              "lighting", "architecture", "environmental_density")
TOP_PER_GENRE = 5
MAX_TAGS = 6


def load(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def terms(value):
    if not isinstance(value, list):
        return set()
    return {" ".join(v.lower().split())[:80] for v in value
            if isinstance(v, str) and v.strip() and v.lower().strip() not in ("none", "unknown", "n/a")}


def ranked(counts):
    return [{"tag": tag, "games": count} for tag, count in
            sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))[:MAX_TAGS]]


def summarize(rows, visual, videos):
    fields = {key: Counter() for key in ENV_FIELDS}
    praise, avoid, layout = Counter(), Counter(), Counter()
    sources, video_sources = [], []
    for row in rows:
        uid = str(row["universe_id"])
        tags = visual.get(uid, {}).get("tags", {})
        present = {key: terms(tags.get(key)) for key in ENV_FIELDS}
        if any(present.values()):
            sources.append(uid)
            for key, values in present.items():
                fields[key].update(values)
        recipe = videos.get(uid, {}).get("recipe", {})
        if recipe.get("confidence"):
            video_sources.append(uid)
            praise.update(terms(recipe.get("praise")))
            avoid.update(terms(recipe.get("avoid")))
            layout.update(terms(recipe.get("layout_type")))
    return {
        "sample_games": len(rows), "sample_universe_ids": [str(r["universe_id"]) for r in rows],
        "visual_games": len(sources), "visual_source_universe_ids": sources,
        "categories": {k: ranked(v) for k, v in fields.items()},
        "video_source_universe_ids": video_sources,
        "video_signals": {"praise": ranked(praise), "avoid": ranked(avoid), "layout": ranked(layout)},
    }


def report(directory, now, read_rows):
    directory = Path(directory)
    folder = directory / "reports"
    visual = load(folder / "thumbnail-vision.json").get("games", {})
    videos = load(folder / "video-learning.json").get("games", {})
    growth = load(folder / "builder-research.json")
    learning = load(folder / "learning-state.json")
    rising, watch = set(), set()
    if growth.get("updated_at_utc", "")[:10] >= (now - timedelta(days=2)).date().isoformat():
        rising = {str(item["universe_id"]) for items in growth.get("genres", {}).values()
                  for item in items}
    if learning.get("day", "") >= (now - timedelta(days=3)).date().isoformat():
        watch = {str(item.get("uid") or item.get("universe_id"))
                 for item in learning.get("breakout", {}).get("watchlist", [])}
    latest = {}
    for path in sorted(directory.glob("????-??-??.csv"))[-2:]:
        for row in read_rows(path):
            if not row.get("name") or row.get("player_count") in (None, ""):
                continue
            when = moment(row["observed_at_utc"])
            if now - when > timedelta(days=1):
                continue
            uid = str(row["universe_id"])
            if uid not in latest or when >= latest[uid][0]:
                latest[uid] = (when, row)
    groups = defaultdict(list)
    for _, row in latest.values():
        if int(row["player_count"]) > 0 and row.get("quality_cohort") != "abandoned":
            groups[row.get("genre") or "Unknown"].append(row)
    genres = {}
    for genre, rows in sorted(groups.items()):
        rows.sort(key=lambda row: (-int(row["player_count"]), str(row["universe_id"])))
        popular = summarize(rows[:TOP_PER_GENRE], visual, videos)
        growing = summarize([r for r in rows if str(r["universe_id"]) in rising | watch], visual, videos)
        # Keep each cohort separate; repeated tags count distinct games, not thumbnails.
        shared = {}
        for key in ENV_FIELDS:
            p = {v["tag"]: v["games"] for v in popular["categories"][key]}
            g = {v["tag"]: v["games"] for v in growing["categories"][key]}
            shared[key] = [{"tag": tag, "popular_games": p[tag], "growing_games": g[tag]}
                           for tag in sorted(p.keys() & g.keys(), key=lambda t: (-min(p[t], g[t]), t))]
        genres[genre] = {
            "popular": popular, "growing_or_watchlist": growing,
            "design_brief": {"shared_visual_patterns": shared,
                             "guidance": "Use supported environment tags as inspiration only. Verify geometry, scale, access, interiors and performance independently. Do not copy existing maps."},
        }
    result = {
        "schema_version": 1, "updated_at_utc": now.isoformat(),
        "status": "visual_evidence" if any(g["popular"]["visual_games"] or g["growing_or_watchlist"]["visual_games"] for g in genres.values()) else "insufficient_visual_evidence",
        "games_evaluated": len(latest), "genres": genres,
        "limitations": ["Thumbnail tags describe visible imagery, not verified playable maps.",
                        "Popular and growing samples may overlap; counts are not causal evidence.",
                        "Video cues are transcript-derived, not verified player reviews; no direct player requests are collected.",
                        "Missing visual categories mean unknown, not absent."],
    }
    folder.mkdir(parents=True, exist_ok=True)
    replace_text(folder / "world-research.json", json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    return result
