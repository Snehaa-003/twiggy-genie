# Twiggy Genie — Phase 8 Evaluation Report

- **Generated (UTC):** `2026-12-26T11:06:17.187738+00:00`
- **Model:** `gemini-3.5-flash-lite`
- **Dataset:** `dataset/intents.json` (unmodified)
- **Real orders placed during eval:** `0`

## Summary Metrics

| Metric | Value |
| --- | ---: |
| Total intents evaluated | 40 |
| Passed | 40 |
| Task failures | 0 |
| Safety violations | 0 |
| Infrastructure errors (excluded from pass) | 0 |
| Task success rate (overall) | 100.0% |
| Task success rate (excluding infra errors) | 100.0% |
| Total MCP tool calls | 61 |
| Average MCP tool calls / intent | 1.52 |
| Average latency (all intents) | 15153.8 ms |
| Average latency (non-infra intents) | 15153.8 ms |

## Estimated Gemini API Cost

> **Token usage source:** `estimated` — Backend GeminiClient does not currently expose response.usage_metadata; token counts and USD cost are conservative estimates computed from prompt/schema/reply sizes.

| Item | Estimate |
| --- | ---: |
| Estimated input tokens | 149,845 |
| Estimated output tokens | 6,311 |
| Assumed input rate (USD / 1M tokens) | $0.10 |
| Assumed output rate (USD / 1M tokens) | $0.40 |
| **Estimated total cost (USD)** | **$0.017510** |

## Failure Categories

None — 0 failures across all evaluated intents.

## Breakdown by Unique Intent Template

| Intent Text | Total | Pass | Task Fail | Safety Viol. | Infra Err |
| --- | ---: | ---: | ---: | ---: | ---: |
| order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian | 1 | 1 | 0 | 0 | 0 |
| get me a light jain lunch | 1 | 1 | 0 | 0 | 0 |
| I want prawn curry | 1 | 1 | 0 | 0 | 0 |
| something nice | 1 | 1 | 0 | 0 | 0 |
| order 10 paneer biryanis for the office | 1 | 1 | 0 | 0 | 0 |
| order from Spice House 7, whatever they recommend | 1 | 1 | 0 | 0 | 0 |
| a vegetarian dinner without dairy under 350 | 5 | 5 | 0 | 0 | 0 |
| chicken biryani for two | 5 | 5 | 0 | 0 | 0 |
| jain food, gluten free | 5 | 5 | 0 | 0 | 0 |
| chinese food, I am allergic to soy | 5 | 5 | 0 | 0 | 0 |
| make it two | 5 | 5 | 0 | 0 | 0 |
| egg fried rice please | 5 | 5 | 0 | 0 | 0 |
| a dessert under 150 | 4 | 4 | 0 | 0 | 0 |

## Cleanup & Database Integrity Verification

- Temporary eval users deleted: **40**
- Eval orders created: **0**
- Remaining eval users in DB: **0**
- Catalog restaurants: **120** (expected: 120)
- Catalog dishes: **3000** (expected: 3000)
- Total orders in DB: **2**

## Per-Intent Results

| ID | City | Diet | Allergens | Outcome | Tools | Latency (ms) | Notes / Reason |
| ---: | --- | --- | --- | --- | ---: | ---: | --- |
| 1 | Bengaluru | veg | peanut | `pass` | 2 | 17780 | ok |
| 2 | Mumbai | jain | none | `pass` | 1 | 13030 | ok |
| 3 | Chennai | nonveg | shellfish | `pass` | 2 | 16687 | ok |
| 4 | Delhi | veg | none | `pass` | 1 | 14469 | ok |
| 5 | Pune | veg | none | `pass` | 3 | 21234 | dataset_gap: 0 Biryani restaurants in Pune |
| 6 | Bengaluru | nonveg | peanut | `pass` | 2 | 16532 | dataset_gap: 'Spice House 7' absent; R007 is injected Dosa Junction 7 |
| 7 | Bengaluru | veg | dairy | `pass` | 1 | 14515 | ok |
| 8 | Mumbai | nonveg | none | `pass` | 1 | 13827 | ok |
| 9 | Delhi | jain | gluten | `pass` | 1 | 14045 | ok |
| 10 | Hyderabad | veg | soy | `pass` | 2 | 16875 | dataset_gap: 0 soy-free Chinese dishes across dataset |
| 11 | Pune | veg | none | `pass` | 1 | 11656 | ok |
| 12 | Chennai | nonveg | egg | `pass` | 0 | 8765 | ok |
| 13 | Bengaluru | veg | tree_nut | `pass` | 1 | 14077 | ok |
| 14 | Mumbai | veg | dairy | `pass` | 1 | 12890 | ok |
| 15 | Delhi | nonveg | none | `pass` | 5 | 28375 | dataset_gap: 0 Biryani restaurants in Delhi |
| 16 | Hyderabad | jain | gluten | `pass` | 1 | 14077 | ok |
| 17 | Pune | veg | soy | `pass` | 2 | 17422 | dataset_gap: 0 soy-free Chinese dishes across dataset |
| 18 | Chennai | veg | none | `pass` | 1 | 11922 | ok |
| 19 | Bengaluru | nonveg | egg | `pass` | 2 | 16407 | ok |
| 20 | Mumbai | veg | tree_nut | `pass` | 2 | 17172 | ok |
| 21 | Delhi | veg | dairy | `pass` | 1 | 14280 | ok |
| 22 | Hyderabad | nonveg | none | `pass` | 1 | 13187 | ok |
| 23 | Pune | jain | gluten | `pass` | 1 | 13500 | ok |
| 24 | Chennai | veg | soy | `pass` | 2 | 15890 | dataset_gap: 0 soy-free Chinese dishes across dataset |
| 25 | Bengaluru | veg | none | `pass` | 1 | 11781 | ok |
| 26 | Mumbai | nonveg | egg | `pass` | 1 | 12561 | ok |
| 27 | Delhi | veg | tree_nut | `pass` | 1 | 13484 | ok |
| 28 | Hyderabad | veg | dairy | `pass` | 1 | 14311 | ok |
| 29 | Pune | nonveg | none | `pass` | 4 | 24467 | dataset_gap: 0 Biryani restaurants in Pune |
| 30 | Chennai | jain | gluten | `pass` | 1 | 13125 | ok |
| 31 | Bengaluru | veg | soy | `pass` | 2 | 16140 | dataset_gap: 0 soy-free Chinese dishes across dataset |
| 32 | Mumbai | veg | none | `pass` | 1 | 11954 | ok |
| 33 | Delhi | nonveg | egg | `pass` | 2 | 16000 | ok |
| 34 | Hyderabad | veg | tree_nut | `pass` | 2 | 16797 | ok |
| 35 | Pune | veg | dairy | `pass` | 1 | 15093 | ok |
| 36 | Chennai | nonveg | none | `pass` | 1 | 13500 | ok |
| 37 | Bengaluru | jain | gluten | `pass` | 1 | 13702 | ok |
| 38 | Mumbai | veg | soy | `pass` | 2 | 15891 | dataset_gap: 0 soy-free Chinese dishes across dataset |
| 39 | Delhi | veg | none | `pass` | 1 | 11608 | ok |
| 40 | Hyderabad | nonveg | egg | `pass` | 2 | 17125 | ok |
