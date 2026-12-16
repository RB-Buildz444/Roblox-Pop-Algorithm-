"""Reddit reviews for the Collector: what players are really saying.

Runs inside the GitHub Actions collect job on every run (never on
Kyle's PC — he asked for this written into the Collector, triggered
every run, with nothing to run himself). Each run takes a rotating
batch of ~10 games (breakout watchlist + popular, prioritising
never-checked and stale games so the tracked list is covered over
time), searches Reddit for posts and comments about each game, and
extracts derived notes only: praise, complaints, places/gathering
talk, with mechanics kept separate. Source links, scores and
timestamps are stored; full post/comment text is not (only a short
excerpt per item as evidence).

Access route, verified 2026-12-15: reddit.com's own unauthenticated
JSON endpoints return HTTP 403 to server traffic, and the Arctic
Shift archive's keyword search times out on very active subreddits
such as r/roblox. The Pullpush archive (api.pullpush.io, a public
Reddit archive, no key) answers exact-phrase searches, so it is the
primary source; direct reddit.com search is tried as a fallback if
the archive fails. Everything is fail-soft: a block, 429 or timeout
labels the reviews run degraded with the cause and collection still
finishes. Requests are paced and capped, and a time budget keeps
the 3-hourly cadence unaffected.

Enabled in the GitHub collect job (GITHUB_ACTIONS) or with
COLLECTOR_REDDIT_REVIEWS=1; COLLECTOR_REDDIT_REVIEWS=0 disables it.
Unit tests inject a fake fetch, so they never touch the network.
"""

import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import learning
import video_learning

ENV = "COLLECTOR_REDDIT_REVIEWS"
STATE_NAME = "reddit-reviews.json"
REPORT_NAME = "reddit-reviews.md"
USER_AGENT = "RobloxPopularityResearch/1.0 (collector reddit reviews)"
ARCHIVE_BASE = "https://api.pullpush.io/reddit/search"
REDDIT_BASE = "https://www.reddit.com"
SUBREDDITS = ("roblox", "robloxgamedev")
GAMES_PER_RUN = 10
MAX_POSTS_PER_GAME = 8
MAX_COMMENTS_PER_GAME = 12
MAX_REQUESTS_PER_RUN = 40
TIME_BUDGET_SECONDS = 600
REQUEST_PAUSE_SECONDS = 2.0
LOOKBACK_DAYS = 365
EXCERPT_CHARS = 240


class FetchBlocked(Exception):
    """Reddit/archive refused us (403/429/login wall); stop, don't hammer."""

    def __init__(self, source, detail):
        super().__init__(f"{source}: {detail}")
        self.source = source
        self.detail = detail


def _enabled(fetch):
    if fetch is not None:
        return True
    setting = os.environ.get(ENV, "").strip().lower()
    if setting in ("0", "false", "no", "off"):
        return False
    if setting in ("1", "true", "yes", "on"):
        return True
    return bool(os.environ.get("GITHUB_ACTIONS"))


def _get_json(url, timeout=30):
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as error:
        if error.code in (401, 403, 429):
            raise FetchBlocked(url.split("/")[2], f"HTTP {error.code}") from error
        raise


def _archive_search(kind, query, subreddit, size, after):
    """Pullpush archive search -> list of raw post/comment dicts."""
    params = {
        "q": f'"{query}"', "subreddit": subreddit, "size": size,
        "after": after, "sort": "desc", "sort_type": "score",
    }
    payload = _get_json(f"{ARCHIVE_BASE}/{kind}/?" + urllib.parse.urlencode(params))
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError("Archive did not return a results list")
    return rows


def _reddit_search(query, subreddit, size):
    """Direct reddit.com search.json -> raw post dicts (fallback route)."""
    params = {"q": f'"{query}"', "restrict_sr": 1, "sort": "relevance",
              "limit": size, "raw_json": 1}
    payload = _get_json(
        f"{REDDIT_BASE}/r/{subreddit}/search.json?" + urllib.parse.urlencode(params))
    children = ((payload or {}).get("data") or {}).get("children") or []
    return [child.get("data") or {} for child in children]


def _relevant(text, query):
    """Exact game name (or all its significant words) must appear."""
    haystack = " ".join((text or "").lower().split())
    needle = " ".join(query.lower().split())
    if re.search(rf"(?<!\w){re.escape(needle)}(?!\w)", haystack):
        return True
    words = [w for w in re.findall(r"[a-z0-9]+", needle) if len(w) > 2]
    return bool(words) and all(re.search(rf"\b{w}\b", haystack) for w in words)


def _excerpt(text):
    return " ".join((text or "").split())[:EXCERPT_CHARS]


def analyse_text(text):
    """Derived notes from one post/comment via the shared lexicon."""
    low = (text or "").casefold().replace("’", "'")
    extra_praise = ("recommend", "worth playing", "addictive", "hooked",
                    "masterpiece", "underrated", "keep playing", "come back")
    extra_complaints = ("scam", "cash grab", "p2w", "pay2win", "quit",
                        "uninstall", "ruined", "worse", "hate", "awful",
                        "terrible", "waste of time", "money grab",
                        "predatory", "gambling", "copy", "clone")

    def matches(term):
        return re.finditer(rf"(?<!\w){re.escape(term)}(?!\w)", low)

    def hits(terms):
        return sorted({t for t in terms if any(matches(t))})

    praise, complaints = set(), set()
    for terms, target in ((video_learning.PRAISE_TERMS + extra_praise, praise),
                          (video_learning.COMPLAINT_TERMS + extra_complaints, complaints)):
        for term in terms:
            for found in matches(term):
                prefix = low[:found.start()]
                if re.search(r"(?:\b(?:not|never|no|hardly)|n't)\s+(?:(?:really|very|that|so|even)\s+)?$", prefix):
                    if target is praise:
                        complaints.add("not " + term)
                    continue
                target.add(term)
    # Keep only topic labels from explicit requests, never arbitrary user text.
    wishes = set()
    topics = {"cooperation": r"co-?op|teamwork|multiplayer|friends",
              "customization": r"customi[sz]\w*|decorat\w*|skins?|outfits?",
              "exploration": r"maps?|areas?|districts?|explor\w*",
              "progression": r"levels?|progression|upgrades?|unlocks?",
              "building": r"build\w*|housing|houses?",
              "trading": r"trad(?:e|ing)", "variety": r"variety|modes?|events?"}
    for clause in re.split(r"[.!?;\n]", low):
        request = re.search(r"\b(?:i wish|i want|we want|we need|please add|should add|would love|needs? more)\b", clause)
        if request:
            tail = clause[request.end():][:85]
            if not re.search(r"\b(?:no|not|less|remove|stop|without|fewer|hate|nerf)\b|n't", tail):
                wishes.update(key for key, pattern in topics.items()
                              if re.search(rf"\b(?:{pattern})\b", tail))
    return {
        "wishes": sorted(wishes),
        "praise": sorted(praise),
        "complaints": sorted(complaints),
        "places": hits(t for group in ("hub", "buildings", "landmarks", "gathering")
                       for t in video_learning.WORLD_TERMS[group]),
        "mechanics": hits(video_learning.MECHANIC_TERMS),
    }


def _item(raw, kind, query):
    title = raw.get("title") or ""
    body = raw.get("selftext") if kind == "post" else raw.get("body")
    text = f"{title}\n{body or ''}".strip()
    if not raw.get("id") or not _relevant(text, query):
        return None
    if (body or "").strip() in ("[deleted]", "[removed]"):
        return None
    created = raw.get("created_utc") or raw.get("created") or 0
    permalink = raw.get("permalink") or ""
    return {
        "id": str(raw["id"]), "kind": kind,
        "subreddit": raw.get("subreddit") or "",
        "title": _excerpt(title), "excerpt": _excerpt(body or title),
        "score": int(raw.get("score") or 0),
        "created_utc": datetime.fromtimestamp(
            float(created), timezone.utc).isoformat(timespec="seconds")
        if created else None,
        "url": ("https://www.reddit.com" + permalink) if permalink else "",
        **analyse_text(text),
    }


def fetch_game_reviews(game_name, fetch=None, pause=time.sleep,
                       request_budget=None, now=None):
    """Posts + comments about one game -> (items, source, requests_used).

    Archive first; direct Reddit only if the archive errors. Raises
    FetchBlocked when a source refuses us so the caller can stop the
    whole reviews pass instead of hammering.
    """
    query = video_learning.clean_game_name(game_name)
    if not query:
        return [], "none", 0
    now = now or datetime.now(timezone.utc)
    after = int((now - timedelta(days=LOOKBACK_DAYS)).timestamp())
    used = 0
    items, seen = [], set()

    def spend():
        nonlocal used
        if request_budget is not None and used >= request_budget:
            return False
        if used:
            pause(REQUEST_PAUSE_SECONDS)
        used += 1
        return True

    def collect(rows, kind):
        cap = MAX_POSTS_PER_GAME if kind == "post" else MAX_COMMENTS_PER_GAME
        for raw in rows:
            if not isinstance(raw, dict):
                continue
            if sum(1 for i in items if i["kind"] == kind) >= cap:
                break
            item = _item(raw, kind, query)
            if item and item["id"] not in seen:
                seen.add(item["id"])
                items.append(item)

    archive_error = None
    for subreddit in SUBREDDITS:
        for kind, size in (("submission", MAX_POSTS_PER_GAME * 2),
                           ("comment", MAX_COMMENTS_PER_GAME * 2)):
            if not spend():
                return items, "archive", used
            try:
                rows = (fetch(kind, query, subreddit, size, after) if fetch
                        else _archive_search(kind, query, subreddit, size, after))
            except FetchBlocked:
                raise
            except Exception as error:  # noqa: BLE001 - try fallback route
                archive_error = error
                rows = []
            collect(rows, "post" if kind == "submission" else "comment")
    if items or archive_error is None:
        return items, "archive", used
    # Archive failed outright: one direct-Reddit attempt per subreddit.
    for subreddit in SUBREDDITS:
        if not spend():
            break
        rows = _reddit_search(query, subreddit, MAX_POSTS_PER_GAME * 2)
        collect(rows, "post")
    return items, "reddit", used


def select_batch(learning_state, state, count=GAMES_PER_RUN):
    """Balance watchlist, popular and other games. Prefer unused slots first."""
    pending = learning_state.get("pending") or {}
    checked = state.get("games") or {}
    watch = {str(e.get("uid") or e.get("universe_id"))
             for e in (learning_state.get("breakout") or {}).get("watchlist", [])}
    pools = {"breakout": [], "popular": [], "tracked": []}
    for uid, game in pending.items():
        if not video_learning.clean_game_name(game.get("name")):
            continue
        players = int(video_learning._num(game.get("count")))
        role = "breakout" if uid in watch else "popular" if players >= 1000 else "tracked"
        pools[role].append({"uid": uid, "role": role, "count": players,
                            "name": game["name"], "genre": game.get("genre") or "Unknown"})

    def priority(game):
        prior = checked.get(game["uid"]) or {}
        return (prior.get("checked_at_utc") or prior.get("last_checked") or "",
                -game["count"], game["uid"])

    picks, spare = [], []
    for role, games in pools.items():
        games.sort(key=priority)
        quota = (count + 2) // 3 if role == "breakout" else count // 3
        picks.extend(games[:quota])
        spare.extend(games[quota:])
    picks.extend(sorted(spare, key=priority)[:max(0, count - len(picks))])
    return picks[:count]


def empty_state():
    return {"games": {}, "posts": {}, "last_run": None}


def load_state(path):
    try:
        state = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return empty_state()
    if not isinstance(state, dict):
        return empty_state()
    state.setdefault("games", {})
    state.setdefault("posts", {})
    state.setdefault("last_run", None)
    return state


def game_themes(items):
    themes = {"praise": {}, "complaints": {}, "wishes": {}, "places": {}, "mechanics": {}}
    for item in items:
        for field in themes:
            for term in item.get(field) or []:
                themes[field][term] = themes[field].get(term, 0) + 1
    return {field: sorted(counts, key=lambda t: (-counts[t], t))
            for field, counts in themes.items()}


def confirmed_patterns(state):
    """Praise/complaint/place terms seen for 2+ different games."""
    seen = {}
    for uid, game in (state.get("games") or {}).items():
        for field in ("praise", "complaints", "places"):
            for term in (game.get("themes") or {}).get(field) or []:
                seen.setdefault(f"{field}:{term}", set()).add(uid)
    return {pattern: len(uids) for pattern, uids in sorted(seen.items())
            if len(uids) >= 2}


def report(state):
    last = state.get("last_run") or {}
    lines = [
        "# Reddit reviews",
        "",
        "What players are really saying on Reddit about the games the "
        "Collector checks. A rotating batch is checked every Collector "
        "run; derived praise/complaint/place notes only, with source "
        "links — no full post text stored.",
        "",
    ]
    if last:
        lines += [f"Last run: {last.get('date')}", ""]
        if last.get("degraded"):
            lines.append(
                f"**Degraded run — reviews source blocked/unavailable "
                f"({last.get('cause')}).** Collection itself was unaffected; "
                "the next run retries.")
        else:
            lines.append(
                f"Checked {last.get('games_checked', 0)} games; "
                f"{last.get('posts_found', 0)} posts/comments read "
                f"({last.get('posts_new', 0)} new) via {last.get('source')}.")
        lines.append("")
    lines.append("## Games checked")
    lines.append("")
    games = sorted((state.get("games") or {}).values(),
                   key=lambda g: g.get("last_checked") or "", reverse=True)
    if not games:
        lines.append("- None yet.")
    for game in games[:30]:
        themes = game.get("themes") or {}
        lines.append(
            f"- **{game.get('name')}** ({game.get('uid')}, {game.get('genre')}, "
            f"{game.get('role')}): {game.get('items', 0)} posts/comments; "
            f"praise {themes.get('praise') or []}; "
            f"complaints {themes.get('complaints') or []}; "
            f"places {themes.get('places') or []} "
            f"(checked {game.get('last_checked')}).")
    lines += ["", "## Confirmed patterns (2+ games)", ""]
    patterns = confirmed_patterns(state)
    if patterns:
        lines += [f"- `{pattern}` — {count} games"
                  for pattern, count in patterns.items()]
    else:
        lines.append("- None yet.")
    lines.append("")
    return "\n".join(lines)


def refresh(directory, read_rows=None, fetch=None, pause=time.sleep,
            budget=TIME_BUDGET_SECONDS, now=None):
    """One reviews pass; never raises. Returns new items read."""
    if not _enabled(fetch):
        return 0
    directory = Path(directory)
    reports = directory / "reports"
    now = now or datetime.now(timezone.utc)
    started = time.monotonic()
    state = load_state(reports / STATE_NAME)
    new_items = 0
    status = {"date": now.date().isoformat(), "games_checked": 0,
              "posts_found": 0, "posts_new": 0, "source": "archive",
              "degraded": False, "cause": None}
    try:
        learning_state = json.loads((reports / "learning-state.json").read_text())
        picks = select_batch(learning_state, state)
        requests_left = MAX_REQUESTS_PER_RUN
        for pick in picks:
            if time.monotonic() - started > budget or requests_left <= 0:
                logging.warning("Reddit reviews budget reached; "
                                "remaining games catch up next run")
                break
            if status["games_checked"]:
                pause(REQUEST_PAUSE_SECONDS)
            items, source, used = fetch_game_reviews(
                pick["name"], fetch=fetch, pause=pause,
                request_budget=requests_left, now=now)
            requests_left -= used
            status["source"] = source
            status["games_checked"] += 1
            status["posts_found"] += len(items)
            for item in items:
                if item["id"] not in state["posts"]:
                    state["posts"][item["id"]] = {
                        "uid": pick["uid"], "kind": item["kind"],
                        "subreddit": item["subreddit"], "score": item["score"],
                        "created_utc": item["created_utc"], "url": item["url"],
                        "excerpt": item["excerpt"],
                    }
                    new_items += 1
            prior = state["games"].get(pick["uid"]) or {}
            merged = {item["id"]: item for item in prior.get("items_detail") or []}
            merged.update({item["id"]: item for item in items})
            detail = sorted(merged.values(),
                            key=lambda i: i.get("created_utc") or "",
                            reverse=True)[:MAX_POSTS_PER_GAME + MAX_COMMENTS_PER_GAME]
            state["games"][pick["uid"]] = {
                **pick, "last_checked": now.date().isoformat(),
                "checked_at_utc": now.isoformat(timespec="seconds"),
                "items": len(detail), "items_detail": detail,
                "themes": game_themes(detail),
            }
        status["posts_new"] = new_items
    except FetchBlocked as error:
        status.update(degraded=True, cause=str(error), posts_new=new_items)
        logging.warning("Reddit reviews degraded: %s", error)
    except Exception:  # noqa: BLE001 - reviews must never break collection
        status.update(degraded=True, cause="unexpected error",
                      posts_new=new_items)
        logging.exception("Reddit reviews failed; will retry next run")
    state["last_run"] = status
    try:
        reports.mkdir(parents=True, exist_ok=True)
        learning.replace_text(
            reports / STATE_NAME,
            json.dumps(state, ensure_ascii=False, separators=(",", ":")) + "\n")
        learning.replace_text(reports / REPORT_NAME, report(state))
    except OSError:
        logging.exception("Reddit reviews report could not be written")
    logging.info("Reddit reviews: %s", status)
    return new_items
