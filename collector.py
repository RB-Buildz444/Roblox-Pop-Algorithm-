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
import learning
import research
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

EXPLORE = "https://apis.roblox.com/explore-api/v1/get-sorts"
GAMES = "https://games.roblox.com/v1/games"
TOP_CHART = "top-playing-now"
COMPARISON_CHART = "up-and-coming"
TOP_LIMIT = 25
COMPARISONS_PER_GENRE = 2
SELECTION_FIELDS = (
    "selection_group", "selection_chart", "selection_rank", "selected_at_utc",
    "selection_genre", "selection_player_count",
)
LEGACY_FIELDS = (
    "run_id", "observed_at_utc", "universe_id", "name", "description",
    "genre", "player_count", *SELECTION_FIELDS,
)
FIELDS = (*LEGACY_FIELDS, *research.NEW_FIELDS)


def retry_delay(error, attempt):
    delay = 2 ** (attempt + 1)
    header = error.headers.get("Retry-After") if isinstance(error, HTTPError) else None
    if header:
        try:
            seconds = int(header) if header.isdigit() else (
                parsedate_to_datetime(header) - datetime.now(timezone.utc)
            ).total_seconds()
            delay = max(delay, seconds)
        except (ValueError, TypeError, OverflowError):
            pass
    return delay


def get_json(endpoint, **params):
    request = Request(
        endpoint + "?" + urlencode(params),
        headers={"Accept": "application/json", "User-Agent": "RobloxPopularityResearch/1.0"},
    )
    for attempt in range(4):
        time.sleep(1)
        try:
            with urlopen(request, timeout=25) as response:
                return json.load(response)
        except (URLError, TimeoutError) as error:
            if isinstance(error, HTTPError) and error.code not in {429, 500, 502, 503, 504}:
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


def fetch_details(universe_ids):
    observations = {}
    ids = sorted(universe_ids)
    for offset in range(0, len(ids), 50):
        batch = ids[offset:offset + 50]
        games = array(get_json(GAMES, universeIds=",".join(map(str, batch))), "data")
        observed_at = utc_now()
        batch_ids = set(batch)
        for game in games:
            universe_id = game.get("id") if isinstance(game, dict) else None
            if isinstance(universe_id, str) and universe_id.isascii() and universe_id.isdecimal():
                universe_id = int(universe_id)
            if type(universe_id) is not int or universe_id not in batch_ids:
                logging.warning("Skipping a game details record outside the requested batch (ID %r)", universe_id)
                continue
            if universe_id in observations:
                logging.warning("Skipping repeated game details for universe %d", universe_id)
                continue
            genre = game.get("genre_l1") or game.get("genre")
            count = game.get("playing")
            observations[universe_id] = {
                **research.metadata(game),
                "observed_at_utc": observed_at,
                "name": game.get("name"),
                "description": game.get("description"),
                "genre": genre if genre and genre.strip().casefold() not in {"all", "na", "n/a"} else None,
                "player_count": count if type(count) is int and count >= 0 else None,
            }
    return observations


def select_games(tracked, top, comparisons, details):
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
        if existing and existing["selection_group"] != "comparison":
            continue
        if picked.get(genre, 0) < COMPARISONS_PER_GENRE:
            add(universe_id, "comparison", chart, rank)
            picked[genre] = picked.get(genre, 0) + 1
    logging.info("Same-genre comparison coverage this run: %s", picked)


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def read_rows(path):
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if tuple(reader.fieldnames or ()) not in (LEGACY_FIELDS, FIELDS):
            raise ValueError(f"Unexpected CSV header in {path}")
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"Malformed CSV row in {path}")
            yield {**dict.fromkeys(research.NEW_FIELDS, ""), **row}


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


def update_reports(directory, now):
    research.weekly_report(directory, now, read_rows)
    try:
        learning.refresh(directory, read_rows)
    except (OSError, ValueError, KeyError, TypeError, csv.Error):
        # A learning failure must not prevent GitHub Actions from saving raw data.
        logging.exception("Daily learning report could not refresh; will retry next run")
    try:
        builder_research.report(directory, now, read_rows)
    except (OSError, ValueError, KeyError, TypeError, csv.Error):
        logging.exception("Builder research report could not refresh; will retry next run")


def collect(output_dir, run_id):
    output_dir.mkdir(parents=True, exist_ok=True)
    with (output_dir / ".collector.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        tracked = {}
        previous = {}
        files = sorted(output_dir.glob("????-??-??.csv"), reverse=True)
        for index, path in enumerate(files):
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
                if index == 0:
                    tracked.setdefault(int(row["universe_id"]), {
                        field: row[field] for field in SELECTION_FIELDS
                    })

        started_at = utc_now()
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
        details = fetch_details(tracked.keys() | sources.keys())
        if not details:
            raise ValueError("Roblox returned no game details")
        select_games(tracked, top, comparisons, details)

        creators = research.creator_games(details, run_id, get_json)
        extra_ids = creators.keys() - details.keys()
        if extra_ids:
            details.update(fetch_details(extra_ids))
        for uid, source in creators.items():
            sources.setdefault(uid, (source, None))
        research.broaden(tracked, details, sources, research.moment(started_at))
        research.enrich(tracked, details, get_json)

        missing = tracked.keys() - details.keys()
        if missing:
            logging.warning("Roblox omitted details for %d tracked games: %s", len(missing), sorted(missing))
        rows = [
            {
                "run_id": run_id, "universe_id": universe_id,
                "observed_at_utc": utc_now(), **details.get(universe_id, {}), **selection,
                "chart_positions": json.dumps(positions.get(universe_id, {}), sort_keys=True),
                "changes_observed": research.observed_changes(previous.get(universe_id), details.get(universe_id)),
            }
            for universe_id, selection in sorted(tracked.items())
        ]
        path = output_dir / f"{started_at[:10]}.csv"
        write_rows(path, rows)
        update_reports(output_dir, research.moment(utc_now()))
        logging.info("Saved %d observations (%d with game details) in %s", len(rows), len(rows) - len(missing), path)
        return rows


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
