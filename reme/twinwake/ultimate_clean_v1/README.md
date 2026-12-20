# TwinWake `Ultimate_Clean_v1`

`Ultimate_Clean_v1` is the clean, general-purpose memory retrieval and budget-aware packing baseline for ReMe TwinWake:

- **Clean Base (`clean_base/`)**: Removes legacy domain-specific wordlists, dead companion-expansion code, hardcoded persona labels, and fine-tuned magic numbers (normalized to clean decimal steps).
- **Combo 1 — Bundle-First (`bundle_first.py`)**: Deterministic complementary routing combining StateBundle and WidthQuery expansions before falling back to Cost-Aware Allocation or Clean Base.
- **Combo 2 — Cost-Aware 12-Slot Allocation (`cost_aware_stages.py`)**: Whole-role token forecasting + redundant-slot replacement + zero-regression guard to prevent fit-regime queries from crossing the 4,500-token cliff.
- **RAAP-v1 (`raap_v1.py`)**: Role-Aware Asymmetric Assistant Pruning with bilingual (EN/ZH) temporal/date anchor protection (±1 sentence context window), 100% verbatim user preservation, 100% exact substring fidelity, and hard `<= 4,500` token verification.

## Benchmark Summary (Public Aggregate Only)

- **Overall gain**: `+2.81 pp` over baseline (95% bootstrap CI `[+1.53, +4.15]`, statistically significant)
- **Overflow rescue**: `204 -> 0` (100% rescued within 4,500 tokens)
- **Partial user turns**: `135 -> 0`
- **Two-round full-score regressions**: `0`
- **Cleanliness**: `0` domain-specific dirty wordlists, `0` fine-tuned magic numbers, `0` private data
