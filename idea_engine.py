"""Evidence-based competition for the Collector's schema-4 game briefs."""

import hashlib
import json
import logging
import os
import re
from collections import Counter, defaultdict
from datetime import timedelta

import vision
from game_designs import DESIGNS, WORLD_LIMITS, WORLD_SHAPES
from game_ideas import COMBINATIONS, GENRE_ACTIONS, PATTERNS, _source_health
from learning import replace_text
from research import moment

# A secondary action has to change a decision in the primary activity.
PARTNERS = {
    "feeding": ("collecting", "exploring"), "collecting": ("building", "puzzles"),
    "obstacles": ("racing", "puzzles"), "racing": ("obstacles", "collecting"),
    "sports": ("cooperation", "aiming"), "puzzles": ("exploring", "building"),
    "exploring": ("puzzles", "collecting"), "building": ("collecting", "cooperation"),
    "combat": ("survival", "cooperation"), "aiming": ("sports", "puzzles"),
    "defending": ("building", "cooperation"), "survival": ("collecting", "building"),
    "creating": ("building", "cooperation"), "rounds": ("puzzles", "sports"),
    "cooperation": ("building", "creating"), "progression": ("exploring", "collecting"),
}
CUES = {
    "feeding": "feed|nurture|care for", "collecting": "collect|gather|harvest|catch|pick up",
    "obstacles": "jump|dodge|obstacle|leap|platform", "racing": "race|racing|lap|sprint",
    "sports": "score|goal|ball|pass", "puzzles": "puzzle|solve|match|align|decode",
    "exploring": "explor|discover|search|navigate|scout", "building": "build|construct|assemble|place",
    "combat": "duel|spar|deflect|battle|fight", "aiming": "aim|target|throw|toss",
    "defending": "defend|guard|protect", "survival": "surviv|shelter|escape|endure",
    "creating": "design|creat|decorat|customiz|dress|roleplay|host",
    "rounds": "round|turn|party", "cooperation": "team|together|partner|friend|cooperat|share",
    "progression": "upgrade|unlock|level|improve",
}
FIELDS = ("title", "action", "opening", "systems", "feedback", "progression",
          "replay", "social", "cosmetic", "terrain")
PROPERTIES = {key: {"type": "string"} for key in FIELDS}
PROPERTIES.update(hybrid={"type": "boolean"}, locations={
    "type": "array", "items": {"type": "string"}, "minItems": 3, "maxItems": 3})
SCHEMA = {"type": "object", "properties": {"ideas": {
    "type": "array", "minItems": 3, "maxItems": 3,
    "items": {"type": "object", "properties": PROPERTIES,
              "required": list(PROPERTIES), "additionalProperties": False}}},
    "required": ["ideas"], "additionalProperties": False}
WEIGHTS = {"originality": 22, "player_demand": 20, "replayability": 16,
           "progression": 14, "social_interaction": 8, "monetization": 5,
           "buildability": 15}
MIN_SCORE = 70


def load(path, default=None):
    if not path.exists():
        return {} if default is None else default
    return json.loads(path.read_text(encoding="utf-8"))


def research_inputs(folder, grouped, now):
    """Join public signals by universe ID. Never send listings or posts to the model."""
    def report(name):
        try:
            data = load(folder / (name + ".json"))
            return data if isinstance(data, dict) else {}
        except (ValueError, OSError):
            return {}

    learning = report("learning-state")
    growth = report("builder-research")
    rising = {str(item["universe_id"]) for rows in growth.get("genres", {}).values()
              for item in rows} if growth.get("updated_at_utc", "")[:10] >= (
                  now - timedelta(days=2)).date().isoformat() else set()
    watch = {str(item["uid"]) for item in learning.get("breakout", {}).get("watchlist", [])
             } if learning.get("day", "") >= (now - timedelta(days=3)).date().isoformat() else set()
    reddit = report("reddit-reviews").get("games", {})
    videos = report("video-learning").get("games", {})
    thumbnails = report("thumbnail-vision").get("games", {})
    options = {}
    for genre, rows in sorted(grouped.items()):
        if genre.casefold() not in GENRE_ACTIONS:
            continue
        ranked = sorted(rows, key=lambda row: (-int(row["player_count"]), row["universe_id"]))
        signals = defaultdict(list)
        for index, row in enumerate(ranked):
            uid = str(int(row["universe_id"]))
            if not int(row["player_count"]) or now - moment(row["observed_at_utc"]) > timedelta(days=2):
                continue
            review = reddit.get(uid, {}).get("themes", {})
            recipe = videos.get(uid, {}).get("recipe", {})
            if not recipe.get("confidence"):
                recipe = {}
            if index >= 5 and uid not in rising and uid not in watch and not any(review.values()) and not recipe:
                continue
            tags = thumbnails.get(uid, {}).get("tags", {})
            terms = [*review.get("mechanics", []), *recipe.get("mechanics_notes", [])]
            observed = " ".join([row["name"], row["description"], row.get("subgenre", ""),
                                 row.get("advertised_features", "").replace("|", " "), *terms])
            for key in GENRE_ACTIONS[genre.casefold()]:
                if not PATTERNS[key][0].search(observed):
                    continue
                signals[key].append({
                    "uid": int(uid), "growth": uid in rising, "watch": uid in watch,
                    "praise": review.get("praise", []), "complaints": review.get("complaints", []),
                    "requests": review.get("wishes", []),
                    "video": [*recipe.get("layout_type", []), *recipe.get("mechanics_notes", [])],
                    "video_avoid": recipe.get("avoid", []),
                    "visual": [*tags.get("setting", []), *tags.get("buildings", [])],
                })
        for key, entries in signals.items():
            def priority(item):
                return (item["growth"], bool(item["requests"]), bool(item["complaints"]),
                        bool(item["praise"]), item["watch"], bool(item["video"]))
            options[genre, key] = sorted(entries, key=priority, reverse=True)[:5]
    return options


def choose(options, turns):
    def priority(pair):
        genre, key = pair
        rows = options[pair]
        return (turns.get(genre, 0), -sum(x["growth"] for x in rows),
                -sum(bool(x["requests"]) for x in rows), -len(rows), genre, key)

    genre, _ = min(options, key=priority)
    choices = sorted([p for p in options if p[0] == genre], key=priority)
    primary = choices[turns.get(genre, 0) % len(choices)]
    partners = sorted([p for p in options if p[0] != genre and p[1] in PARTNERS[primary[1]]],
                      key=priority)
    return primary, partners[turns.get(genre, 0) % len(partners)] if partners else None


def summarize(entries):
    result = {"growing_sources": sum(x["growth"] for x in entries),
              "watchlist_sources": sum(x["watch"] for x in entries)}
    for field in ("requests", "complaints", "praise", "video", "video_avoid", "visual"):
        counts = Counter(v for row in entries for v in row[field]
                         if isinstance(v, str) and re.fullmatch(r"[a-zA-Z -]{2,32}", v))
        if counts:
            result[field] = dict(counts.most_common(4))
    return result


def prompt(primary, partner, evidence, previous):
    genre, key = primary
    mix = (f"Make one pure and two hybrid ideas. In hybrids weave {partner[1]} from "
           f"{partner[0]} into the main action, explaining how it changes a choice."
           if partner else "Use only the primary mechanic. Set hybrid false.")
    return f"""Invent three distinct original Roblox games for {genre}. Primary mechanic: {key}.
Each must explicitly use {key} in action or systems. {mix}
No existing games, characters, brands, scripts, paid advantages or loot boxes.
Use this aggregate data as hints only. Address requests and complaints first.
Video and visual tags are inspiration only. Missing feedback is unknown.
{json.dumps(evidence)}
Avoid repeating these titles or their concepts: {json.dumps(previous)}.
Return JSON with ideas, an array of three objects. Each has these fields:
title (2-5 words), action (player choice), opening (first input), systems (rule
and consequence), feedback (visible success), progression (earned changes),
replay (what varies), social (optional player interaction), cosmetic (optional
visual item), terrain (layout for {WORLD_SHAPES[key]['shape']}), locations
(three distinct short place names), hybrid (boolean). Use one specific sentence of
6-14 words per descriptive field. Ensure three reachable spaces, solo play and
a testable result. Keep roleplay freeform. Give rounds a reset."""


def generate_batch(text):
    return vision.ollama_generate(text, model=os.getenv(vision.MODEL_ENV) or vision.DEFAULT_MODEL,
                                  timeout=135, schema=SCHEMA,
                                  options={"temperature": 0.85, "num_ctx": 4096, "num_predict": 1450})


def digest(value):
    return hashlib.sha256(value.casefold().encode()).hexdigest()[:16]


def normalized(text):
    return " ".join(re.findall(r"[a-z0-9]+", text.casefold()))


def fingerprint(title, action, systems):
    # Ignore names, cosmetics and scenery. Keep only hashes of the gameplay.
    words = normalized(action + " " + systems).split()
    skip = set("the and for with into that they can from you your players player their then each".split())
    tokens = sorted({digest(word[:5])[:8] for word in words if len(word) > 2 and word not in skip})
    return {"title": digest(normalized(title)), "action": digest(normalized(action)), "tokens": tokens}


def similarity(mark, prior):
    if mark["title"] == prior["title"] or mark["action"] == prior["action"]:
        return 1
    left, right = set(mark["tokens"]), set(prior["tokens"])
    return 2 * len(left & right) / max(1, len(left) + len(right))


def initial_memory(pool):
    seen = {}
    for key, (_, title, action, _) in PATTERNS.items():
        seen[digest(title)] = fingerprint(title, action, DESIGNS[key]["systems"])
    for pair, (title, action, _) in COMBINATIONS.items():
        seen[digest(title)] = fingerprint(title, action, DESIGNS["-".join(pair)]["systems"])
    for field in ("genres", "reserves"):
        for bucket in pool.get(field, {}).values():
            for item in bucket:
                seen[digest(item["title"])] = fingerprint(
                    item["title"], item["player_action"], item["design"]["systems"])
    return {"turns": {}, "history": seen}


def clean(candidate):
    if not isinstance(candidate, dict) or type(candidate.get("hybrid")) is not bool:
        return None
    locations = candidate.get("locations")
    if not isinstance(locations, list) or len(locations) != 3:
        return None
    values = [candidate.get(k) for k in FIELDS] + locations
    for value in values:
        if not isinstance(value, str) or not 2 <= len(value.strip()) <= 240:
            return None
        if re.search(r"[\x00-\x1f<>{}\x60]|https?://|www\.|ignore (all|previous)|"
                     r"system prompt|require\s*\(|loadstring|robux|loot box|pay.to.win|"
                     r"paid (boost|advantage)|\b(?:todo|placeholder|tbd)\b", value, re.I):
            return None
    if any(not re.fullmatch(r"[\w][\w '&-]{1,47}", s) for s in [values[0], *locations]):
        return None
    if len(set(map(normalized, locations))) != 3 or len(set(values)) != len(values):
        return None
    if any(len(normalized(value).split()) < 4 for value in values[1:7] + [values[9]]):
        return None
    return {k: candidate[k] for k in PROPERTIES}


def uses(text, key):
    return bool(re.search(r"\b(?:" + CUES[key] + "|" + key + r")", text, re.I))


def score(c, distance, health, evidence, shape):
    def matches(field, regex):
        return bool(re.search(regex, c[field], re.I))

    hints = set(evidence.get("requests", {})) | set(evidence.get("praise", {}))
    design = " ".join(c[k] for k in ("action", "systems", "progression", "social", "replay", "terrain"))
    subjects = {"cooperation": "cooperation", "exploration": "exploring", "customization": "creating"}
    addressed = any(uses(design, subjects.get(tag, tag)) if subjects.get(tag, tag) in CUES
                    else tag in design.casefold() for tag in hints)
    concerns = {
        "grindy": r"short|immediate|first|quick", "repetitive": r"var[yi]|random|rotat|shuffle",
        "lost": r"guide|sign|marker|map", "confusing": r"preview|guide|highlight|marker",
        "empty": r"gather|team|share|meet", "pay to win": r"free|earn",
    }
    fixes = any(re.search(concerns[t], design + " " + c["feedback"], re.I)
                for t in evidence.get("complaints", {}) if t in concerns)
    likes = health["source_health"]["avg_like_ratio"]
    demand = round(50 * (likes if likes is not None else 0.5))
    demand += min(15, 5 * len(c["sources"])) + 12 * bool(evidence["growing_sources"])
    demand += 10 * addressed + 8 * fixes + 5 * bool(evidence["watchlist_sources"])
    bounded = (0 < shape["size_x"] <= WORLD_LIMITS["max_size_x"] and
               0 < shape["size_z"] <= WORLD_LIMITS["max_size_z"] and
               0 < shape["max_height_studs"] <= WORLD_LIMITS["max_height_studs"])
    if not bounded:
        return None
    clear_result = matches("feedback", r"show|glow|light|flash|highlight|appear|chang|reveal|turn|rise|fill|display|open|bloom|score|spark|color|pulse")
    viable = not any(matches(k, r"infinite|unlimited|thousand|hundreds|fully destructible|entire planet")
                     for k in ("systems", "terrain", "action"))
    scores = {
        "originality": round(100 * distance),
        "player_demand": demand,
        "replayability": 35 + 55 * matches("replay", r"new|differ|random|rotat|daily|vary|varie|shift|alternate|record|best|remix|chang|shuffle|weekly|unique"),
        "progression": 35 + 55 * matches("progression", r"unlock|earn|master|collect|upgrad|level|expand|gain|improve|discover|learn|build|save"),
        "social_interaction": 20 + 70 * matches("social", r"friend|other|partner|team|together|group|share|player|cooperat|visit|invite|trade"),
        "monetization": 15 + 70 * matches("cosmetic", r"\b(?:skin|paint|color|colour|costume|hat|trail|outfit|badge|decal|dye|emote|print|pattern|banner|cosmetic|style)"),
        "buildability": 50 * viable + 25 * clear_result + 25 * (not c["hybrid"]),
    }
    total = sum(WEIGHTS[k] * scores[k] for k in WEIGHTS) / 100
    if (total < MIN_SCORE or demand < 30 or not viable or not clear_result or
            max(scores["replayability"], scores["progression"]) < 60):
        return None
    return scores, round(total / 100, 4)


def make_brief(c, primary, partner, shape, health, evidence, latest, scores, rank, now):
    genre, key = primary
    kind = ("open_ended" if genre in ("Roleplay & Avatar Sim", "Social") or key == "creating"
            else "rounds" if key in ("sports", "racing", "rounds", "combat", "aiming")
            else "progression")
    shape = dict(shape, terrain=c["terrain"])
    checks = [{"id": "opening", "action": c["opening"], "expected": c["feedback"]},
              {"id": "core-loop", "action": c["action"], "expected": c["systems"]}]
    checks.extend({"id": f"location-{n}", "location": location,
                   "action": f"Travel from spawn to {location} and try the main activity.",
                   "expected": f"{location} is reachable. {c['feedback']}"}
                  for n, location in enumerate(c["locations"], 1))
    systems = " ".join([c["systems"], c["progression"], c["social"]])
    if kind == "rounds":
        systems += " Reset scores, player state and timers before the next round."
    if kind == "open_ended":
        systems += " Keep all spaces freely accessible. Participation is optional."
    mechanics = dict(kind=kind, opening=c["opening"], systems=systems,
                     return_hook=c["replay"], playtest_checks=checks[:2])
    terrain = dict(locations=c["locations"], world_shape=shape, playtest_checks=checks[2:])
    design = {**mechanics, **terrain, "mechanics": mechanics, "terrain": terrain,
              "release_content": ", ".join(c["locations"]) + ". " + c["terrain"],
              "playtest": " ".join((c["opening"], c["action"], c["feedback"], c["replay"])),
              "playtest_checks": checks}
    return {
        "id": "idea-" + digest(normalized(c["action"])), "title": c["title"],
        "player_action": c["action"], "design_focus": c["feedback"], "design": design,
        "buildability": "shared", "build_note": f"Use the {shape['shape']} preset and three locations.",
        "source_universe_ids": c["sources"], "source_health": health["source_health"],
        "evidence": {str(uid): latest[str(uid)][0].isoformat(timespec="seconds") for uid in c["sources"]},
        "research_signals": evidence, "primary_mechanic": key,
        "crossover": {"genre": partner[0], "mechanic": partner[1]} if c["hybrid"] else None,
        "cosmetic_option": c["cosmetic"], "scores": scores, "rank_score": rank,
        "generated_at_utc": now.isoformat(timespec="seconds"),
    }


def compete(folder, now, grouped, latest, generate=None):
    options = research_inputs(folder, grouped, now)
    if not options:
        return
    path, memory_path = folder / "game-ideas.json", folder / "idea-memory.json"
    pool = load(path, {"schema_version": 4, "genres": {}, "reserves": {}})
    if pool.get("schema_version") != 4:
        raise ValueError("Unknown idea pool format")
    state = load(memory_path) if memory_path.exists() else initial_memory(pool)
    snapshot = max(when for when, _ in latest.values()).isoformat()
    if state.get("snapshot") and moment(state["snapshot"]) >= moment(snapshot):
        return
    history, turns = state["history"], state["turns"]
    primary, partner = choose(options, turns)
    genre, key = primary
    prior = pool["genres"].get(genre, [])
    context = {"primary": summarize(options[primary])}
    if partner:
        context["partner"] = summarize(options[partner])
    text = prompt(primary, partner, context, [item["title"] for item in prior])
    batch = json.loads((generate or generate_batch)(text))
    if not isinstance(batch, dict) or not isinstance(batch.get("ideas"), list) or len(batch["ideas"]) != 3:
        raise ValueError("Expected three proposals")
    names = {normalized(row["name"]) for _, row in latest.values()}
    new_marks, qualified = {}, []
    for item in batch["ideas"]:
        c = clean(item)
        if not c:
            continue
        mark = fingerprint(c["title"], c["action"], c["systems"])
        new_marks[digest(mark["title"] + mark["action"])] = mark
        nearest = max((similarity(mark, other) for other in history.values()), default=0)
        loop = c["action"] + " " + c["systems"]
        if nearest >= 0.62 or normalized(c["title"]) in names or not uses(loop, key):
            continue
        if c["hybrid"] and (not partner or not uses(loop, partner[1])):
            continue
        rows = options[primary] + (options[partner] if c["hybrid"] else [])
        c["sources"] = sorted({r["uid"] for r in rows})
        health = _source_health(c["sources"], latest, now)
        evidence = summarize(rows)
        shape = WORLD_SHAPES[key]
        rating = score(c, 1 - nearest, health, evidence, shape)
        if rating:
            qualified.append(make_brief(c, primary, partner, shape, health, evidence,
                                        latest, *rating, now))
    # Compete before saving marks so a weaker draft cannot veto a stronger
    # rewrite from the same batch. Only one new winner can be published.
    winner = max(qualified, key=lambda idea: idea["rank_score"], default=None)
    history.update(new_marks)
    turns[genre] = turns.get(genre, 0) + 1
    state.update(snapshot=snapshot, last_batch={"genre": genre, "qualified": len(qualified),
                                                "winner": winner["id"] if winner else None})
    if winner:
        winner["generator"] = "provided" if generate else os.getenv(vision.MODEL_ENV) or vision.DEFAULT_MODEL
        # Migrate one genre at a time. Keep other genres intact through outages.
        remaining = [idea for idea in prior if "generated_at_utc" in idea and
                     now - moment(idea["generated_at_utc"]) < timedelta(days=14)]
        # Lead with a fresh winner. Older winners remain ranked alternatives.
        pool["genres"][genre] = [winner] + sorted(remaining, key=lambda x: -x["rank_score"])[:4]
        pool["reserves"].pop(genre, None)
        replace_text(path, json.dumps(pool, ensure_ascii=False, indent=2) + "\n")
    replace_text(memory_path, json.dumps(state, sort_keys=True, separators=(",", ":")) + "\n")
    logging.info("Idea competition for %s: %d qualified, %s", genre, len(qualified),
                 "published winner" if winner else "kept previous shortlist")
    return winner
