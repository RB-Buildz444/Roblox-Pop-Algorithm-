# Roblox popularity research collector

This project studies what makes roblox games popular.

This collector takes snapshots of Roblox experiences so their popularity and metadata can be studied over time. It uses Python 3.10+ on Linux and the standard library.

## Run from your phone

1. Once the workflow is on the repository's default branch, open the repository in your phone's browser and go to **Actions → Collect Roblox observations**. If the mobile view hides the controls, request the desktop site.
2. Tap **Run workflow**, select the default branch, and tap **Run workflow** again. You need write access. The workflow is scheduled at 17 and 47 minutes past every hour. GitHub may delay scheduled runs.
3. Open the run to see its status, counts, and any errors. After it succeeds, look on the default branch under [data/observations](data/observations) for `YYYY-MM-DD.csv`. The filename uses the UTC date when collection started. The run log gives the exact file.

The workflow uses a standard GitHub-hosted Ubuntu runner, which is free for public repositories, and the built-in `GITHUB_TOKEN`. Repository settings and branch rules must permit that token to push to the default branch. If a push fails, check the run log and re-run the failed job after resolving the cause. The collector uses the same run ID on retries. GitHub may disable schedules for a public repository after 60 days without activity.

## What the sample represents

- Roblox's [Explore endpoint](https://apis.roblox.com/explore-api/v1/get-sorts) supplies **Top Playing Now** and **Up-and-Coming**. The collector sends `country=all`, `device=computer`, and a random session ID. Roblox can return a broader scope, as indicated by its chart subtitle. The first 25 distinct, non-sponsored experiences in Top Playing Now are eligible for the popular cohort.
- The collector takes up to two comparison experiences per represented genre per run. It tries Up-and-Coming in response order, then lower positions of Top Playing Now. A comparison must have a known player count strictly below the lowest known count among that run's top picks in the same genre. If no match is available, that genre may have fewer or no comparisons. These are chart-based selections and do not represent the full Roblox catalog.
- Roblox's [Games endpoint](https://games.roblox.com/v1/games) supplies metadata and current player counts in batches. Both endpoints responded without login, cookies, an API key, or payment in the live test. Chart availability and membership can change.
- Each row includes a stable `universe_id`, a UTC observation timestamp, name, description, genre (modern genre when available, otherwise a specific legacy genre), and current player count. Empty fields mean unavailable. `0` means Roblox reported zero players. If Roblox omits a tracked universe, its row still records the observation attempt and its game fields are blank.
- The `selection_*` columns and `selected_at_utc` preserve the first selection group, source chart ID, original 1-based response position, selection time, genre, and player count. Each successful run continues tracking the full prior cohort even after chart membership changes. The original group stays attached to the game, so filter by selection time and use the observed counts to assess later changes.

## Run locally

```sh
python3 collector.py
python3 -m unittest discover -s tests -v
```

Local runs default to one snapshot per six-hour UTC interval. Use `--run-id my-snapshot` for a separate snapshot and reuse that ID on retry. Use `--output-dir /tmp/roblox-test` to keep local testing outside repository history. Requests are paced and retried with backoff. A failed collection exits with an error and leaves existing CSV data intact.

## Category research

The collector retains earlier games after they leave a chart. It now samples other available
game charts and up to six rotating public creator catalogs per run, including eligible games
with zero concurrent players. Within each genre it selects up to two candidates per player
band (0, 1–9, 10–99, etc.), separately for games created in the last 30 days. Creator catalogs
are sampled, not a complete feed of new Roblox releases. Creation date may precede public launch.

The daily CSV also records chart positions on the current run, visits, favorites, votes, ages
(via creation timestamps), subgenre, server size, creator, icon and thumbnail URLs, and features advertised
in a game's name or description. Missing optional data is blank. The changes_observed column
identifies first-observed differences from an earlier snapshot and is saved alongside the
timestamp and concurrent player count. An icon URL change may reflect the delivery service.
An update timestamp alone does not identify a new gameplay feature. Free text stays available
for independent review. Old CSV headers remain readable.

Open [the weekly reports](data/observations/reports) for category comparisons. The current
UTC week's file refreshes each run, and earlier weeks remain available. Comparisons use the
closest snapshot seven days earlier within 90 minutes. The bot compares a game advertising
a feature with a similar-size, similar-age game in the same genre without that advertised tag.
A prototype suggestion needs at least three tagged games and two distinct comparison games.
Reports show examples, exceptions and counts. They also revisit observed changes seven days
later. Until enough observations accumulate, a category reports insufficient evidence.

## Daily learning

[Open the learning report](data/observations/reports/learning.md). On every collection the bot
checks for a new daily sample. It uses the first run starting from 18:30 through 19:59 UTC
from the original three-hour schedule or a manual or local run.
and predicts whether each observed game's concurrent count will rise by the following day's
sample. A skipped day or a missing count stays unscored. The additional half-hour snapshots
are available in the observation history and category reports.

The learner uses the past fraction of increases in the game's genre and starting size band.
It refines that estimate for each advertised feature and averages those estimates. Each rate
uses ten prior observations' worth of smoothing toward the broader group's rate. It saves
predictions before seeing outcomes. The next sample scores both the feature model and its
genre-and-size baseline, then updates their counts. Historical snapshots replay in date order
on first use. Lower average squared probability error (Brier score) is better. Day-to-day
counts describe the sampled audience and cannot identify individual returning players.

The report also highlights smaller games with consecutive daily gains, includes description
excerpts for advertised actions, rewards and goals, and looks for flat or declining games
sharing a tag and a similar age and starting size. The [daily state](data/observations/reports/learning-state.json)
contains the latest per-game probabilities, excerpts, and cumulative training and scoring totals.
