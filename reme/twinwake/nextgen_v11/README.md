# Steno TwinWake `nextgen_v11` — Green-Frozen Memory Components

Zero-dependency pure-Python stdlib components for long-horizon memory packing, proactive state gating, and strict evaluation auditing (0 VRAM, 0 query-time LLM calls).

## Component Matrix (`config.py` `DEFAULT_CONFIG`)

### Default-ON Green-Frozen (8 components)
- `enable_rb10_bpg`: 38.12 KB Stacked-GBDT + Bala long-assistant pruner with budget-pressure gating (`<= 4,500` tokens).
- `enable_dynamic_knapsack_v2`: Cross-slot utility-density knapsack allocator with temporal anchor locking, MemAnchor quota preservation, and deterministic pressure gating (`pressure_gate.py`).
- `enable_gatekeeper_5kb_body_only`: Pure-Python 28-tree 5.01 KB GBDT body-only state-change gatekeeper (`weights/state_change_gatekeeper.json`, threshold `0.55`, header timestamp stripped, no fabricated `due_iso`).
- `enable_wait_terminal_isolation`: Strictly isolates `SUPPRESSED_WAIT / PENDING / EXPIRED / CONFLICT` from Cold Log deletion.
- `enable_actionable_clock_filter`: Clock-track filter admitting only causally visible `ACTIONABLE` items within `[trig_start, eff_end)`.
- `enable_strict_zero_regression_gate`: Strict `losses == 0` regression gate and exact-ID Top-6 SHA-256 multiset verifier.
- `enable_judge_receipt_recompute_audit`: Fail-closed SQLite judge receipt independent recomputation auditor (v2.3).
- `enable_dynamic_non_terminal_audit`: Zero-hardcoded dynamic non-terminal suppression auditor.

### Default-OFF Experimental Flags (4 components, full source & tests included)
- `enable_eo_frames`: Strict fail-closed V3.1 two-tier episodic event frames (`list`-only `source_turn_ids`, ISO-to-microsecond normalization).
- `enable_state_v231`: Bi-temporal state resolver with `previous_value` authorization closure, future-effective `SCHEDULED` tombstones, and NL-routed EO/TR silence.
- `enable_trigger_vba_gate`: Read-time post-open counter-evidence gate with word-boundary lexical quote verification and 0-token true silence.
- `enable_trigger_cir`: Calendar Interval Resolution UTC deadline window hook.

### Locked-Disabled (3 components, hard-locked to `False`)
- `enable_sum_frames`, `enable_resident_active_ledger`, `enable_prior_based_extraction`.

## Runtime Environment Switch
- `REME_TWINWAKE_V11_KNAPSACK=1` (default enabled): enables deterministic pressure-gate observability and Knapsack v2 integration hooks in `reme/twinwake/l4_pack.py`. Set to `0` for instant rollback.
