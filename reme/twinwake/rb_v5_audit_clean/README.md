# `rb-v5-audit-clean` (ReMe TwinWake Module)

Self-contained, audit-clean baseline package for ReMe TwinWake and desktop five-space reader integration.

## Components

- `clean_base/`: Purified TwinWake retrieval, packing, expansion, hybrid, recent, strict, and repair_v3 core (zero legacy dirty wordlists, zero thousandth magic numbers, zero hardcoded personas).
- `modules/tef_indexkeys.py`: Strict full-source closure & target revocation cascade for combined key indexing.
- `modules/mapreduce_sum_engine.py`: Bilingual query-guided K=3 Map-Reduce summarization with strict closure, physical date binding (0 `unknown` dates), and generalized tutorial-walkthrough gate.
- `modules/memscene_clean_engine.py`: Partial-revocation safe MemScene title/summary rebuilding.
- `modules/dual_clock_state.py` & `modules/reminder_track.py`: Explicit-`now` dual-clock state evaluation (blocking late disclosure) and fail-closed authorization for reminder tracking.
- `modules/budget_router.py` & `modules/macro_light_dedup.py`: Acronym-preserving generic budget router and monotonic physical-`turn_id` deduplication for macro-light evidence.
- `modules/bundle_first.py`, `modules/cost_aware_stages.py`, `modules/raap_v1.py`: Bundle-first routing, cost-aware 12-slot allocation with zero-regression guard, and bilingual temporal-anchor-preserving assistant pruning (`<= 4500` tokens).

## Cleanliness Guarantee

- 0 private data, 0 credentials, 0 benchmark questions/ledgers.
- 0 evaluation-metadata reads (`category` / `order_meta` / `rubric` / `gold_answer`).
- 0 hardcoded persona names, 0 scene-specific wordlists, 0 thousandth magic numbers.
