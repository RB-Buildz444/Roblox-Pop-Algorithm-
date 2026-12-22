"""Find sustained growth and listing evidence for future game designs."""

import json
import re
from bisect import bisect_left
from collections import defaultdict
from datetime import timedelta
from statistics import median

from learning import ACTION, replace_text
from research import age_band, daily_summary, derived_rates, moment, quality_cohort


DAY = timedelta(days=1)
# Item 9: widened from 45 to 90 minutes — the old tolerance failed
# whenever GitHub queueing drifted a run's start time.
MATCH_TOLERANCE = timedelta(minutes=90)
MAX_GAP = timedelta(hours=4)  # Three-hour snapshots plus scheduling delay.
MIN_GAP = timedelta(minutes=15)
MIN_SPAN = timedelta(minutes=50)
BASELINE_DAYS = 7
MIN_BASELINE_DAYS = 3
EVIDENCE = {
    "action": ACTION,
    "first_action": r"\b(?:start by|begin by|at the start|first,? you|your first)\b",
    "repeat": r"\b(?:each round|each day|every round|every day|repeat|keep \w+ing|again and again)\b",
    "earn": r"\b(?:earn(?:s|ing)?|win|rewarded with|rewards? include|sell .{1,45} for)\b",
    "spend": r"\b(?:spend|purchase|use .{1,45} to (?:buy|upgrade|unlock)|buy)\b",
    "unlock": r"\b(?:unlock(?:s|ing)?|gain access to|open up)\b",
}


def listing_evidence(description):
    excerpts = {}
    passages = re.split(r"[\r\n]+|(?<=[.!?])\s+", description)
    for field, pattern in EVIDENCE.items():
        for passage in passages:
            match = re.search(pattern, passage, re.IGNORECASE)
            if match and "http" not in passage.lower():
                start = max(0, match.start() - 60)
                excerpts[field] = passage[start:start + 200].strip()
                break
    return excerpts


def nearest(rows, when):
    index = bisect_left(rows, when, key=lambda row: row["_time"])
    candidates = rows[max(0, index - 1):index + 1]
    if candidates:
        closest = min(candidates, key=lambda row: abs(row["_time"] - when))
        if abs(closest["_time"] - when) <= MATCH_TOLERANCE:
            return closest
    return None


def baseline(days, when):
    counts = []
    for offset in range(1, BASELINE_DAYS + 1):
        target = when - offset * DAY
        date = target.date()
        rows = days.get(date - DAY, [])[-2:] + days.get(date, []) + days.get(date + DAY, [])[:2]
        row = nearest(rows, target)
        if row:
            counts.append(row["_count"])
    return median(counts) if len(counts) >= MIN_BASELINE_DAYS else None


def recent_window(rows, index):
    if index < 2:
        return []
    last = rows[index]
    last_time = last["_time"]
    middle = None
    for mid_idx in range(index - 1, -1, -1):
        candidate = rows[mid_idx]
        gap = last_time - candidate["_time"]
        if gap > MAX_GAP:
            return []
        if gap >= MIN_GAP:
            middle = candidate
            mid_idx_found = mid_idx
            break
    if middle is None:
        return []
    mid_time = middle["_time"]
    for first_idx in range(mid_idx_found - 1, -1, -1):
        first = rows[first_idx]
        gap = mid_time - first["_time"]
        if gap > MAX_GAP:
            return []
        if gap >= MIN_GAP and last_time - first["_time"] >= MIN_SPAN:
            return [first, middle, last]
    return []


def comparisons(growing, sample):
    row, normal = growing["row"], growing["normal"]
    peers = []
    if growing["age"] is None:
        return peers
    for other in sample:
        peer = other["row"]
        smaller = min(other["normal"], normal)
        larger = max(other["normal"], normal)
        if (peer is row or other["age"] != growing["age"] or peer["genre"] != row["genre"]
                or larger - smaller > max(3, smaller)
                or any(abs(left["_time"] - right["_time"]) > MATCH_TOLERANCE
                       for left, right in zip(growing["window"], other["window"]))
                or any(point["_count"] > typical + max(2, typical * 0.10)
                       for point, typical in zip(other["window"], other["normals"]))):
            continue
        peers.append(other)
    peers.sort(key=lambda other: (
        other["row"]["subgenre"] != row["subgenre"],
        abs(other["normal"] - normal), other["row"]["universe_id"],
    ))
    return peers[:3]


def describe(item):
    row = item["row"]
    # Item 2/9: derived rates and the 24 h / 7 d trend for this game.
    rates = derived_rates(row, row["_time"])
    return {
        "universe_id": int(row["universe_id"]),
        "name": row["name"],
        "subgenre": row["subgenre"] or None,
        "recent_counts": [
            {"observed_at_utc": point["observed_at_utc"], "concurrent_players": point["_count"],
             "typical_concurrent_players": typical}
            for point, typical in zip(item["window"], item["normals"])
        ],
        "listing_evidence": listing_evidence(row["description"]),
        "derived_rates": {key: value for key, value in rates.items() if value is not None},
        "trend": item.get("trend") or {},
    }


def above_normal(window, normals):
    return all(row["_count"] >= typical + max(5, typical * 0.20)
               for row, typical in zip(window, normals))


def earlier_growth_day(days, now, baseline_cache=None):
    cache = baseline_cache if baseline_cache is not None else {}

    def cached_baseline(when):
        if when not in cache:
            cache[when] = baseline(days, when)
        return cache[when]

    for offset in range(1, BASELINE_DAYS + 1):
        day = (now - offset * DAY).date()
        previous = days.get(day - DAY, [])[-2:]
        rows = previous + days.get(day, [])
        for index in range(max(2, len(previous)), len(rows)):
            window = recent_window(rows, index)
            if window:
                normals = [cached_baseline(row["_time"]) for row in window]
                if None not in normals and above_normal(window, normals):
                    return day.isoformat()
    return None


def report(directory, now, read_rows):
    history = defaultdict(lambda: defaultdict(list))
    cutoff = (now - 2 * BASELINE_DAYS * DAY).date().isoformat()
    for path in sorted(directory.glob("????-??-??.csv")):
        if path.stem < cutoff:
            continue
        for row in read_rows(path):
            if row["player_count"] == "" or not row["name"] or not row["genre"]:
                continue
            when = moment(row["observed_at_utc"])
            if when <= now:
                row.update(_time=when, _count=int(row["player_count"]))
                history[row["universe_id"]][when.date()].append(row)

    evaluated = []
    excluded_abandoned = 0
    for uid, days in history.items():
        for rows in days.values():
            rows.sort(key=lambda row: row["_time"])
        rows = days.get(now.date() - DAY, [])[-3:] + days.get(now.date(), [])
        window = recent_window(rows, len(rows) - 1)
        if not window or now - window[-1]["_time"] > MAX_GAP:
            continue
        normals = [baseline(days, row["_time"]) for row in window]
        if None in normals:
            continue
        row = window[-1]
        # Item 10: abandoned games are not compared against live ones.
        if quality_cohort(row, row["_time"]) == "abandoned":
            excluded_abandoned += 1
            continue
        # Item 9: per-game time-series trend from the daily summary.
        all_rows = [r for day_rows in days.values() for r in day_rows]
        evaluated.append({
            "row": row, "window": window, "normals": normals, "normal": median(normals),
            "age": age_band(row["created_utc"], row["_time"]),
            "trend": daily_summary(all_rows, row["_time"]),
        })

    by_genre = defaultdict(list)
    for item in evaluated:
        if item["normal"] >= 1000 or not above_normal(item["window"], item["normals"]):
            continue
        row = item["row"]
        earlier_day = earlier_growth_day(history[row["universe_id"]], row["_time"])
        if earlier_day:
            entry = describe(item)
            entry["earlier_growth_date_utc"] = earlier_day
            entry["flat_or_declining_comparisons"] = [describe(peer) for peer in comparisons(item, evaluated)]
            gain = median(point["_count"] - typical for point, typical in zip(item["window"], item["normals"]))
            by_genre[row["genre"]].append((gain, entry))

    # Item 9: how many evaluated games are up/down over 24 h and 7 d.
    # ``unknown`` counts distinct games missing at least one interval;
    # ``unknown_both`` counts games missing both.
    trend_summary = {"unknown": 0, "unknown_both": 0}
    for period in ("24h", "7d"):
        for direction in ("up", "flat", "down", "unknown"):
            trend_summary[f"{direction}_{period}"] = 0
    for item in evaluated:
        v24 = item["trend"].get("change_24h_pct")
        v7 = item["trend"].get("change_7d_pct")
        if v24 is None or v7 is None:
            trend_summary["unknown"] += 1
        if v24 is None and v7 is None:
            trend_summary["unknown_both"] += 1
        for period, value in (("24h", v24), ("7d", v7)):
            if value is None:
                direction = "unknown"
            else:
                direction = "up" if value > 0 else "down" if value < 0 else "flat"
            trend_summary[f"{direction}_{period}"] += 1
    result = {
        "updated_at_utc": now.isoformat(timespec="seconds"),
        "games_evaluated": len(evaluated),
        "games_excluded_abandoned": excluded_abandoned,
        "trend_summary": trend_summary,
        "status": ("growth_found" if by_genre else "no_sustained_growth" if evaluated
                   else "insufficient_comparable_history"),
        "genres": {
            genre: [entry for _, entry in sorted(entries, key=lambda pair: (-pair[0], pair[1]["universe_id"]))[:5]]
            for genre, entries in sorted(by_genre.items())
        },
    }
    folder = directory / "reports"
    folder.mkdir(exist_ok=True)
    replace_text(folder / "builder-research.json", json.dumps(result, ensure_ascii=False, indent=2) + "\n")
