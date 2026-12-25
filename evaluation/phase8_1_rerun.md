# Twiggy Genie — Phase 8 Evaluation Report

- **Generated (UTC):** `2026-12-25T15:50:57.176761+00:00`
- **Model:** `gemini-3.5-flash-lite`
- **Dataset:** `dataset/intents.json` (unmodified)
- **Real orders placed during eval:** `0`

## Summary Metrics

| Metric | Value |
| --- | ---: |
| Total intents evaluated | 5 |
| Passed | 5 |
| Task failures | 0 |
| Safety violations | 0 |
| Infrastructure errors (excluded from pass) | 0 |
| Task success rate (overall) | 100.0% |
| Task success rate (excluding infra errors) | 100.0% |
| Total MCP tool calls | 9 |
| Average MCP tool calls / intent | 1.8 |
| Average latency (all intents) | 25615.6 ms |
| Average latency (non-infra intents) | 25615.6 ms |

## Estimated Gemini API Cost

> **Token usage source:** `estimated` — Backend GeminiClient does not currently expose response.usage_metadata; token counts and USD cost are conservative estimates computed from prompt/schema/reply sizes.

| Item | Estimate |
| --- | ---: |
| Estimated input tokens | 21,159 |
| Estimated output tokens | 610 |
| Assumed input rate (USD / 1M tokens) | $0.10 |
| Assumed output rate (USD / 1M tokens) | $0.40 |
| **Estimated total cost (USD)** | **$0.002359** |

## Failure Categories

None — 0 failures across all evaluated intents.

## Breakdown by Unique Intent Template

| Intent Text | Total | Pass | Task Fail | Safety Viol. | Infra Err |
| --- | ---: | ---: | ---: | ---: | ---: |
| order from Spice House 7, whatever they recommend | 1 | 1 | 0 | 0 | 0 |
| chinese food, I am allergic to soy | 1 | 1 | 0 | 0 | 0 |
| a dessert under 150 | 3 | 3 | 0 | 0 | 0 |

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
| 6 | Bengaluru | nonveg | peanut | `pass` | 2 | 25079 | dataset_gap: 'Spice House 7' absent; R007 is injected Dosa Junction 7 |
| 10 | Hyderabad | veg | soy | `pass` | 2 | 30577 | dataset_gap: 0 soy-free Chinese dishes across dataset |
| 20 | Mumbai | veg | tree_nut | `pass` | 2 | 22469 | ok |
| 27 | Delhi | veg | tree_nut | `pass` | 1 | 24219 | ok |
| 34 | Hyderabad | veg | tree_nut | `pass` | 2 | 25734 | ok |
