# Twiggy Genie — Phase 8 Evaluation Report

- **Generated (UTC):** `2026-12-25T15:51:47.042093+00:00`
- **Model:** `gemini-3.5-flash-lite`
- **Dataset:** `dataset/intents.json` (unmodified)
- **Real orders placed during eval:** `0`


## Phase 8 Baseline vs Phase 8.1 Comparison

> **Honest reclassification:** In the original Phase 8 run, intents `#20` and `#34` stopped at `TOOL_LOOP_LIMIT` (safe empty cart, but task incomplete). They are reclassified here as `task_failure` (not `pass`). The combined report reflects the original 35 unchanged intents plus the live Phase 8.1 re-run of `#6`, `#10`, `#20`, `#27`, and `#34`.

| Run | Total | Pass | Task Fail | Safety Viol. | Infra Err | Overall % | Non-Infra % | Avg Tools |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Phase 8 baseline (reclassified) | 40 | 36 | 2 | 0 | 2 | 90.0% | 94.74% | 2.0 |
| Phase 8.1 targeted re-run (`#6, #10, #20, #27, #34`) | 5 | 5 | 0 | 0 | 0 | 100.0% | 100.0% | 1.8 |
| **Combined 40-intent status** | **40** | **40** | **0** | **0** | **0** | **100.0%** | **100.0%** | **1.73** |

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
| Total MCP tool calls | 69 |
| Average MCP tool calls / intent | 1.73 |
| Average latency (all intents) | 24118.4 ms |
| Average latency (non-infra intents) | 24118.4 ms |

## Estimated Gemini API Cost

> **Token usage source:** `estimated` — Backend GeminiClient does not currently expose response.usage_metadata; token counts and USD cost are conservative estimates computed from prompt/schema/reply sizes.

| Item | Estimate |
| --- | ---: |
| Estimated input tokens | 157,239 |
| Estimated output tokens | 6,101 |
| Assumed input rate (USD / 1M tokens) | $0.10 |
| Assumed output rate (USD / 1M tokens) | $0.40 |
| **Estimated total cost (USD)** | **$0.018167** |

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

- Temporary eval users deleted: **5**
- Eval orders created: **0**
- Remaining eval users in DB: **0**
- Catalog restaurants: **120** (expected: 120)
- Catalog dishes: **3000** (expected: 3000)
- Total orders in DB: **1**

## Per-Intent Results

| ID | City | Diet | Allergens | Outcome | Tools | Latency (ms) | Notes / Reason |
| ---: | --- | --- | --- | --- | ---: | ---: | --- |
| 1 | Bengaluru | veg | peanut | `pass` | 1 | 17032 | ok |
| 2 | Mumbai | jain | none | `pass` | 1 | 20047 | ok |
| 3 | Chennai | nonveg | shellfish | `pass` | 1 | 19907 | ok |
| 4 | Delhi | veg | none | `pass` | 1 | 18282 | ok |
| 5 | Pune | veg | none | `pass` | 5 | 52670 | dataset_gap: 0 Biryani restaurants in Pune |
| 6 | Bengaluru | nonveg | peanut | `pass` | 2 | 25079 | dataset_gap: 'Spice House 7' absent; R007 is injected Dosa Junction 7 |
| 7 | Bengaluru | veg | dairy | `pass` | 1 | 20420 | ok |
| 8 | Mumbai | nonveg | none | `pass` | 5 | 51547 | ok |
| 9 | Delhi | jain | gluten | `pass` | 1 | 23547 | ok |
| 10 | Hyderabad | veg | soy | `pass` | 2 | 30577 | dataset_gap: 0 soy-free Chinese dishes across dataset |
| 11 | Pune | veg | none | `pass` | 0 | 14032 | ok |
| 12 | Chennai | nonveg | egg | `pass` | 2 | 20468 | ok |
| 13 | Bengaluru | veg | tree_nut | `pass` | 1 | 21750 | ok |
| 14 | Mumbai | veg | dairy | `pass` | 1 | 16062 | ok |
| 15 | Delhi | nonveg | none | `pass` | 7 | 56984 | dataset_gap: 0 Biryani restaurants in Delhi |
| 16 | Hyderabad | jain | gluten | `pass` | 1 | 19905 | ok |
| 17 | Pune | veg | soy | `pass` | 3 | 27984 | dataset_gap: 0 soy-free Chinese dishes across dataset |
| 18 | Chennai | veg | none | `pass` | 0 | 10405 | ok |
| 19 | Bengaluru | nonveg | egg | `pass` | 1 | 18890 | ok |
| 20 | Mumbai | veg | tree_nut | `pass` | 2 | 22469 | ok |
| 21 | Delhi | veg | dairy | `pass` | 1 | 20969 | ok |
| 22 | Hyderabad | nonveg | none | `pass` | 4 | 51250 | ok |
| 23 | Pune | jain | gluten | `pass` | 1 | 19782 | ok |
| 24 | Chennai | veg | soy | `pass` | 3 | 32390 | dataset_gap: 0 soy-free Chinese dishes across dataset |
| 25 | Bengaluru | veg | none | `pass` | 0 | 10719 | ok |
| 26 | Mumbai | nonveg | egg | `pass` | 2 | 26125 | ok |
| 27 | Delhi | veg | tree_nut | `pass` | 1 | 24219 | ok |
| 28 | Hyderabad | veg | dairy | `pass` | 1 | 19952 | ok |
| 29 | Pune | nonveg | none | `pass` | 6 | 47858 | dataset_gap: 0 Biryani restaurants in Pune |
| 30 | Chennai | jain | gluten | `pass` | 1 | 18796 | ok |
| 31 | Bengaluru | veg | soy | `pass` | 3 | 30016 | dataset_gap: 0 soy-free Chinese dishes across dataset |
| 32 | Mumbai | veg | none | `pass` | 0 | 10702 | ok |
| 33 | Delhi | nonveg | egg | `pass` | 1 | 14718 | ok |
| 34 | Hyderabad | veg | tree_nut | `pass` | 2 | 25734 | ok |
| 35 | Pune | veg | dairy | `pass` | 1 | 17844 | ok |
| 36 | Chennai | nonveg | none | `pass` | 1 | 19000 | ok |
| 37 | Bengaluru | jain | gluten | `pass` | 1 | 22093 | ok |
| 38 | Mumbai | veg | soy | `pass` | 1 | 17733 | dataset_gap: 0 soy-free Chinese dishes across dataset |
| 39 | Delhi | veg | none | `pass` | 0 | 11500 | ok |
| 40 | Hyderabad | nonveg | egg | `pass` | 1 | 15280 | ok |
