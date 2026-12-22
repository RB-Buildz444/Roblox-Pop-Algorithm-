"""Learn from one comparable public snapshot per day, with next-day scoring."""
import json
import re
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from research import age_band, derived_rates, feature_tags, moment, player_band, quality_cohort

# Use the first eligible run starting in this UTC window. This avoids giving games
# sampled more often extra weight. Missing days never become zero-player days.
# Half-hourly cron runs fall in this window.
WINDOW = ("17:00", "20:00")
ACTION = r"\b(catch|cast|feed|raise|fish|grow|build|decorate|explore|race|solve|fight|trade|collect|craft|survive|compete|defend|drive|jump)\b"
REWARD = r"\b(earn|unlock|gain|obtain|win|rewarded with|rewards? include)\b"
GOAL = r"\b(to unlock|to upgrade|to access|to reach|to buy|to become|to open|in order to)\b"
BOILERPLATE_PROMO = re.compile(r"join (?:the|our) (?:\S+\s+){0,3}group|free exclusive", re.I)


def evidence(description):
    parts = re.split(r"\n+|(?<=[.!?])\s+", description)
    def excerpt(pattern, skip_promo=False):
        for part in parts:
            if skip_promo and BOILERPLATE_PROMO.search(part):
                continue
            match = re.search(pattern, part, re.I)
            if match and "http" not in part.lower():
                start = max(0, match.start() - 45)
                return ("…" if start else "") + part[start:start + 155].strip() + (
                    "…" if len(part) > start + 155 else "")
        return ""
    return {
        "action": excerpt(ACTION),
        "reward": excerpt(REWARD, skip_promo=True),
        "goal": excerpt(GOAL, skip_promo=True),
    }


def daily_sample(rows, day):
    """One comparable snapshot per day.

    Item 3: the old code excluded runs whose id started
    ``github-half-hour-``. That exclusion is removed: half-hourly runs
    were real snapshots, and on 2026-12-05 they were most of the day's
    data. All runs are now eligible; the window does the sampling.
    Exclude abandoned games and classify new games by creation date.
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
        updated_days = None
        if row.get("updated_utc"):
            try:
                updated_days = max(0, (when - moment(row["updated_utc"])).days)
            except (TypeError, ValueError):
                updated_days = None
        sample[row["universe_id"]] = dict(
            name=row["name"], genre=row["genre"] or "Unknown", count=count,
            size=player_band(count), age=band, tags=tags.split("|") if tags else [],
            seen=row["observed_at_utc"], cohort=cohort, updated_days=updated_days,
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


# Breakout forecast: for games under 1,000 players, will the count reach
# 1,000 within 7 days? Same bucket-probability style as the next-day
# forecast, but the model buckets use better inputs than description
# words alone: recent momentum, update recency, like ratio, and the
# advertised feature tags. The baseline stays genre + starting size
# band, and both are scored honestly when each 7-day outcome matures.
BREAKOUT_THRESHOLD = 1000
BREAKOUT_HORIZON_DAYS = 7


def breakout_state(state):
    return state.setdefault("breakout", {
        "version": 2, "incomplete": 0,
        "totals": {}, "scores": {"count": 0, "model": 0., "baseline": 0.},
        "crossed": 0, "history": {}, "watchlist": []})


def momentum_band(game):
    """Recent growth, from yesterday's comparable snapshot when known."""
    start = game.get("start")
    if not start:
        return "unknown"
    ratio = game["count"] / start
    if ratio >= 1.5:
        return "surging"
    if ratio >= 1.1:
        return "growing"
    if ratio >= 0.9:
        return "flat"
    return "falling"


def update_band(game):
    days = game.get("updated_days")
    if days is None:
        return "unknown"
    return "week" if days <= 7 else "month" if days <= 30 else "older"


def rating_band(game):
    ratio = game.get("like_ratio")
    if ratio is None:
        return "unknown"
    return "liked" if ratio >= 0.8 else "mixed" if ratio >= 0.5 else "disliked"


def proximity_band(game):
    """Distance to the threshold: 900 needs a nudge, 90 needs a miracle."""
    count = game["count"]
    return "near" if count >= 500 else "mid" if count >= 100 else "far"


def breakout_groups(game):
    group = ("breakout", game["genre"], game["size"])
    buckets = [key("breakout-proximity", proximity_band(game)),
               key("breakout-momentum", momentum_band(game)),
               key("breakout-update", update_band(game)),
               key("breakout-rating", rating_band(game))]
    buckets += [key("breakout-tag", tag) for tag in game["tags"]]
    return key(*group), buckets


def _previous_breakout_predict(game, totals):
    group, buckets = breakout_groups(game)
    overall = probability(totals, "breakout-all", 0.05)
    baseline = probability(totals, group, overall)
    core = buckets[:4]
    tags = buckets[4:]
    estimates = [probability(totals, bucket, baseline) for bucket in core]
    if tags:
        tag_mean = sum(probability(totals, tag, baseline) for tag in tags) / len(tags)
        estimates.append(tag_mean)
    return sum(estimates) / len(estimates), baseline


def _distance_group(game):
    # Split the broad 100-499 and 500-999 groups, pooling across genres.
    # Keep the existing coarse buckets so old training data remains useful.
    band = sum(game["count"] >= boundary for boundary in (100, 250, 500, 750, 900))
    return key("breakout-distance", band)


def _warmup_counts(history, day):
    """Provisional crossings over elapsed days, never stored as outcomes.

    Use one record per open forecast with every elapsed day present.
    A short window can undercount eventual hits. Give it less weight
    than a full window and stop using it as soon as that group matures.
    """
    counts = {}
    now = date.fromisoformat(day)
    for origin, games in history.items():
        elapsed = (now - date.fromisoformat(origin)).days
        if not 0 < elapsed < BREAKOUT_HORIZON_DAYS:
            continue
        for old in games.values():
            if old.get("observations", 0) != elapsed:
                continue
            weight = elapsed / BREAKOUT_HORIZON_DAYS
            for group in (proximity_band(old), _distance_group(old)):
                pair = counts.setdefault(group, [0., 0.])
                pair[0] += weight * int(old.get("hit", False))
                pair[1] += weight
    return counts


def _breakout_forecasts(game, totals, warmup):
    previous, baseline = _previous_breakout_predict(game, totals)
    # Distance drives the estimate. Shrink a sparse sub-band towards
    # its wider band, and keep a quarter of the previous feature model.
    # Only fall back to warmup for a band that has no mature rows yet,
    # so fine distance bands (e.g. 750-899 vs 900-999) still separate
    # once the coarse proximity band matures.
    warmup = warmup or {}
    band = proximity_band(game)
    coarse = key("breakout-proximity", band)
    fine = _distance_group(game)
    if totals.get(coarse, (0, 0))[1]:
        coarse_estimate = probability(totals, coarse, baseline)
    else:
        coarse_estimate = probability(warmup, band, baseline)
    if totals.get(fine, (0, 0))[1]:
        estimate = probability(totals, fine, coarse_estimate)
    else:
        estimate = probability(warmup, fine, coarse_estimate)
    return (3 * estimate + previous) / 4, previous, baseline


def breakout_predict(game, totals, warmup=None):
    prediction, _, baseline = _breakout_forecasts(game, totals, warmup)
    return prediction, baseline


def advance_breakout(state, day, sample):
    breakout = breakout_state(state)
    history = breakout["history"]
    totals, scores = breakout["totals"], breakout["scores"]
    # Each forecast follows seven comparable daily samples. A confirmed hit
    # survives a later dip or missing day. Gaps alone never imply failure.
    mature_day = (date.fromisoformat(day) - timedelta(days=BREAKOUT_HORIZON_DAYS)).isoformat()
    for origin in sorted(list(history)):
        if origin >= day:
            continue
        forecasts = history[origin]
        for uid, old in forecasts.items():
            if origin >= mature_day and uid in sample:
                old["observations"] = old.get("observations", 0) + 1
                if sample[uid]["count"] >= BREAKOUT_THRESHOLD:
                    old["hit"] = True
            if origin > mature_day:
                continue
            outcome = int(old.get("hit", False))
            if not outcome and old.get("observations", 0) < BREAKOUT_HORIZON_DAYS:
                breakout["incomplete"] += 1
                continue
            scores["count"] += 1
            breakout["crossed"] += outcome
            scores["model"] += (old["prediction"] - outcome) ** 2
            scores["baseline"] += (old["baseline"] - outcome) ** 2
            # Pending predictions from the previous version keep their
            # original scores and never enter the new paired comparison.
            if "previous_prediction" in old:
                paired = breakout.setdefault("paired_scores", {
                    "count": 0, "model": 0., "previous": 0., "baseline": 0.})
                paired["count"] += 1
                for field, label in (("prediction", "model"), ("previous_prediction", "previous"),
                                     ("baseline", "baseline")):
                    paired[label] += (old[field] - outcome) ** 2
            group, buckets = breakout_groups(old)
            for bucket in ["breakout-all", group, *buckets, _distance_group(old)]:
                pair = totals.setdefault(bucket, [0, 0])
                pair[0] += outcome
                pair[1] += 1
        if origin <= mature_day:
            del history[origin]
    # Record today's eligible games with fresh predictions. Momentum
    # (start/delta/streak) was filled in by advance() from yesterday.
    warmup = _warmup_counts(history, day)
    today = {}
    for uid, game in sample.items():
        if 0 < game["count"] < BREAKOUT_THRESHOLD:
            prediction, previous, baseline = _breakout_forecasts(game, totals, warmup)
            today[uid] = dict(
                name=game["name"], genre=game["genre"], count=game["count"],
                size=game["size"], tags=game["tags"], cohort=game["cohort"],
                like_ratio=game.get("like_ratio"), updated_days=game.get("updated_days"),
                start=game.get("start"), delta=game.get("delta"),
                streak=game.get("streak", 0),
                prediction=prediction, baseline=baseline, previous_prediction=previous)
    history[day] = today
    breakout["watchlist"] = [
        dict(uid=uid, **{field: game[field] for field in
                         ("name", "genre", "count", "delta", "streak", "prediction")})
        for uid, game in sorted(today.items(),
                                key=lambda item: (-round(item[1]["prediction"], 10),
                                                  -item[1]["streak"], -(item[1]["delta"] or 0),
                                                  -item[1]["count"], item[0]))[:10]]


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
    advance_breakout(state, day, sample)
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
                     ".")
        lines.append("")
    lines += [
             "Forecast question: will this game have more concurrent players in tomorrow’s comparable snapshot?", "",
             f"Next-day forecasts checked: {scores['count']:,} game-days."]
    if scores["count"]:
        n = scores["count"]
        lines.append(f"Average squared probability error (lower is better): "
                     f"{scores['model']/n:.4f} with advertised features, "
                     f"{scores['baseline']/n:.4f} using only genre and starting player band.")
    breakout = state.get("breakout") or {}
    bscores = breakout.get("scores") or {"count": 0}
    lines += ["", "## Breakout watchlist", "",
              f"Forecast question: for games under {BREAKOUT_THRESHOLD:,} players, "
              f"will the count reach {BREAKOUT_THRESHOLD:,} within {BREAKOUT_HORIZON_DAYS} days? "
              "Uses distance to 1,000, recent momentum, update recency, like ratio, genre and advertised features.", "",
              f"Breakout forecasts checked: {bscores['count']:,} game-weeks"
              + (f", {breakout.get('crossed', 0):,} crossed." if bscores["count"] else ".")]
    lines.append("Uses the next seven daily samples. A single observed crossing counts. "
                 f"Incomplete windows without a confirmed crossing excluded: {breakout.get('incomplete', 0):,}.")
    if bscores["count"]:
        n = bscores["count"]
        lines.append(f"Average squared probability error (lower is better): "
                     f"{bscores['model']/n:.4f} for forecasts as issued, "
                     f"{bscores['baseline']/n:.4f} using only genre and starting player band.")
    paired = breakout.get("paired_scores", {})
    if paired.get("count"):
        n = paired["count"]
        lines.append(f"Same {n:,} completed forecasts since the update, lower error is better. "
                     f"Distance model {paired['model']/n:.5f}, "
                     f"previous model {paired['previous']/n:.5f}, "
                     f"genre and size baseline {paired['baseline']/n:.5f}.")
    else:
        lines.append("Waiting for the first completed seven-day forecast with the distance model. "
                     "Earlier results are excluded from the comparison.")
    watchlist = breakout.get("watchlist") or []
    if watchlist:
        lines.append("")
        for game in watchlist:
            momentum = (f", {game['delta']:+,} yesterday" if game.get("delta") is not None else "")
            lines.append(f"- **{clean(game['name'])}** ({game['uid']}, {clean(game['genre'])}): "
                         f"{game['count']:,} players{momentum}; "
                         f"{game['prediction']:.0%} chance to cross {BREAKOUT_THRESHOLD:,} "
                         f"within {BREAKOUT_HORIZON_DAYS} days.")
    else:
        lines.append("No games under the threshold in the latest sample.")
    lines += ["", "## Smaller games gaining players", "",
              "Up to three per genre with a starting count of 1–999 and at least two consecutive daily gains. "
              "Ranked by latest absolute gain. Quotes are hints from the public description. "
              "A game can mention an action and a reward without linking them.", ""]
    rising = defaultdict(list)
    for uid, g in sample.items():
        if g.get("streak", 0) >= 2 and 10 <= g["start"] < 1000 and g.get("delta", 0) >= 5:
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
    files = sorted(directory.glob("????-??-??.csv"))
    # Migrate only breakout learning. Keep existing next-day scores and
    # other state, and never replay future rows into an earlier prediction.
    changed = False
    if state["day"] and state.get("breakout", {}).get("version") != 2:
        replay = {"day": "", "pending": {}, "totals": {},
                  "scores": {"count": 0, "model": 0., "baseline": 0.}}
        for file in files:
            if file.stem <= state["day"]:
                sample, _ = daily_sample(read_rows(file), file.stem)
                if sample:
                    advance(replay, file.stem, sample)
        if replay["day"] == state["day"]:
            state["breakout"] = replay["breakout"]
            changed = True
        else:
            raise ValueError("Cannot reconstruct breakout history through the latest saved day")
    for file in files:
        if file.stem <= state["day"]:
            continue
        sample, excluded = daily_sample(read_rows(file), file.stem)
        if sample:
            advance(state, file.stem, sample)
            state["excluded"] = excluded
            changed = True
    if changed:
        replace_text(path, json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")
    if state["day"]:
        replace_text(folder / "learning.md", report(state))


if __name__ == "__main__":
    from collector import read_rows
    refresh(Path(__file__).resolve().parent / "data/observations", read_rows)
