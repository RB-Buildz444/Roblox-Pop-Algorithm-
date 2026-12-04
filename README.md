# Roblox popularity research collector

This project studies what makes roblox games popular.

This collector takes snapshots of Roblox experiences so their popularity and metadata can be studied over time. It uses Python 3.10+ on Linux and the standard library.

## Run from your phone

1. Once the workflow is on the repository's default branch, open the repository in your phone's browser and go to **Actions → Collect Roblox observations**. If the mobile view hides the controls, request the desktop site.
2. Tap **Run workflow**, select the default branch, and tap **Run workflow** again. You need write access. The workflow is scheduled every three hours at 17 minutes past the hour, starting at 00:17 UTC. GitHub may delay scheduled runs.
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
