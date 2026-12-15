# Video learning

Map ideas learned from transcripts of captioned gameplay/review videos of breakout games, checked against a popular benchmark (frame/vision tagging on hold). Patterns are trusted only once confirmed across 2+ games; suggestions anchor on one real game so fields were actually co-seen, with one labelled same-category exploration slot so maps stay varied.

Last run: 2026-12-15

## Last run health

**DEGRADED RUN — little or nothing was learned.** Missing tools: none; 2 of 4 videos came back empty (no transcript, no tagged frames) and will retry next run; empty recipes below are not evidence about those games.
Mode: vision OFF (on hold, transcript-first). Tools: yt-dlp present, JS runtime present. Videos chosen: 4 (0 cache hits); transcripts: 2; frames sampled: 0, tagged: 0; empty videos: 2.
Caption availability: 4 of 4 checked candidates had captions listed (0 unknown).
- [ UPDATE 1.0 ] Anime Genesis: 2/2 captioned.
- [🎄] krillion but anime 🦊 [NEW: 2V2, 3V3 MODE]: 0/0 captioned; empty slots (no captioned video): review, gameplay.
- Jujutsu Shenanigans: 2/2 captioned.
Fetch failures by class (attempts, 2 videos affected): format_unavailable×4, http_429×4. Full yt-dlp errors are in the workflow run log.

## Games studied

- **Steal An Egg** (10563114921, Simulation, popular_benchmark): layout ['static', 'open', 'track'], hub static, places ['forest', 'cave', 'market', 'shop', 'base', 'dragon forge'], style ['green', 'white', 'blue', 'red'], avoid ['broken', 'low chance', 'expensive', 'hard to get'] (confidence 1.0).
- **[ UPDATE 1.0 ] Anime Genesis** (10769536915, Action, breakout): layout ['lobby'], hub lobby, places ['desert', 'shop', 'tower'], style [], avoid [] (confidence 0.5).
- **Dodge the Bull 🐂** (10778698170, Action, breakout): layout [], hub None, places [], style [], avoid [] (confidence 0.0).
- **[🎄] krillion but anime 🦊 [NEW: 2V2, 3V3 MODE]** (10778905805, Entertainment, breakout): layout [], hub None, places [], style [], avoid [] (confidence 0.0).
- **Illegal Bugs** (10780040818, Simulation, breakout): layout ['grid', 'maze', 'path'], hub grid, places [], style ['pink', 'blue', 'purple', 'white'], avoid [] (confidence 1.0).
- **Jujutsu Shenanigans** (3508322461, Action, popular_benchmark): layout [], hub None, places ['building'], style [], avoid ['dead'] (confidence 0.5).
- **[UPDATE] Real Futsal** (7866265085, Sports & Racing, breakout): layout ['field', 'stadium', 'empty'], hub field, places [], style ['green', 'white', 'red', 'black'], avoid [] (confidence 1.0).

## Confirmed patterns (2+ games)

- `backdrop:indoor` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `building_scale:none` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `colour_material_style:blue` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `colour_material_style:green` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `colour_material_style:red` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `colour_material_style:white` score 0.25, 3 games, roles {'breakout': 2, 'popular_benchmark': 1}
- `districts:arena` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `districts:indoor` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `named_places:shop` score 0.25, 2 games, roles {'popular_benchmark': 1, 'breakout': 1}
- `districts:desert` score 0.00, 2 games, roles {'breakout': 2}
- `landmarks_props:scoreboard` score 0.00, 2 games, roles {'breakout': 2}

## Suggested recipe combinations

- {"anchor_game": "Dodge the Bull \ud83d\udc02", "anchor_genre": "Action", "exploration": "layout_type:lobby", "generated_on": "2026-12-15", "layout_type": "lobby"}
- {"anchor_game": "[\ud83c\udf84] krillion but anime \ud83e\udd8a [NEW: 2V2, 3V3 MODE]", "anchor_genre": "Entertainment", "exploration": null, "generated_on": "2026-12-15"}
- {"anchor_game": "Illegal Bugs", "anchor_genre": "Simulation", "backdrop": "indoor", "building_scale": "none", "colour_material_style": "blue", "districts": "indoor", "exploration": "landmarks_props:christmas tree", "generated_on": "2026-12-15", "landmarks_props": "christmas tree"}
