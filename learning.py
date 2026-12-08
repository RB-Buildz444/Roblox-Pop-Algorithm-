"""Learn from one comparable public snapshot per day, with next-day scoring."""
import json
import re
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from research import age_band, derived_rates, feature_tags, moment, player_band, quality_cohort

# Use the first eligible run starting in this UTC window. This avoids giving games
# sampled more often extra weight. Missing days never become zero-player days.
# Item 3: the cron fires at minute :17 every 3 hours (17, 20, 23, 02, 05, 08,
# 11, 14 UTC), so the window must contain a :17 slot. 17:00-20:00 contains
# the 17:17 slot; the old 18:30-20:00 window contained none, so a daily
# sample only existed by accident.
WINDOW = ("17:00", "20:00")
ACTION = r"\b(catch|cast|feed|raise|fish|grow|build|decorate|explore|race|solve|fight|trade|collect|craft|survive|compete|defend|drive|jump)\b"
REWARD = r"\b(earn|unlock|gain|obtain|win|rewarded with|rewards? include)\b"
GOAL = r"\b(to unlock|to upgrade|to access|to reach|to buy|to become|to open|in order to)\b"


def evidence(description):
    parts = re.split(r"\n+|(?<=[.!?])\s+", description)
    def excerpt(pattern):
        for part in parts:
            match = re.search(pattern, part, re.I)
            if match and "http" not in part.lower():
                start = max(0, match.start() - 45)
                return ("…" if start else "") + part[start:start + 155].strip() + (
                    "…" if len(part) > start + 155 else "")
        return ""
    return {key: excerpt(pattern) for key, pattern in
            (("action", ACTION), ("reward", REWARD), ("goal", GOAL))}


def daily_sample(rows, day):
    """One comparable snapshot per day.

    Item 3: the old code excluded runs whose id started
    ``github-half-hour-``. That exclusion is removed: half-hourly runs
    were real snapshots, and on 2026-12-05 they were most of the day's
    data. All runs are now eligible; the window does the sampling.
    Item 10: abandoned games (0 players, no update in over a year) are
    excluded from the learning sample and counted separately, and
    0-player games are kept in the "new" cohort (see quality_cohort)
    rather than mixed into the established cohort.
    Returns (sample, excluded_counts) so callers can report filtered
    vs unfiltered counts. ``sample`` keeps the old shape plus
    "cohort" and "like_ratio" per game.
    """
    runs = defaultdict(list)
    for row in rows:
        runs[row["run_id"]].append(row)
    eligible = []
    for run_id, group in runs.items():
        start = min(row["observed_at_utc"] for row in group)
        if start[:10] == day and WINDOW[0] <= start[11:16] < WINDOW[1]:
            eligible.append((start, run_id))
    if not eligible:
        return {}, {}
    sample, excluded = {}, defaultdict(int)
    for row in runs[min(eligible)[1]]:
        if row["player_count"] == "" or not row["name"]:
            continue
        when = moment(row["observed_at_utc"])
        cohort = quality_cohort(row, when)
        if cohort == "abandoned":
            excluded["abandoned"] += 1
            continue
        band = age_band(row.get("created_utc"), when)
        tags = feature_tags(row["name"], row["description"])
        count = int(row["player_count"])
        sample[row["universe_id"]] = dict(
            name=row["name"], genre=row["genre"] or "Unknown", count=count,
            size=player_band(count), age=band, tags=tags.split("|") if tags else [],
            seen=row["observed_at_utc"], cohort=cohort,
            like_ratio=derived_rates(row, when)["like_ratio"],
            **evidence(row["description"]))
    return sample, dict(excluded)


def key(*parts):
    return json.dumps(parts, ensure_ascii=False, separators=(",", ":"))


def probability(totals, group, prior):
    wins, n = totals.get(group, (0, 0))
    return (wins + 10 * prior) / (n + 10)


def groups(game):
    group = (game["genre"], game["size"])
    return key(*group), [key(*group, tag) for tag in game["tags"]]


def predict(game, totals):
    group, tags = groups(game)
    overall = probability(totals, "all", 0.5)
    baseline = probability(totals, group, overall)
    estimates = [probability(totals, tag, baseline) for tag in tags]
    return (sum(estimates) / len(estimates) if estimates else baseline), baseline


def advance(state, day, sample):
    yesterday = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    previous = state["pending"] if state["day"] == yesterday else {}
    totals, scores = state["totals"], state["scores"]
    for uid, game in sample.items():
        old = previous.get(uid)
        if not old:
            continue
        elapsed = moment(game["seen"]) - moment(old["seen"])
        # Item 9: widened from 90 to 120 minutes so drifted run times
        # do not silently drop a day's pair.
        if abs(elapsed - timedelta(days=1)) > timedelta(minutes=120):
            continue
        delta = game["count"] - old["count"]
        game["delta"] = delta
        game["start"] = old["count"]
        game["streak"] = old.get("streak", 0) + 1 if delta > 0 else 0
        outcome = int(delta > 0)
        # Score the saved probabilities before the new outcomes enter training.
        scores["count"] += 1
        scores["model"] += (old["prediction"] - outcome) ** 2
        scores["baseline"] += (old["baseline"] - outcome) ** 2
        group, tags = groups(old)
        for bucket in ["all", group, *tags]:
            pair = totals.setdefault(bucket, [0, 0])
            pair[0] += outcome
            pair[1] += 1
    for game in sample.values():
        game["prediction"], game["baseline"] = predict(game, totals)
    state.update(day=day, pending=sample)


def clean(value):
    return re.sub(r"([\\`*_{}\[\]<>|])", r"\\\1", " ".join(value.split()))


def report(state):
    scores = state["scores"]
    sample = state["pending"]
    lines = ["# What the collector is learning", "",
             f"Daily sample for {state['day']} UTC · {len(sample)} games with player counts.", ""]
    excluded = state.get("excluded") or {}
    if excluded:
        lines.append("Quality filter (item 10): excluded from the learning sample — " +
                     ", ".join(f"{count} {cohort}" for cohort, count in sorted(excluded.items())) +
                     ". 0-player games stay in the separate \"new\" cohort, not the established one.")
        lines.append("")
    lines += [
             "Forecast question: will this game have more concurrent players in tomorrow’s comparable snapshot?", "",
             f"Next-day forecasts checked: {scores['count']:,} game-days."]
    if scores["count"]:
        n = scores["count"]
        lines.append(f"Average squared probability error (lower is better): "
                     f"{scores['model']/n:.4f} with advertised features, "
                     f"{scores['baseline']/n:.4f} using only genre and starting player band.")
    lines += ["", "## Smaller games gaining players", "",
              "Up to three per genre with a starting count of 1–999 and at least two consecutive daily gains. "
              "Ranked by latest absolute gain. Quotes are hints from the public description. "
              "A game can mention an action and a reward without linking them.", ""]
    rising = defaultdict(list)
    for uid, g in sample.items():
        if g.get("streak", 0) >= 2 and 0 < g["start"] < 1000:
            rising[g["genre"]].append((uid, g))
    if not rising:
        lines.append("No games meet the sustained-growth rule yet.")
    for genre, candidates in sorted(rising.items()):
        lines.extend(["", f"### {clean(genre)}", ""])
        for uid, g in sorted(candidates, key=lambda item: (-item[1]["delta"], item[0]))[:3]:
            lines += [f"- **{clean(g['name'])}** ({uid}): {g['start']:,} → {g['count']:,} "
                      f"(+{g['delta']:,}, +{g['delta']/g['start']:.0%}); {g['streak']} daily gains."]
            for field in ("action", "reward", "goal"):
                lines.append(f"  - {field.title()} wording: {clean(g[field]) or 'Unknown'}.")
            peers = [(abs(p["start"] - g["start"]), pid, p) for pid, p in sample.items()
                     if p.get("delta", 1) <= 0 and p["start"] > 0 and p["genre"] == genre
                     and g["age"] is not None and p["age"] == g["age"]
                     and player_band(p["start"]) == player_band(g["start"])
                     and set(p["tags"]).intersection(g["tags"])]
            if peers:
                _, pid, peer = min(peers)
                lines.append(f"  - Comparable game: {clean(peer['name'])} ({pid}), "
                             f"{peer['start']:,} → {peer['count']:,}.")
            else:
                lines.append("  - Comparable flat or declining game: none observed.")
    return "\n".join(lines) + "\n"


def replace_text(path, content):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def refresh(directory, read_rows):
    folder = directory / "reports"
    folder.mkdir(exist_ok=True)
    path = folder / "learning-state.json"
    state = json.loads(path.read_text()) if path.exists() else {
        "day": "", "pending": {}, "totals": {}, "scores": {"count": 0, "model": 0., "baseline": 0.}}
    for file in sorted(directory.glob("????-??-??.csv")):
        if file.stem <= state["day"]:
            continue
        sample, excluded = daily_sample(read_rows(file), file.stem)
        if sample:
            advance(state, file.stem, sample)
            state["excluded"] = excluded
            replace_text(path, json.dumps(state, ensure_ascii=False, sort_keys=True, indent=1) + "\n")
    if state["day"]:
        replace_text(folder / "learning.md", report(state))


if __name__ == "__main__":
    from collector import read_rows
    refresh(Path(__file__).resolve().parent / "data/observations", read_rows)
