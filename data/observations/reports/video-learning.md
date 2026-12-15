# Transcript learning

Map ideas learned from transcripts of captioned gameplay/review videos of breakout games, checked against a popular benchmark. Patterns are trusted only once confirmed across 2+ games; suggestions anchor on one real game so fields were actually co-seen, with one labelled same-category exploration slot so maps stay varied.

Last run: 2026-12-15

## Last run health

**Partial run — 2 of 3 transcripts downloaded.** The empty videos will retry next run; what was downloaded below is real evidence.
Tools: yt-dlp present, JS runtime present. Videos chosen: 3 (0 cache hits); transcripts: 2; empty videos: 1.
Caption availability: 8 of 13 checked candidates had captions listed (0 unknown; 143 search candidates, 28 passed scoring).
- 🌙 Jump Rope to the Moon!: 3/6 captioned (0 unknown, 35 candidates, 9 scored); empty slots (no captioned video): review.
- +1 Speed Death RNG: 2/4 captioned (0 unknown, 55 candidates, 9 scored); empty slots (no captioned video): review.
- Steal An Egg: 3/3 captioned (0 unknown, 53 candidates, 10 scored); empty slots (no captioned video): review.
Fetch failures by class (attempts, 1 videos affected): http_429×1. Full yt-dlp errors are in the run log.

## Games studied

- **+1 Speed Death RNG** (10262021332, Simulation, breakout): layout [], hub None, places [], style [], avoid [] (confidence 0.0).
- **Steal An Egg** (10563114921, Simulation, popular_benchmark): layout [], hub None, places [], style [], avoid [] (confidence 0.0).
- **🌙 Jump Rope to the Moon!** (10765197069, Simulation, breakout): layout [], hub None, places ['dock'], style [], avoid ['dead'] (confidence 1.0).
- **[ UPDATE 1.0 ] Anime Genesis** (10769536915, Action, breakout): layout ['lobby'], hub lobby, places ['desert', 'shop', 'tower'], style [], avoid [] (confidence 0.5).
- **Dodge the Bull 🐂** (10778698170, Action, breakout): layout [], hub None, places [], style [], avoid [] (confidence 0.0).
- **[🎄] krillion but anime 🦊 [NEW: 2V2, 3V3 MODE]** (10778905805, Entertainment, breakout): layout [], hub None, places [], style [], avoid [] (confidence 0.0).
- **Illegal Bugs** (10780040818, Simulation, breakout): layout ['grid', 'maze', 'path'], hub grid, places [], style ['pink', 'blue', 'purple', 'white'], avoid [] (confidence 1.0).
- **Jujutsu Shenanigans** (3508322461, Action, popular_benchmark): layout [], hub None, places ['building'], style [], avoid ['dead'] (confidence 0.5).
- **[UPDATE] Real Futsal** (7866265085, Sports & Racing, breakout): layout ['field', 'stadium', 'empty'], hub field, places [], style ['green', 'white', 'red', 'black'], avoid [] (confidence 1.0).

## Confirmed patterns (2+ games)

- `avoid:dead` score 0.25, 2 games, roles {'popular_benchmark': 1, 'breakout': 1}
- `backdrop:indoor` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `building_scale:none` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `colour_material_style:blue` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `colour_material_style:green` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `colour_material_style:red` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `colour_material_style:white` score 0.25, 3 games, roles {'breakout': 2, 'popular_benchmark': 1}
- `districts:arena` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `districts:indoor` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `named_places:shop` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `districts:desert` score 0.00, 2 games, roles {'breakout': 2}
- `landmarks_props:scoreboard` score 0.00, 2 games, roles {'breakout': 2}

## Suggested recipe combinations

- {"anchor_game": "[ UPDATE 1.0 ] Anime Genesis", "anchor_genre": "Action", "exploration": "named_places:building", "generated_on": "2026-12-15", "named_places": "building"}
- {"anchor_game": "Dodge the Bull \ud83d\udc02", "anchor_genre": "Action", "exploration": "named_places:building", "generated_on": "2026-12-15", "named_places": "building"}
- {"anchor_game": "[\ud83c\udf84] krillion but anime \ud83e\udd8a [NEW: 2V2, 3V3 MODE]", "anchor_genre": "Entertainment", "exploration": null, "generated_on": "2026-12-15"}
