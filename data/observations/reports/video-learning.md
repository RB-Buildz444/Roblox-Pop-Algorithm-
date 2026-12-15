# Video learning

Map patterns learned from gameplay/review videos of breakout games, checked against a popular benchmark. Patterns are trusted only once confirmed across 2+ games; recipes mix proven patterns with one new-combination slot so maps stay varied.

Last run: 2026-12-15

## Last run health

Healthy run — tools present, every chosen video produced evidence.
Tools: yt-dlp present, ffmpeg present, JS runtime present. Videos chosen: 4 (0 cache hits); transcripts: 1; frames sampled: 64, tagged: 64; empty videos: 0.
Fetch failures by class (attempts, 3 videos affected): format_unavailable×4, http_429×2, no_output×4, po_token×6. Full yt-dlp errors are in the workflow run log.

## Games studied

- **Steal An Egg** (10563114921, Simulation, popular_benchmark): layout ['static', 'open', 'track'], hub static, places ['forest', 'cave', 'market', 'shop', 'base', 'dragon forge'], style ['green', 'white', 'blue', 'red'], avoid ['broken', 'low chance', 'expensive', 'hard to get'] (confidence 1.0).
- **[ UPDATE 1.0 ] Anime Genesis** (10769536915, Action, breakout): layout [], hub None, places [], style [], avoid [] (confidence 0.0).
- **Dodge the Bull 🐂** (10778698170, Action, breakout): layout [], hub None, places [], style [], avoid [] (confidence 0.0).
- **Illegal Bugs** (10780040818, Simulation, breakout): layout ['grid', 'maze', 'path'], hub grid, places [], style ['pink', 'blue', 'purple', 'white'], avoid [] (confidence 1.0).
- **Jujutsu Shenanigans** (3508322461, Action, popular_benchmark): layout [], hub None, places [], style [], avoid [] (confidence 0.0).
- **[UPDATE] Real Futsal** (7866265085, Sports & Racing, breakout): layout ['field', 'stadium', 'empty'], hub field, places [], style ['green', 'white', 'red', 'black'], avoid [] (confidence 1.0).

## Confirmed patterns (2+ games)

- `districts:indoor` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `districts:arena` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `building_scale:none` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `colour_material_style:blue` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `colour_material_style:white` score 0.25, 3 games, roles {'breakout': 2, 'popular_benchmark': 1}
- `backdrop:indoor` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `colour_material_style:green` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `colour_material_style:red` score 0.25, 2 games, roles {'breakout': 1, 'popular_benchmark': 1}
- `districts:desert` score 0.00, 2 games, roles {'breakout': 2}
- `landmarks_props:scoreboard` score 0.00, 2 games, roles {'breakout': 2}

## Suggested recipe combinations

- {"backdrop": "indoor", "building_scale": "none", "colour_material_style": "red", "districts": "indoor", "exploration": "landmarks_props:snowman", "generated_on": "2026-12-15", "landmarks_props": "snowman"}
- {"backdrop": "indoor", "building_scale": "none", "colour_material_style": "green", "districts": "arena", "exploration": "landmarks_props:soccer ball", "generated_on": "2026-12-15", "landmarks_props": "soccer ball"}
- {"backdrop": "indoor", "building_scale": "none", "colour_material_style": "blue", "districts": "desert", "exploration": "landmarks_props:soccer field", "generated_on": "2026-12-15", "landmarks_props": "soccer field"}
