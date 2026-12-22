"""Collect repeatable snapshots of Roblox's public charts and game details."""

import argparse
import csv
import fcntl
import json
import logging
import os
import re
import sys
import tempfile
import time
import uuid

import builder_research
import game_ideas
import learning
import research
import vision
import world_research
from datetime import datetime, timedelta, timezone
from research import RateLimited, rate_limit, retry_delay
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

PROCESS_STARTED = time.monotonic()
EXPLORE = "https://apis.roblox.com/explore-api/v1/get-sorts"
GAMES = "https://games.roblox.com/v1/games"
TOP_CHART = "top-playing-now"
COMPARISON_CHART = "up-and-coming"
RETENTION_CHART = "top-revisited"
# Keyword discovery (item 12) is opt-in via this env var: the omni-search
# POST is a separate network path from the mocked get_json used in tests,
# so it is only enabled in the scheduled workflow (see collect.yml).
KEYWORD_SEARCH_ENV = "COLLECTOR_KEYWORD_SEARCH"
KEYWORD_GENRES = ("military", "fps", "social", "entertainment")
TOP_LIMIT = 25
COMPARISONS_PER_GENRE = 2
OMITTED_RETIRE_LIMIT = 5
RECENT_RUN_IDS_LIMIT = 2000
SELECTION_FIELDS = (
    "selection_group", "selection_chart", "selection_rank", "selected_at_utc",
    "selection_genre", "selection_player_count",
)
LEGACY_FIELDS = (
    "run_id", "observed_at_utc", "universe_id", "name", "description",
    "genre", "player_count", *SELECTION_FIELDS,
)
FIELDS = (*LEGACY_FIELDS, *research.NEW_FIELDS)
# Sampled weekly enrichment (badges, gamepasses, social/media, creator
# size, thumbnails) is carried forward into later rows exactly like the
# votes/icons above, so a value collected on the weekly run does not
# vanish from the next day's rows.
SAMPLED_ENRICHMENT_FIELDS = (
    "badge_count", "top_badges", "gamepass_count", "gamepass_min_price",
    "gamepass_max_price", "gamepass_names", "social_links", "has_video",
    "creator_member_count", "creator_age_days", "thumbnail_colors",
    "thumbnail_brightness", "thumbnail_dominant_color",
)
ENRICHMENT_FIELDS = ("upvotes", "downvotes", "icon_url", "thumbnail_urls") + SAMPLED_ENRICHMENT_FIELDS

def get_json(endpoint, **params):
    request = Request(
        endpoint + "?" + urlencode(params),
        headers={"Accept": "application/json", "User-Agent": "RobloxPopularityResearch/1.0"},
    )
    for attempt in range(4):
        time.sleep(3 if endpoint == GAMES else 1)
        try:
            with urlopen(request, timeout=25) as response:
                return json.load(response)
        except (URLError, TimeoutError) as error:
            if isinstance(error, HTTPError):
                if error.code == 429:
                    raise rate_limit(endpoint, error, attempt) from error
                if error.code not in {500, 502, 503, 504}:
                    raise
            if attempt == 3:
                raise
            delay = retry_delay(error, attempt)
            if delay > 90:
                raise RuntimeError(f"Server requested a {delay:.0f}s retry delay; ending run") from error
            logging.warning("%s failed (%s); retrying in %.0fs", endpoint, error, delay)
            time.sleep(delay)


def array(payload, field):
    if not isinstance(payload, dict) or not isinstance(payload.get(field), list):
        raise ValueError(f"Roblox response lacks a {field!r} array")
    return payload[field]


def ranked_games(chart):
    games = {}
    for rank, game in enumerate(array(chart, "games"), 1):
        universe_id = game.get("universeId")
        if type(universe_id) is not int or universe_id <= 0:
            raise ValueError("Invalid universe ID in chart response")
        if not game.get("isSponsored"):
            games.setdefault(universe_id, rank)
    return games


def fetch_details(universe_ids, saved_batch=None):
    observations = {}
    ids = sorted(universe_ids)
    for offset in range(0, len(ids), 50):
        batch = ids[offset:offset + 50]
        games = array(get_json(GAMES, universeIds=",".join(map(str, batch))), "data")
        observed_at = utc_now()
        batch_ids = set(batch)
        batch_details = {}
        outside_batch = []
        for game in games:
            universe_id = game.get("id") if isinstance(game, dict) else None
            if isinstance(universe_id, str) and universe_id.isascii() and universe_id.isdecimal():
                universe_id = int(universe_id)
            if type(universe_id) is not int or universe_id not in batch_ids:
                outside_batch.append(universe_id)
                continue
            if universe_id in batch_details:
                logging.warning("Skipping repeated game details for universe %d", universe_id)
                continue
            genre = game.get("genre_l1") or game.get("genre")
            count = game.get("playing")
            batch_details[universe_id] = {
                **research.metadata(game),
                "observed_at_utc": observed_at,
                "name": game.get("name"),
                "description": game.get("description"),
                "genre": genre if genre and genre.strip().casefold() not in {"all", "na", "n/a"} else None,
                "player_count": count if type(count) is int and count >= 0 else None,
            }
        if outside_batch:
            logging.warning(
                "Skipped %d game details records outside the requested batch (IDs: %r)",
                len(outside_batch),
                outside_batch[:10],
            )
        observations.update(batch_details)
        if saved_batch is not None:
            saved_batch(batch, batch_details)
    return observations


def select_games(tracked, top, comparisons, details, retention=None):
    def add(universe_id, group, chart, rank):
        game = details.get(universe_id, {})
        tracked.setdefault(universe_id, dict(zip(SELECTION_FIELDS, (
            group, chart, rank, game.get("observed_at_utc") or utc_now(),
            game.get("genre"), game.get("player_count"),
        ))))

    minimum_top_counts = {}
    top_ids = list(top)[:TOP_LIMIT]
    for universe_id in top_ids:
        add(universe_id, "popular", TOP_CHART, top[universe_id])
        game = details.get(universe_id, {})
        genre, count = game.get("genre"), game.get("player_count")
        if genre and count is not None:
            minimum_top_counts[genre] = min(count, minimum_top_counts.get(genre, count))

    # Prefer the Up-and-Coming chart, then the lower positions of Top Playing Now.
    candidates = {universe_id: (COMPARISON_CHART, rank) for universe_id, rank in comparisons.items()}
    for universe_id, rank in (retention or {}).items():
        candidates.setdefault(universe_id, (RETENTION_CHART, rank))
    for universe_id, rank in top.items():
        candidates.setdefault(universe_id, (TOP_CHART, rank))
    picked = {}
    for universe_id, (chart, rank) in candidates.items():
        if universe_id in top_ids:
            continue
        game = details.get(universe_id, {})
        genre, count = game.get("genre"), game.get("player_count")
        if genre not in minimum_top_counts or count is None or count >= minimum_top_counts[genre]:
            continue
        existing = tracked.get(universe_id)
        if existing and existing["selection_group"] not in {"comparison", "retention"}:
            continue
        if picked.get(genre, 0) < COMPARISONS_PER_GENRE:
            # Item 4: games arriving via the top-revisited chart are a
            # retention cohort, distinct from up-and-coming comparisons.
            group = "retention" if chart == RETENTION_CHART else "comparison"
            add(universe_id, group, chart, rank)
            picked[genre] = picked.get(genre, 0) + 1
    logging.info("Same-genre comparison coverage this run: %s", picked)


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def read_rows(path):
    """Read a daily CSV, tolerating older headers (item 13).

    Files written before the schema-2 columns existed have a header
    that is a subset of FIELDS; missing columns are filled with "".
    Any header that is not a subset of FIELDS, or that lacks the legacy
    columns, is still rejected as malformed.
    """
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = tuple(reader.fieldnames or ())
        if not set(LEGACY_FIELDS) <= set(fieldnames) or not set(fieldnames) <= set(FIELDS):
            raise ValueError(f"Unexpected CSV header in {path}")
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"Malformed CSV row in {path}")
            yield {**dict.fromkeys(FIELDS, ""), **row}


def write_rows(path, rows):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", dir=path.parent,
            prefix=".observations-", delete=False,
        ) as handle:
            temporary = Path(handle.name)
            writer = csv.DictWriter(handle, FIELDS)
            writer.writeheader()
            if path.exists():
                writer.writerows(read_rows(path))
            writer.writerows(rows)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _cached_reader(reader):
    cache = {}

    def load(path):
        key = str(path)
        if key not in cache:
            cache[key] = list(reader(path))
        return ({**row} for row in cache[key])

    return load


def update_reports(directory, now, *, cooldown=False):
    cached_rows = _cached_reader(read_rows)
    try:
        research.weekly_report(directory, now, cached_rows)
    except (OSError, ValueError, KeyError, TypeError, csv.Error):
        logging.exception("Weekly report could not refresh; will retry next run")
    try:
        learning.refresh(directory, cached_rows)
    except (OSError, ValueError, KeyError, TypeError, csv.Error):
        # A learning failure must not prevent GitHub Actions from saving raw data.
        logging.exception("Daily learning report could not refresh; will retry next run")
    try:
        builder_research.report(directory, now, cached_rows)
    except (OSError, ValueError, KeyError, TypeError, csv.Error):
        logging.exception("Builder research report could not refresh; will retry next run")
    # Thumbnail vision is opt-in (COLLECTOR_VISION, set by the workflow)
    # and fail-soft inside vision.refresh: it never blocks collection.
    if not cooldown:
        vision.refresh(directory, cached_rows)
    try:
        world_research.report(directory, now, cached_rows)
    except Exception:
        logging.exception("World Builder research could not refresh; will retry next run")
    # Reserve time for both model calls and the workflow's final push.
    if os.getenv("GITHUB_ACTIONS") and time.monotonic() - PROCESS_STARTED > 20 * 60:
        logging.warning("Deferring idea generation after a long collection")
        return
    try:
        game_ideas.publish(directory, now, cached_rows)
    except Exception:  # Optional model or malformed report must not lose observations.
        logging.exception("Game idea pool could not refresh; will retry next run")


def _record_recent_run(state, run_id):
    recent = [rid for rid in state.get("recent_runs", []) if rid != run_id]
    recent.append(run_id)
    state["recent_runs"] = recent[-RECENT_RUN_IDS_LIMIT:]


def collect(output_dir, run_id):
    output_dir.mkdir(parents=True, exist_ok=True)
    with (output_dir / ".collector.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        tracked = {}
        previous = {}
        files = sorted(output_dir.glob("????-??-??.csv"), reverse=True)
        state_path = output_dir / "collection-state.json"
        state = json.loads(state_path.read_text()) if state_path.exists() else {}
        if state.get("resume_after") and research.moment(utc_now()) < research.moment(state["resume_after"]):
            report_pause(f"Roblox rate limit. Collection can resume after {state['resume_after']}.")
            return []
        recent_runs = set(state.get("recent_runs") or ())
        if run_id in recent_runs:
            logging.info("Run %s is already recorded in collection-state.json", run_id)
            if files:
                last = max(r["observed_at_utc"] for r in read_rows(files[0]))
                update_reports(output_dir, research.moment(last))
            return []
        # Skip scanning older daily CSVs once the run-ID index is initialized.
        scan_files = files[:2] if recent_runs else files
        omitted_counts = state.get("omitted_counts") or {}
        for index, path in enumerate(scan_files):
            for row in read_rows(path):
                if row["run_id"] == run_id:
                    logging.info("Run %s is already in %s", run_id, path)
                    # Rebuild the report after an interrupted write, using the latest saved data.
                    last = max(r["observed_at_utc"] for r in read_rows(files[0]))
                    update_reports(output_dir, research.moment(last))
                    return []
                # Each successful run includes the complete tracked cohort.
                uid = int(row["universe_id"])
                if index <= 1 and row["name"]:
                    prior = previous.get(uid)
                    if prior is None or row["observed_at_utc"] >= prior["observed_at_utc"]:
                        previous[uid] = row
                if index == 0 and omitted_counts.get(str(uid), 0) < OMITTED_RETIRE_LIMIT:
                    tracked.setdefault(uid, {
                        field: row[field] for field in SELECTION_FIELDS
                    })

        return collect_snapshot(output_dir, run_id, tracked, previous, state)


def discovery_charts():
    payload = get_json(EXPLORE, device="computer", country="all", sessionId=str(uuid.uuid4()))
    charts = {chart.get("sortId"): chart for chart in array(payload, "sorts")}
    if TOP_CHART not in charts:
        raise ValueError("Roblox response is missing the Top Playing Now chart")
    top = ranked_games(charts[TOP_CHART])
    if not top:
        raise ValueError("Top Playing Now has no eligible games")
    comparisons = {}
    if COMPARISON_CHART in charts:
        comparisons = ranked_games(charts[COMPARISON_CHART])
    # Item 4: promote the top-revisited chart (a retention signal) as a
    # second comparison pool. Up-and-coming ranks win where a game is in
    # both charts; top-revisited-only games enter as "retention" picks.
    retention = {}
    if RETENTION_CHART in charts:
        retention = ranked_games(charts[RETENTION_CHART])
    if not comparisons:
        logging.warning("No eligible Up-and-Coming games; using lower ranks of Top Playing Now")
    # Other game charts add genre-specific and less visible discovery sources.
    chart_ranks = {TOP_CHART: top, COMPARISON_CHART: comparisons}
    for name, chart in charts.items():
        if (name and name not in chart_ranks and isinstance(chart.get("games"), list)
                and all(isinstance(g, dict) and type(g.get("universeId")) is int
                        and g["universeId"] > 0 for g in chart["games"])):
            chart_ranks[name] = ranked_games(chart)
    sources = {}
    positions = {}
    for name, ranks in chart_ranks.items():
        for uid, rank in ranks.items():
            sources.setdefault(uid, (name, rank))
            positions.setdefault(uid, {})[name] = rank
    return top, comparisons, sources, positions, retention


def checkpoint_details(ids, pending, save):
    details = {int(uid): game for uid, game in pending["details"].items()}
    fetched = set(pending["fetched"])

    def save_batch(batch, games):
        fetched.update(batch)
        details.update(games)
        pending["fetched"] = sorted(fetched)
        pending["details"] = details
        save()

    fetch_details(set(ids) - fetched, save_batch)
    return details


def collect_snapshot(directory, run_id, tracked, previous, state):
    state_path = directory / "collection-state.json"

    def save():
        learning.replace_text(state_path, json.dumps(state, ensure_ascii=False, separators=(",", ":")) + "\n")

    state.pop("resume_after", None)
    pending = state.get("pending")
    if pending:
        # Recover if the process stopped after the CSV write but before clearing the checkpoint.
        snapshot = directory / f"{pending['started_at'][:10]}.csv"
        if snapshot.exists() and any(row["run_id"] == pending["run_id"] for row in read_rows(snapshot)):
            if "charts" in pending:
                state["last_discovery"] = snapshot.stem
            del state["pending"]
            save()
            pending = None
    if pending is None:
        pending = {"run_id": run_id, "started_at": utc_now(), "details": {}, "fetched": []}
        state["pending"] = pending
    started_at = pending["started_at"]
    day = research.moment(started_at).date()
    discover = not tracked or state.get("last_discovery") != day.isoformat()
    research_week = day.strftime("%G-W%V")
    research_due = state.get("last_research_week") != research_week
    original_ids = set(tracked)

    try:
        if discover:
            if "charts" not in pending:
                pending["charts"] = discovery_charts()
                save()
            top, comparisons, sources, positions, retention = (
                {int(uid): value for uid, value in mapping.items()} for mapping in pending["charts"]
            )
        else:
            sources = {}
            positions = {}
            retention = {}

        details = checkpoint_details(tracked.keys() | sources.keys(), pending, save)
        if not details:
            raise ValueError("Roblox returned no game details")
        if discover:
            select_games(tracked, top, comparisons, details, retention)
            # Item 12: keyword discovery for genres the charts under-serve.
            # Opt-in via COLLECTOR_KEYWORD_SEARCH (set in collect.yml);
            # it is a separate POST path, so it stays off in unit tests.
            if os.environ.get(KEYWORD_SEARCH_ENV) == "1":
                try:
                    for uid, source in research.keyword_search(KEYWORD_GENRES).items():
                        sources.setdefault(uid, (source, None))
                    # Fetch details for the keyword-discovered games so
                    # broaden() can actually select from them this run.
                    details.update(checkpoint_details(set(sources) - set(details), pending, save))
                except RateLimited as error:
                    record_cooldown(state, error)
                    report_pause(f"{error} Keyword discovery deferred. Saving core observations.")
                except Exception as err:  # noqa: BLE001 - optional source
                    logging.warning("Optional keyword discovery unavailable: %s", err)
        if discover and research_due and not state.get("resume_after"):
            try:
                if "creator_sources" not in pending:
                    pending["creator_sources"] = research.creator_games(details, pending["run_id"], get_json)
                    save()
                creators = {int(uid): source for uid, source in pending["creator_sources"].items()}
            except RateLimited as error:
                record_cooldown(state, error)
                report_pause(f"{error} Core observations are complete. Creator research was deferred.")
                creators = {}
            if creators:
                details = checkpoint_details(creators, pending, save)
                for uid, source in creators.items():
                    sources.setdefault(uid, (source, None))
        if discover:
            research.broaden(tracked, details, sources, research.moment(started_at))
    except RateLimited as error:
        record_cooldown(state, error)
        save()
        report_pause(f"{error} Saved {len(pending['details'])} game records. The next eligible run will resume.")
        return []

    # Only fresh API responses can satisfy the weekly refresh. Merge
    # previous enrichment after the success check, including on cooldown.
    enrichment_ids = set(tracked) if research_due else tracked.keys() - original_ids
    if not state.get("resume_after"):
        try:
            if enrichment_ids:
                research.enrich({uid: tracked[uid] for uid in enrichment_ids}, details, get_json)
            if research_due:
                # Items 5-8, 14: weekly sampled enrichment. Every call is
                # optional — a failure only logs a warning inside the
                # helper and leaves the fields blank.
                # Sample only tracked games: details also holds untracked
                # creator-catalog games whose values would be discarded
                # when rows are built.
                sample = research.top_sample_ids({uid: details[uid] for uid in tracked if uid in details})
                research.enrich_badges(details, get_json, sample)
                research.enrich_gamepasses(details, get_json, sample)
                research.enrich_media(details, get_json, sample)
                research.enrich_creators(details, get_json, sample, now=research.moment(started_at))
                research.analyze_thumbnails(details, sample_ids=sample)
                populated = {
                    field: sum(1 for uid in sample
                               if details.get(uid, {}).get(field) not in (None, ""))
                    for field in SAMPLED_ENRICHMENT_FIELDS
                }
                # A sampled count of zero is valid, an absent field is not.
                succeeded = any(
                    populated[field] > 0
                    for field in SAMPLED_ENRICHMENT_FIELDS if field != "has_video")
                logging.info(
                    "Weekly enrichment: sampled %d games; populated %s; "
                    "missing badge/gamepass counts %s",
                    len(sample), populated,
                    {field: len(sample) - populated[field]
                     for field in ("badge_count", "gamepass_count")})
                if succeeded:
                    state["last_research_week"] = research_week
                else:
                    # A failed week must not count as done, or the
                    # enrichment would stay empty until next week.
                    logging.warning(
                        "Weekly enrichment produced no values; week %s will retry on the next run",
                        research_week)
        except RateLimited as error:
            record_cooldown(state, error)
            report_pause(f"{error} Core observations are complete. Optional research was deferred.")

    for uid, game in details.items():
        fresh_passes = "gamepass_count" in game
        for field in ENRICHMENT_FIELDS:
            if fresh_passes and field.startswith("gamepass_"):
                continue
            if previous.get(uid, {}).get(field):
                game.setdefault(field, previous[uid][field])
    missing = tracked.keys() - details.keys()
    omitted_counts = dict(state.get("omitted_counts") or {})
    for uid in tracked:
        key = str(uid)
        if uid in missing:
            omitted_counts[key] = omitted_counts.get(key, 0) + 1
        elif key in omitted_counts:
            del omitted_counts[key]
    if omitted_counts:
        state["omitted_counts"] = omitted_counts
    else:
        state.pop("omitted_counts", None)
    if missing:
        newly_retired = sorted(uid for uid in missing if omitted_counts.get(str(uid), 0) >= OMITTED_RETIRE_LIMIT)
        logging.warning("Roblox omitted details for %d tracked games: %s", len(missing), sorted(missing))
        if newly_retired:
            logging.info("Retiring %d persistently omitted games from future snapshots: %s",
                         len(newly_retired), newly_retired)
    rows = []
    for universe_id, selection in sorted(tracked.items()):
        current = details.get(universe_id, {})
        game = {**previous.get(universe_id, {}), **current}
        if current.get("player_count") is None:
            game["player_count"] = None
        # Item 2/10/13: derived rates, quality cohort and schema version.
        rates = research.derived_rates(game, research.moment(started_at))
        row = {
            "run_id": pending["run_id"], "universe_id": universe_id,
            "observed_at_utc": started_at, **current, **selection,
            "chart_positions": (json.dumps(positions.get(universe_id, {}), sort_keys=True) if discover
                                else previous.get(universe_id, {}).get("chart_positions") or "{}"),
            "changes_observed": research.observed_changes(previous.get(universe_id), current),
            "schema_version": research.SCHEMA_VERSION,
            "quality_cohort": research.quality_cohort(game, research.moment(started_at)),
        }
        for field, value in rates.items():
            if value is not None:
                row[field] = value
        rows.append(row)
    path = directory / f"{day.isoformat()}.csv"
    write_rows(path, rows)
    if discover:
        state["last_discovery"] = day.isoformat()
    _record_recent_run(state, pending["run_id"])
    del state["pending"]
    save()
    update_reports(directory, research.moment(utc_now()), cooldown=bool(state.get("resume_after")))
    archive_old_files(directory, day)
    logging.info("Saved %d observations (%d with game details) in %s", len(rows), len(rows) - len(missing), path)
    return rows


def archive_old_files(directory, reference_date, keep_days=30):
    """Item 13: move daily CSVs older than ``keep_days`` to ``archive/``.

    Never deletes data and never touches recent files: only files whose
    date is strictly older than ``reference_date - keep_days`` move.
    Returns the list of moved paths.
    """
    cutoff = reference_date - timedelta(days=keep_days)
    moved = []
    folder = directory / "archive"
    for path in sorted(directory.glob("????-??-??.csv")):
        try:
            file_date = datetime.strptime(path.stem, "%Y-%m-%d").date()
        except ValueError:
            continue
        if file_date < cutoff:
            folder.mkdir(exist_ok=True)
            target = folder / path.name
            path.replace(target)
            moved.append(target)
    if moved:
        logging.info("Archived %d observation files older than %s", len(moved), cutoff)
    return moved


def record_cooldown(state, error):
    state["resume_after"] = (research.moment(utc_now()) + timedelta(seconds=error.wait_seconds)).isoformat(
        timespec="milliseconds"
    )


def report_pause(message):
    logging.warning("%s", message)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a") as handle:
            handle.write(f"### Roblox collection rate limit\n\n{message}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).resolve().parent / "data/observations")
    parser.add_argument("--run-id", help="Reuse this ID to retry the same snapshot")
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    slot = now.replace(hour=now.hour // 6 * 6, minute=0, second=0, microsecond=0)
    github_id = os.environ.get("GITHUB_RUN_ID")
    run_id = args.run_id or (f"github-{github_id}" if github_id else f"local-{slot:%Y%m%dT%HZ}")
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", run_id):
        parser.error("run ID must have 1–128 letters, digits, periods, underscores, or hyphens")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        collect(args.output_dir, run_id)
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError, csv.Error) as error:
        logging.error("Collection failed: %s", error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
