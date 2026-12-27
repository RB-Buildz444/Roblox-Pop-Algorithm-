# The Collector

Snapshots of Roblox's public charts and game details, every 30 minutes, and
the research that turns those snapshots into game-design evidence.

It answers one question: **which kinds of Roblox games are people actually
playing, and what do the growing ones promise in their listings?** It does
not — and cannot — see how a game is built: terrain, parts, map layout and
scripts are private to each game's creator, and no public API exposes them.

## How it runs

- GitHub Actions, `.github/workflows/collect.yml`: cron `7,37 * * * *`
  (every 30 minutes, at :07 and :37 UTC). GitHub can delay or drop scheduled
  jobs. The 45-minute limit allows for model recovery and publishing. Manual
  `workflow_dispatch` also works. `python3 collector.py` with no
  dependencies beyond the standard library.
- Each run fetches the explore-api charts, the top 25 of Top Playing Now,
  up to 2 same-genre comparisons per genre, up to 2 per
  (genre × age × player-count band) stratum on discovery days, plus
  creator catalogues (max 6 creators/week, first 200 games each, cursor
  paginated) and — when `COLLECTOR_KEYWORD_SEARCH=1` is set in the
  environment — keyword discovery via the official omni-search API for
  the genres the charts under-serve (military, fps, social,
  entertainment).
- Rate limits are honoured (`Retry-After` / `x-ratelimit-reset`); a 429
  records `resume_after` in `data/observations/collection-state.json`
  and the next run resumes from its checkpoint instead of re-fetching.
- All Roblox calls are public, keyless JSON APIs. Nothing downloads
  place files or uses cookies. (The separate weekly transcript-learning
  run on Kyle's PC, below, is the one exception to "no HTML": it reads
  public YouTube search pages and captions.) The social-links endpoint was
  retired. The Collector skips it and preserves any historical values.
- Weekly sampled enrichment (badges, gamepasses, media, creator
  size, thumbnails) is carried forward into later rows, and a week that
  produces no enrichment values is retried on the next run instead of
  being marked done.

## Saving concurrent updates

The observation and transcript jobs each commit their own files. If another
update arrives first, the publishing step fetches the branch and replays
the local commit on top, with up to three push attempts. No force push or
second collection is needed. If the edits conflict or retries run out,
the job fails and requests a seven-day recovery artifact containing the
unpublished commit as a patch. Check the failed run before applying a
patch and reconcile any conflicting records with the latest branch.

## Forecasting and evidence

The breakout watchlist uses the first eligible sample each day between
17:00 and 20:00 UTC. A forecast succeeds if a game reaches 1,000 players
in any of the next seven daily samples. A drop after crossing does not
erase that result. An incomplete week without a confirmed crossing is
reported separately and excluded from training. A game can contribute
multiple forecast windows. Short peaks between samples can go undetected.

The breakout estimate gives 75% weight to observed crossing rates by
starting count and 25% to the earlier feature model. Six count bands use
the wider groups as a fallback when data is sparse. Before a wider group
has a completed week, observed crossings from shorter windows provide a
temporary estimate weighted by elapsed days. This can underestimate the
full seven-day probability. Gaps exclude a window from that temporary
estimate. Only mature outcomes enter the scores and permanent totals.

The report scores the distance model, previous model and genre/size
baseline on the same eligible forecasts issued since the change. Existing
predictions remain under their original scores. The first paired results
need at least seven days. The separate next-day model is unchanged.

When upgrading from day-seven-only scoring, the Collector rebuilds the
breakout model once from available daily files in date order. It keeps the
next-day scores and raw snapshots. Repeated runs on the same day do not
train twice. Compare forecast error with the baseline before relying on
the model. Historical replay is a backtest.

The weekly report computes each set of related genres once per run.
Trend counts distinguish flat, rising, declining and unknown values for
each interval. The combined unknown count covers both intervals.
Thumbnail analysis alternates watchlist and top games and reuses URL
hashes for a UTC day. An interrupted model run saves completed tags.

## Data

### Daily CSVs — `data/observations/YYYY-MM-DD.csv`

One row per tracked universe per run. Schema version 2 (column
`schema_version`; version-1 files without the newer columns are still
readable — missing columns default to `""`).

| Column | Meaning | Source |
|---|---|---|
| `run_id`, `observed_at_utc`, `universe_id` | Bookkeeping | collector |
| `name`, `description` | Game listing | `/v1/games` |
| `genre`, `subgenre` | `genre_l1`, `genre_l2` (subgenre empty ~28% of rows) | `/v1/games` |
| `player_count` | Concurrent players (`playing`) | `/v1/games` |
| `selection_group`, `selection_chart`, `selection_rank`, `selected_at_utc`, `selection_genre`, `selection_player_count` | Why this game is tracked: `popular`, `comparison`, `retention` (top-revisited chart), `recently-created`, `comparison-band-N` | selection |
| `created_utc`, `updated_utc` | Game created / last updated | `/v1/games` |
| `visits`, `favorites` | Cumulative visits / favourites | `/v1/games` |
| `upvotes`, `downvotes` | Votes (refreshed on discovery runs) | `games/votes` |
| `creator_type`, `creator_id`, `creator_name`, `creator_verified` | Creator identity; verified badge | `/v1/games` |
| `creator_member_count`, `creator_age_days` | Group size / user account age, sampled creators only | groups/users API |
| `max_players` | Max players per server | `/v1/games` |
| `root_place_id`, `price` | Place id (key to servers/media) / paid-access price | `/v1/games` |
| `advertised_features` | Regex tags over name+description (co-op, trading, collecting, building, upgrades, boss fights, checkpoints, rounds, limited-time events). Empty ~56% of rows — descriptions are marketing copy, not mechanics | derived |
| `icon_url`, `thumbnail_urls` | Icon + up to 3 thumbnails | thumbnails API |
| `thumbnail_colors`, `thumbnail_dominant_color`, `thumbnail_brightness` | Stdlib-only PNG analysis of the stored thumbnails (top 3 dominant colours, mean brightness). JPEGs give dimensions only; no text/character detection is attempted | derived, sampled |
| `chart_positions` | JSON `{chart: rank}` for every chart the game appears in | explore-api |
| `changes_observed` | Which of name/description/updated/icon/thumbnails changed vs the previous snapshot, plus advertised-feature gains/losses | derived |
| `like_ratio`, `visits_per_day`, `favorites_per_day`, `days_since_update` | Derived rates: `up/(up+down)`, visits/favourites per day since creation, days since last update. `None` (blank) when inputs are missing | derived |
| `badge_count`, `top_badges` | Badge count + top 5 badge names by awarded count (weekly, top 25 sampled) | badges API |
| `gamepass_count`, `gamepass_min_price`, `gamepass_max_price`, `gamepass_names` | Gamepass count, cheapest/most-expensive Robux price, names (weekly, top 25 sampled) | game-passes API (live shape `{"gamePasses": [...]}`) |
| `social_links`, `has_video` | Legacy social links as JSON `{title: url}`; whether the game has a video in its media (weekly, top 25 sampled) | social-links / media APIs |
| `quality_cohort` | `established`, `new` (created ≤30 days), `low_rated` (like-ratio < 0.5), or `abandoned` (0 players + no update in >1 year) | derived |
| `schema_version` | CSV schema version (`2`) | collector |

### Reports — `data/observations/reports/`

| Report | Produced by | Meaning |
|---|---|---|
| `YYYY-Www.md` | `research.weekly_report` | Per-genre player ranges, week-over-week matches (matched by **calendar day**, not clock time), a "Prototype to test" suggestion when ≥3 matched games advertise a feature and grow faster than peers, and 7-day follow-ups on observed changes. |
| `learning-state.json`, `learning.md` | `learning.refresh` | Next-day "will this game have more players tomorrow?" forecast per game (daily sample = first run starting 17:00–20:00 UTC, the slot the cron actually hits), squared-error scores vs a genre+size baseline, and smaller games (1–999 players) with ≥2 consecutive daily gains. Abandoned games are excluded from the sample and counted in the report. |
| `builder-research.json` | `builder_research.report` | Games <1,000 typical players that are ≥20% above their 7-day baseline for 3 consecutive snapshots, with listing evidence and flat/declining peers. Includes `trend_summary` (up/down/flat/unknown over 24 h and 7 d) and `games_excluded_abandoned`. |
| `thumbnail-vision.json` | `vision.refresh` | Checklist tags (setting/layout/buildings/characters/ui/text plus art style, colors, terrain, lighting, architecture and environmental density) for top-game and breakout-riser thumbnails from a small CPU vision model in the collect job, cached by picture hash, fail-soft. |
| `world-research.json` | `world_research.report` | Environment-only, per-genre evidence brief: separately ranked popular and growing visual samples, distinct-game support counts, source IDs, and available gameplay-video praise/avoid cues. These are visual references, not verified map geometry or causal findings. |
| `video-learning.json`, `video-learning.md` | `video_learning.refresh` | Map ideas learned from gameplay/review video transcripts (see below). |
| [Game ideas by genre](data/observations/reports/game-ideas.md) | `idea_report.py` | Latest saved pitch, outcome of the last evaluated batch and the active choices by genre. |
| `game-ideas.json` (schema v4) | `game_ideas.publish` | Up to five active briefs per genre, with older briefs in reserves. Each has source IDs, ratings, a bounded world shape, a gameplay and terrain split and playtest checks. |
| `idea-memory.json` | `idea_engine.compete` | Genre rotation, last snapshot, batch outcome and gameplay fingerprints. Rejected drafts stay out of the public shortlist. |

### How the Collector chooses a new idea

The scheduled job reuses the Ollama model already running on the GitHub
runner. It requests three proposals for each new
snapshot, rotating among genres with evidence from the last 48 hours.
It looks at the leading five games and adds smaller games with sustained
growth, watchlist activity or transcript evidence. A crossover
must use a compatible mechanic observed in another genre.

The model receives aggregate growth, watchlist, video and thumbnail
signals. The Collector calculates demand from Roblox like ratios,
source count, growth and watchlist activity. It checks the result independently.
It compares normalized titles, actions and gameplay word fingerprints
against the previous pool, the original catalog and earlier well-formed
drafts, including losing entries. A matching title, a matching action or
at least 62% Dice similarity in gameplay terms blocks a repeat.

The Collector also compares subjects from titles, actions and rules with
settings from terrain and location names. It groups related terms such
as rain and drizzle. Two shared topic groups, or one topic plus two
other matching subject words, flag a repeated concept. It also flags a
matching subject in a matching setting. Each match needs a recognized
group or two shared words. A setting alone is allowed. These word-based
checks can miss paraphrases or reject distinct concepts.

Within a batch, higher-scoring eligible ideas take precedence over
similar ones. Building proposals use street, open field and rooftop
layouts in that order. Other mechanics keep their existing presets.
The next eligible batch rebuilds these features from the catalog and
saved briefs. Older drafts available only as hashes retain their
original title, action and gameplay checks. No extra model call is needed
for the comparison.

| Criterion | Weight |
|---|---:|
| Originality | 22% |
| Player demand | 20% |
| Replayability | 16% |
| Progression | 14% |
| Social interaction | 8% |
| Cosmetic monetization options | 5% |
| Buildability | 15% |

These scores are estimates based on observed signals and wording.
They cannot establish profitability or playability. Only the highest
qualifying proposal can lead its genre. It needs 70/100 overall,
30/100 demand, a visible response, a supported scope, and a concrete
reason to replay or progress. Four previous winners under 14 days old
can remain as alternatives. Other genres stay intact until they have a
winner. An empty result, timeout or invalid reply preserves the pool.

If all three proposals fail, the model gets one revision pass in the
same genre. It sees the reasons for each rejection and a short summary
of each valid draft. Invalid drafts are replaced. Both passes use the
same checks against history from before the batch. The Collector saves
fingerprints from both passes and advances the genre once. A qualifying
first pass skips revision.

Check the run log or `last_batch.attempts` in `idea-memory.json` for
each proposal number, rejection reasons and scores when available.
A failed revision preserves the first pass diagnostics and the previous
shortlist. Rejected draft text stays out of the reports.

Manual runs request AI. Scheduled runs do so when the job starts in the
first half hour of 00, 06, 12 or 18 UTC. Only model weights are cached.
The runner installs Ollama and checks a real structured reply on a
dedicated loopback port. Setup gets one fresh install and retry on failure.
The collection step saves observations independently. A separate step
runs the competition against saved CSVs. Each call has a 135-second limit.
Connection errors and server errors get one retry with the same prompt.
Malformed drafts and ordinary quality rejections still follow the original
rules. A failed setup, model call or revision fails the workflow after
the save step. The run summary distinguishes these failures from a
completed competition with no winner or a snapshot with no new evidence.

Run `python3 idea_report.py` to refresh the Markdown from saved data.
To generate against local observations with Ollama running, use
`COLLECTOR_IDEAS=1 python3 idea_report.py --generate`. A supplied batch
uses generator `provided`. Setting `COLLECTOR_IDEAS=0` disables idea writes.
With the flag unset and no memory file, the original offline catalog
remains available.

### Transcript learning — `video_learning.py`

Runs weekly on Kyle's PC, not in GitHub Actions: YouTube blocks
Actions servers from fetching captions (run #3, 2026-12-15:
HTTP 403/429 on all 80 fetch attempts across 4 player clients,
0 transcripts). Double-click `Run-Video-Learning-Local.bat` to run
it now; `Install-Video-Learning-Schedule.bat` registers the
"Collector Video Learning" Windows scheduled task (Mondays 09:00
local, catches up if the PC was off;
`Remove-Video-Learning-Schedule.bat` removes it). The runner
(`tools/local_video_learning.ps1`) installs missing tools via
winget, pulls, runs with a local venv, and commits/pushes only the
two report files when they change. Transcripts only (Kyle,
2026-12-15): no vision model, no ffmpeg, no model download, GPU
untouched — light enough to schedule Mondays 09:00. Thumbnail
vision in the main collect job is separate and unaffected. The
GitHub workflow (`.github/workflows/video-learning.yml`) is
manual/diagnostic only — no schedule. Either way it stays separate
from collection so YouTube blocking it can never break the
half-hourly run. Each run studies 2 breakout-watchlist games + 1
popular benchmark in the same category where possible (categories
rotate between runs; each game's role is recorded). For each game
it searches related gameplay/review videos, checks caption
availability before choosing (CC badge, else yt-dlp metadata;
capped and paced), and only picks videos with captions listed —
review/commentary first, recent, 3–30 minutes, no
shorts/livestreams; a slot with no captioned candidate stays empty
and is reported, with candidates/scored/checked-vs-captioned
counts per game. Ideas come from the spoken transcript (places,
layout/district talk, gathering spots, praise, complaints;
mechanics kept separate) via a deterministic lexicon. Videos with
a real transcript are cached by id; a transcript-empty video is
not cached and retries. Historical analyses cached by earlier
versions stay in state untouched. Output per game is a map recipe
(layout, hub/districts, named places, path style, density,
building scale, colour/material style, landmarks, backdrop,
gathering flow, avoid list) with mechanics notes kept separate for
the game builder.

Learning memory, no model retraining: analyses are saved with the
game's stats and role; patterns are trusted only once confirmed
across 2+ games, scores move with whether source games later grow
or fade (benchmark patterns are the proven standard), decay with a
30-day half-life, and absorb owner feedback from
`data/observations/reports/video-feedback.json` (entries with `id`,
`patterns`, `rating`, `fun`, `stuck`, `district_returned`, or tag
corrections with `video_id`/`field`/`wrong`/`correct`). Suggested
recipes anchor on one real game using only its confirmed patterns
(so fields were actually co-seen — no indoor/desert/snowman mixes),
with one labelled same-category exploration slot, so maps stay
varied. Only derived tags/summaries/recipes, video ids/links,
evidence timestamps and scores are stored — never videos or full
transcripts. Everything is fail-soft: missing yt-dlp or a YouTube
block skips that video/game. Both runners install yt-dlp into the
same interpreter that runs the script (local: `.venv-video`;
workflow: setup-python + `python -m pip`; code also falls back to
`sys.executable -m yt_dlp`) and install deno (the JS runtime
yt-dlp enables by default for YouTube extraction; an existing node
is passed via `--js-runtimes` instead). The local runner also
installs yt-dlp's `curl-cffi` impersonation extra and the
`bgutil-ytdlp-pot-provider` plugin (pinned 1.3.0), clones the
provider into `.bgutil-pot-provider/` (gitignored, about 200 MB
first run only) and runs it in script mode via deno
(`COLLECTOR_POT_SERVER_HOME`), so PO tokens can be minted for the
mweb subtitle client; provider setup is fail-soft (transcripts
may stay blocked without it). yt-dlp is invoked through the venv
interpreter so those extras/plugin are actually loaded. Caption
fetches try the default YouTube player client first, then mweb
with a PO token, stopping at the first success. An HTTP 429 stops
attempts on that video, waits minutes-scale, and moves to the
next captioned candidate for the slot; total transcript attempts
per run and videos tried per slot are capped. Every failed yt-dlp
attempt logs its returncode, player client, failure class (bot
check, HTTP 403/429, PO token, no captions, timeout, …) and a
truncated stderr tail in the run log; only the classes are stored,
summarised as fetch-failure counts in the last-run health. Run
health is labelled in `video-learning.md` and the log: healthy
(every chosen video produced a transcript), partial (some
transcripts downloaded, some videos empty and retrying), or
degraded (no transcripts at all).

### Retention

Daily CSVs older than 30 days are moved to `data/observations/archive/`
by `collector.archive_old_files` (never deleted). The archive is not
read by the reports.

## Downstream contract

`builder_bridge.py` is the loader the builders use — importable with no
Roblox access and no network:

- `pick_brief_by_genre("data/observations/reports/game-ideas.json", "Simulation")`
  → `(brief, status)`. Status is `"ok"`, `"fallback-missing"` (no file /
  no such genre — a generic coastal-town brief is returned) or
  `"fallback-stale"` (file older than 14 days — the newest brief is
  returned, flagged `"stale": True`). The game-builder takes a brief
  and builds that game. `split_brief(brief)` → `(mechanics, terrain)`:
  mechanics is the game builder's half, terrain (world shape +
  locations) is the world builder's half.
- `world_builder_hints("data/observations/reports/builder-research.json")`
  → `{"status": ..., "hints": [{genre, theme, evidence, trend,
  derived_rates, districts, source_universe_id, source_name}]}`.
  Districts come from each growing game's listing evidence — the
  closest public signal to "what should this world contain". The
  world-builder takes the hints for a genre as theme/district input.
- `rising_games("data/observations/reports/learning-state.json")`
  → the "what's working now" list: pending games with ≥2 consecutive
  daily gains, ranked by latest absolute gain.

## What it cannot do

- See terrain, parts, scripts or place structure of other people's
  games. Open Cloud asset APIs need ownership + an API key, so they
  work for your own games only. Do not try to download other people's
  place files.
- Measure session length, retention or churn. `playing` snapshots +
  `visits` are the only public proxies, and they are noisy.
- Learn mechanics from descriptions alone: `advertised_features` is a
  regex over marketing copy. Badges, gamepasses and listing evidence
  are stronger signals, and they are what the weekly enrichment adds.

## Tests

`python3 -m unittest discover -s tests` — standard library only, no
network (all Roblox calls are faked). Every new behaviour in the
review's fix list has a test; see `tests/`.
