"""Run the optional idea competition separately and render the saved pitches."""
import argparse
import html
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import collector
import game_ideas
from idea_engine import load
from learning import replace_text


def plain(value):
    """Keep generated titles and actions inside their Markdown cells."""
    text = html.escape(" ".join(str(value).split()), quote=False)
    return re.sub(r"([\\|`*_\[\]~])", r"\\\1", text)


def batch_summary(state):
    batch = state.get("last_batch")
    if not batch:
        return "No competition recorded yet."
    drafts = sum(len(a.get("proposals", [])) for a in batch["attempts"])
    if any("error" in a for a in batch["attempts"]):
        outcome = "revision failed, previous picks retained"
    elif batch["winner"]:
        outcome = f"{batch['qualified']} qualified, one published"
    else:
        outcome = "none qualified, previous picks retained"
    return f"{plain(batch['genre'])} · {drafts} drafts reviewed · {outcome}."


def render(pool, state):
    genres = pool.get("genres", {})
    count = sum(map(len, genres.values()))
    lines = ["# Game ideas by genre", "",
             f"**{count} active pitches across {len(genres)} genres**", ""]
    if state.get("last_batch"):
        stamp = plain(state["snapshot"][:19].replace("T", " "))
        lines.extend([f"Last evaluated snapshot ({stamp} UTC) · {batch_summary(state)}", ""])
    ideas = [(item["generated_at_utc"], genre, item) for genre, items in genres.items()
             for item in items if item.get("generated_at_utc")]
    if ideas:
        stamp, genre, item = max(ideas, key=lambda entry: entry[0])
        lines.extend([f"## Latest saved pitch · {plain(item['title'])}", "",
                      f"{plain(genre)} · {plain(stamp[:10])} UTC", "",
                      plain(item["player_action"]), ""])
        design = item.get("design", {})
        for label, key in (("First move", "opening"), ("Reason to replay", "return_hook")):
            if design.get(key):
                lines.extend([f"**{label}** · {plain(design[key])}", ""])
    lines.extend(["Each genre starts with its current pick. Dates are in UTC. "
                  "Scores are design estimates out of 100.", "",
                  "[Full briefs and reserves](game-ideas.json) · [Evaluation history](idea-memory.json)", ""])
    for genre, items in sorted(genres.items()):
        lines.extend([f"## {plain(genre)}", "", "| Game | What you do | Score | Created |",
                      "|---|---|---:|---|"])
        for item in items:
            rank = item.get("rank_score")
            score = "—" if rank is None else f"{rank * 100:.1f}"
            day = (item.get("generated_at_utc") or "")[:10] or "Undated"
            lines.append(f"| {plain(item['title'])} | {plain(item['player_action'])} "
                         f"| {score} | {plain(day)} |")
        lines.append("")
    return "\n".join(lines)


def run(directory, now, generate=False):
    folder = directory / "reports"
    memory = folder / "idea-memory.json"
    before = load(memory).get("snapshot")
    if generate:
        if os.getenv("COLLECTOR_IDEAS") != "1":
            raise RuntimeError("Enable COLLECTOR_IDEAS to run the competition")
        winner = game_ideas.publish(directory, now, collector.read_rows)
    state = load(memory)
    pool = load(folder / "game-ideas.json")
    folder.mkdir(parents=True, exist_ok=True)
    replace_text(folder / "game-ideas.md", render(pool, state))
    if not generate:
        return
    if state.get("snapshot") == before:
        message = "No new eligible evidence. No competition ran."
    else:
        message = batch_summary(state)
        if winner:
            message += f" **{plain(winner['title'])}** · {plain(winner['player_action'])}"
    logging.info("%s", message)
    if summary := os.getenv("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as handle:
            handle.write(f"### Game ideas\n\n{message}\n")
    if state.get("snapshot") != before and any(
            "error" in a for a in state["last_batch"]["attempts"]):
        raise RuntimeError("Idea revision failed. The previous shortlist was preserved.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generate", action="store_true")
    parser.add_argument("--output-dir", type=Path, default=Path("data/observations"))
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    args = parser.parse_args()
    run(args.output_dir, datetime.now(timezone.utc), args.generate)
