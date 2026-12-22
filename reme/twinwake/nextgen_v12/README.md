# NextGen V12 Pure Retrieval Drop-In — Production Release (`nextgen_v12_retrieval_release`)

> - **Release Version**: `nextgen-v12-retrieval-v1.0`
> - **Model & Weight Version Mapping**: `product_version = v12-iter4.8-46f-50t` ↔ frozen weights `weights/reranker_tree_v12.json` internal metadata `version = reranker-gbdt-v4.7-green` (`37.45 KiB <= 40 KiB`, `38,345` bytes, 46 OOD features, `num_trees = 50`, `metadata.config.n_estimators = 50`, full 7-field LightGBM node schema).
> - **Architecture**: **Pure Retrieval Drop-In** — 4-Track Pure-CPU Multi-Path Recall (`@120`, quotas `12/14/14`) + 46-dim Vocabulary-Free OOD LambdaRank GBDT Reranker (`Top-12`) + pure-CPU acceleration engine verified within the `<= 0.15 pp` offline parity gate (`max |Δ| = 0.060 pp` across `BEAM-100K/500K/1M`; `Top-12` set overlap `99.76%–99.93%`, exact `Top-12` order match `93.12%–97.92%`, vectorized tree max error `1.33e-15`). 100% compatible with existing green-frozen downstream shells (`MemCell/MemAnchor` + `Pressure-Gated Knapsack v2`).
> - **Runtime Dependencies**: Zero third-party hard dependencies. Auto-enables NumPy-vectorized `FastVectorizedGBDT` (`backend="numpy_vec"`, `< 1e-12` GBDT tree-scoring parity vs `PureJsonGBDT` on identical feature matrices) when NumPy is installed, and seamlessly falls back to 100% standard-library `PureJsonGBDT` (`backend="pure_python"`) on bare CPython 3.12+.

---

## 1. Package Inventory

| Path                                                    | Role                                                                                                                                                                                                                                                                 |
| ------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `src/__init__.py`                                       | Clean public API exports                                                                                                                                                                                                                                             |
| `src/multipath_recall.py`                               | 4-Track Multi-Path Recall (`Dense + BM25F`, `2-Hop PPR`, `Temporal Anchor`, `Session Broad`) public entrypoint, snapshot cache & Audit-R8 security hardening (internal helpers in `src/_recall_utils.py`, `src/_recall_temporal.py`, & `src/_recall_tracks.py`)      |
| `src/joint_reranker.py`                                 | Dual-mode GBDT (`PureJsonGBDT` + `FastVectorizedGBDT`) & reranker entrypoint (internal 46-dim OOD feature extractor in `src/_reranker_features.py`)                                                                                                                  |
| `src/retrieval_engine.py`                               | Unified `NextGenV12RetrievalEngine` & `retrieve_and_rerank_fast` facade                                                                                                                                                                                              |
| `src/reme_adapter.py`                                   | Drop-in `ReMe` adapter with `REME_TWINWAKE_V12_RETRIEVAL` env toggle (default `'0'`), strict input-contract enforcement (`ValueError`/`TypeError`), isolated model/runtime fail-safe fallback to native `RRF@12`, and structured `runtime_trace`                     |
| `weights/reranker_tree_v12.json`                        | Frozen 46-feature / 50-tree champion GBDT weights (`38,345` bytes / `37.45 KiB`; `product_version = v12-iter4.8-46f-50t` ↔ internal JSON `version = reranker-gbdt-v4.7-green`)                                                                                       |
| `tests/test_v12_core.py`, `tests/test_v12_contracts.py` | Zero-disk-write self-test suite runnable under strict `sys.addaudithook` write-ban (`unittest discover -s tests`)                                                                                                                                                    |
| `BENCHMARK_VERIFICATION.json`                           | Machine-readable verification summary: 3-scale offline parity, BEAM-1M pure-CPU latency, release-package direct E2E online A/B, same-weight upstream reference (`iter10_5`), and historical predecessor / Nested OOF evolution references (`iter8`/`iter9`, `iter7`) |
| `verify_manifest.py`                                    | Standalone zero-dependency recursive SHA-256 & byte-size manifest verifier                                                                                                                                                                                           |
| `MANIFEST.json`                                         | Sealed cryptographic inventory of all release files                                                                                                                                                                                                                  |

---

## 2. Online Paired A/B Verification Summary (`BENCHMARK_VERIFICATION.json`)

All figures below are recorded in `BENCHMARK_VERIFICATION.json` under `online_ab_verifications`, strictly separated into: (1) direct release-package E2E runs (`release_package_direct_e2e`), (2) byte-identical frozen-weight upstream reference (`same_weight_upstream_experiments`, `iter10_5` only), (3) historical predecessor-model 46-feature reference runs (`historical_predecessor_experiments`, `iter8` & `iter9`), and (4) historical 5-fold Nested OOF anti-leakage reference (`historical_oof_experiments`, `iter7`).

### 2.1 Release-Package Direct End-to-End Online A/B (`release_package_direct_e2e`)

Executed directly with this standalone release package (`nextgen_v12_retrieval_release`, `weights/reranker_tree_v12.json`, SHA-256 `b2e409a824988ce1e003f1c42ccefcbfaba6871799db36a4a2fe709fd7d0c9aa`, `@120 -> Top-12`) against `RRF@12` in same-window online paired A/B:

| Benchmark     | Experiment ID & Protocol                                                    | Weight Artifact                                                                     | Arm A (`RRF@12`) | Arm B (V12 Release) |    Net Gain `Δ` | Verification & Statistical Evidence                                                                                                                                                                |
| ------------- | --------------------------------------------------------------------------- | ----------------------------------------------------------------------------------- | ---------------: | ------------------: | --------------: | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **BEAM-500K** | `iter19_v12_release_e2e_500k_ab`<br>Full-700 (35 unseen domains, Zero-Shot) | `nextgen_v12_retrieval_release`<br>`weights/reranker_tree_v12.json` (`b2e409a8...`) |        `69.595%` |       **`71.875%`** | **`+2.280 pp`** | `both_stop +2.360 pp`, Chat 95% CI `[+0.365, +4.239] pp`, perm `p = 0.0210`, `35/35` LOO, `18,541` judge subtasks `0` mismatch, `0` budget violations, E2E P50 `7.714 ms` (**PASS**)               |
| **BEAM-1M**   | `iter19_v12_release_e2e_1m_ab`<br>Full-700 (35 unseen domains, Zero-Shot)   | `nextgen_v12_retrieval_release`<br>`weights/reranker_tree_v12.json` (`b2e409a8...`) |        `69.942%` |       **`70.508%`** | **`+0.566 pp`** | `both_stop +0.246 pp`, Chat 95% CI `[-1.566, +2.783] pp`, `35/35` LOO, `17,711` judge subtasks `0` mismatch, `0` budget violations, `warm_snapshot` E2E P50 `9.85 ms` / P95 `13.343 ms` (**PASS**) |

### 2.2 Same-Weight Upstream Online A/B Reference (`same_weight_upstream_experiments`)

> **Provenance Boundary**: Only `iter10_5` below was executed on the byte-identical frozen 46-feature / 50-tree weights (`iter4_8_green_final`, internal version `reranker-gbdt-v4.7-green`, SHA-256 `b2e409a824988ce1e003f1c42ccefcbfaba6871799db36a4a2fe709fd7d0c9aa` — byte-for-byte identical to `weights/reranker_tree_v12.json`). Standalone release-package parity against that reference implementation is verified in Section 3.1 (`max |Δ| = 0.060 pp <= 0.15 pp`).

| Benchmark         | Experiment ID & Protocol                      | Weight Source                                              | Arm A (`RRF@12`) | Arm B (V12 Upstream) |    Net Gain `Δ` | Statistical Evidence                |
| ----------------- | --------------------------------------------- | ---------------------------------------------------------- | ---------------: | -------------------: | --------------: | ----------------------------------- |
| **LongMemEval-S** | `iter10_5` — 500Q (Strict Blackbox Zero-Shot) | `iter4_8_green_final` (same frozen weights, `b2e409a8...`) |        `76.000%` |        **`78.200%`** | **`+2.200 pp`** | `+11Q`, `30W/19L`, `P(>0) = 93.02%` |

### 2.3 Historical Predecessor-Model & Nested OOF Evolution References (`historical_predecessor_experiments` & `historical_oof_experiments`)

> **Provenance Boundary (NOT Identical to Final Frozen Release Weights)**: The three pre-packaging evolution runs below did **not** use the final frozen `weights/reranker_tree_v12.json` file (`b2e409a8...`):
>
> - `iter8` & `iter9` (`historical_predecessor_experiments`) used the predecessor 46-feature / 50-tree model `iter4_6_audit_green` (internal version `reranker-gbdt-v4.6-green`, SHA-256 `6eeaf070a5f4550ff74995ff6d6292dc41a5841ca62a6f27f89b8a58a62eeb11`).
> - `iter7` (`historical_oof_experiments`) used 5 fold-specific Nested OOF anti-leakage tree models (`iter4_5_audit_clean` / `oof_fold_0..4`, 39–43 features, 40–55 trees, SHA-256 prefixes `03ca13070943`, `5c5567ce5288`, `65247f71e869`, `cf78c8cfeeab`, `b1937aaaa0ed`), not a single frozen weight file.

| Benchmark     | Experiment ID & Protocol                 | Actual Weight Provenance                                                                                           | Arm A (`RRF@12`) | Arm B (V12 Historical) |    Net Gain `Δ` | Statistical Evidence                                              |
| ------------- | ---------------------------------------- | ------------------------------------------------------------------------------------------------------------------ | ---------------: | ---------------------: | --------------: | ----------------------------------------------------------------- |
| **BEAM-500K** | `iter8` — 35 domains / 700Q (Zero-Shot)  | Predecessor `iter4_6_audit_green` (`reranker-gbdt-v4.6-green`, `6eeaf070...`, **not** final frozen file)           |        `69.922%` |          **`71.409%`** | **`+1.486 pp`** | Chat 95% CI `[+0.150, +2.880] pp`, sign `p = 0.0252`, `35/35` LOO |
| **BEAM-1M**   | `iter9` — 35 domains / 700Q (Zero-Shot)  | Predecessor `iter4_6_audit_green` (`reranker-gbdt-v4.6-green`, `6eeaf070...`, **not** final frozen file)           |        `69.076%` |          **`70.785%`** | **`+1.708 pp`** | Chat 95% CI `[+0.297, +3.160] pp`, `35/35` LOO                    |
| **BEAM-100K** | `iter7` — 20 domains / 377Q (Nested OOF) | Predecessor 5-Fold Nested OOF `iter4_5_audit_clean` (`oof_fold_0..4`, 39–43f / 40–55t, **not** single frozen file) |        `72.521%` |          **`74.467%`** | **`+1.946 pp`** | `20/20` LOO                                                       |

---

## 3. Release-Package Offline Parity & Pure-CPU Latency Verification (`BENCHMARK_VERIFICATION.json`)

### 3.1 Three-Scale Offline Parity vs Frozen Reference (`iter4_8_green_final`)

All three scales pass within the `<= 0.15 pp` offline parity gate (`max |Δ| = 0.060 pp` across `BEAM-100K/500K/1M`; `Top-12` set overlap `99.76%–99.93%`, exact `Top-12` order match `93.12%–97.92%`, vectorized vs pure-Python tree max error `1.33e-15`):

| Scale         | Queries |      `Ev-R@12` (`Ref -> V12`, `Δ`) |    `All-Ev@12` (`Ref -> V12`, `Δ`) |             Max ` |        Δ | ` (`<= 0.15 pp`) | `Top-12` Set Overlap | Exact `Top-12` Match | Vec vs Py Max Err (`< 1e-12`) |
| ------------- | ------: | ---------------------------------: | ---------------------------------: | ----------------: | -------: | ---------------: | -------------------: | -------------------- | ----------------------------- |
| **BEAM-100K** |     336 | `79.502% -> 79.562%` (`+0.060 pp`) | `66.964% -> 66.964%` (`+0.000 pp`) | `0.060 pp` (PASS) | `99.90%` |         `97.92%` |    `1.33e-15` (PASS) |
| **BEAM-500K** |     629 | `64.809% -> 64.809%` (`+0.000 pp`) | `55.326% -> 55.326%` (`+0.000 pp`) | `0.000 pp` (PASS) | `99.93%` |         `96.34%` |    `1.33e-15` (PASS) |
| **BEAM-1M**   |     625 | `57.708% -> 57.712%` (`+0.004 pp`) | `38.400% -> 38.400%` (`+0.000 pp`) | `0.004 pp` (PASS) | `99.76%` |         `93.12%` |    `1.33e-15` (PASS) |

_(Note: `MRR@12` delta vs reference is `+0.0003` on BEAM-100K, `-0.0004` on BEAM-500K, and `0.0000` on BEAM-1M.)_

### 3.2 Pure-CPU Latency Disclosure (`BENCHMARK_VERIFICATION.json`)

**Benchmark Condition (`beam1m_cold_text_latency_200q`)**: `200 Queries, tok_cache=None, warm_snapshot, backend=numpy_vec, 0 GPU, 0 LLM`

| Stage                                                 |    P50 (ms) |   P95 (ms) | Gate                 |
| ----------------------------------------------------- | ----------: | ---------: | -------------------- |
| **End-to-End Cold-Text (`@120 -> Top-12`)**           | **`7.585`** | **`8.66`** | **PASS (`< 10 ms`)** |
| ↳ 4-Track Recall (`MultiPathRecallIndex`)             |     `4.097` |    `5.025` | —                    |
| ↳ Feature Extraction (7 Dead Pruned + Top-48 Cascade) |     `2.445` |    `2.898` | —                    |
| ↳ Vectorized GBDT (`FastVectorizedGBDT`, 50 trees)    |     `1.011` |    `1.221` | —                    |

**Full-700 Steady-State vs First Cold Snapshot Build Scope (`online_ab_verifications.release_package_direct_e2e[*].latency_conditions`)**:

- **Full-700 Direct E2E Measurements** (verbatim aligned with `BENCHMARK_VERIFICATION.json`, with `backend="numpy_vec"`, `tok_cache=null` (Python `None`), `gpu_used=false`, `llm_used=false`, `snapshot_state="warm_snapshot (steady-state queries after per-domain cold snapshot build)"`, `cold_snapshot_build_included_in_overall=true`):
  - `BEAM-500K` (`iter19_v12_release_e2e_500k_ab`): `cold_snapshot_builds=35`, `warm_snapshot_queries=665`, `e2e_p50_ms=7.714`, `overall_e2e_p95_ms_including_cold_builds=370.83`, `warm_snapshot_e2e_p50_ms=7.652`, `warm_snapshot_e2e_p95_ms=11.263`, `snapshot_state="warm_snapshot (steady-state queries after per-domain cold snapshot build)"`.
  - `BEAM-1M` (`iter19_v12_release_e2e_1m_ab`): `cold_snapshot_builds=37`, `warm_snapshot_queries=663`, `e2e_p50_ms=9.978`, `overall_e2e_p95_ms_including_cold_builds=367.47`, `warm_snapshot_e2e_p50_ms=9.85`, `warm_snapshot_e2e_p95_ms=13.343`, `snapshot_state="warm_snapshot (steady-state queries after per-domain cold snapshot build)"`.
- **Warm-Snapshot vs Cold-Build Clarification**: Both the 200-query benchmark (`7.585 ms` P50 / `8.66 ms` P95) and the Full-700 `warm_snapshot` figures measure steady-state query latency (where the verified visible snapshot for a domain/subset is already cached in the bounded LRU snapshot cache, `max_snapshots=8`, while text tokenization runs cold with `tok_cache=null` / Python `None`). The **first cold build** of a newly seen domain or newly mutated eligible subset incurs one-time snapshot construction overhead (BM25F/graph/temporal/session index construction) before subsequent queries hit the warm snapshot cache.

---

## 4. Hardened Engineering & Security Contracts

1. **Exact Nanosecond UTC Eligibility & Zero Bypasses**: Enforces `authorized is True`, `spoken_at <= now_ns`, and `known_at <= now_ns` using pure-integer ASCII-only (`re.ASCII`) nanosecond UTC parsing (rejecting fullwidth/non-ASCII digits); rejects `+1 ns` / `+100 ns` future records and `NaN`/`Inf`/`float`/`bool`/`None` `now_ns`; zero full-corpus pre-build in `MultiPathRecallIndex.__init__`; all internal bypass switches removed.
2. **Deep-Frozen Immutable `turn_record` Snapshots & Exact Structured State Signature**: Every verified visible snapshot deep-freezes its own copy of visible `turn_record` dicts at mint time, preventing caller in-place mutations from leaking post-revocation text or forging `turn_id`s; parent index live-checks eligibility, valid/unique `turn_id`, and an exact type-tagged immutable value-tuple state signature (zero Python `hash()` collapse, eliminating collisions such as integer `-1` vs `-2` or `1` vs `True` vs `1.0`, and incorporating `(type.__qualname__, repr, str, bool)` for non-primitive, non-container custom objects so identical-`repr`/distinct-`str`/distinct-`bool` values never collide) covering all snapshot-participating fields (`id`, `session`, `user`, `assistant`, `date`, `time`, `spoken_at`, `known_at`, `authorized`, `role`, `text`, `content`) on every call, so any in-place mutation invalidates stale cache entries and matches a freshly built index bit-for-bit on the same backend.
3. **Empty-Slot `WeakKeyDictionary` `TrustedTokCache`**: `__slots__ = ("__weakref__",)` with module-private `WeakKeyDictionary` backing; immune to `copy`/`deepcopy`/`pickle`/`__init__` re-entry and `object.__setattr__`.
4. **Scale-Invariant Smooth Normalization & IEEE-754 `float64` Dual-Backend Semantics**: Exact `math.frexp`/`math.ldexp` power-of-two pre-scaling + continuous smooth variance damping (`eps = 1e-6`, zero hard-threshold cliffs); both `numpy_vec` and `pure_python` backends uniformly use 64-bit IEEE-754 `float64` precision for document/query vector storage, dot products, postings, centroids, and scoring (eliminating `float32` vs `float64` storage truncation), enforce strictly deterministic `(-score, +tid)` / `(-score, +idx)` tie-breaking on exact score ties across Top-48 coarse cascade (`coarse_top_k`), 2-hop semantic seed truncation, and final Top-K selection, and remain bit-for-bit deterministic within each backend across repeated runs, cached snapshots, and fresh rebuilds. On identical feature matrices, `FastVectorizedGBDT` vs `PureJsonGBDT` tree scoring maintains `< 1e-12` parity (measured `1.33e-15`). Across backends in end-to-end vector inner products and reductions on any finite `float64` vectors (including general vectors, all-positive unit vectors, and cancelling vectors), `numpy_vec` (batched BLAS/SIMD parallel reduction) and `pure_python` (`math.fsum()` high-precision compensated summation) follow standard IEEE-754 `float64` semantics and can differ by standard ULP-level rounding-order differences (including adjacent `float64` results across identical rows in batched BLAS kernels); when candidates are tied or near-tied, such ULP-level differences can break near-ties differently and amplify through rank features, coarse-cascade cutoffs, and discrete GBDT splits into noticeable final score or Top-K / Top-1 differences between backends.
5. **Defensive Input Boundaries & Immutability**: Full-chain strict `turns` validation (exact `list`/`tuple` container of `Mapping` records) and uniform rejection of missing, malformed, or duplicate `turn_id`s (missing `id`, `None`, non-ASCII integer strings, `bool`, negative integers, floats, >18-digit integers) and invalid `now_str` (including non-ASCII/fullwidth digits and `None`) across all public entrypoints — including `filter_eligible_indices`, `MultiPathRecallIndex.__init__`, `from_visible_subset`, `retrieve`, `get_visible_idfs`, `get_visible_tok_cache`, `get_visible_tok_cache_with_status`, and `ReMeTwinWakeV12Adapter` / `native_rrf_fallback` — before any empty-candidate `[]` or `max_pool <= 0` early return; strict rejection of `dtype=object` and non-real NumPy arrays, `None`/`NaN`/`Inf`/`10**400`/`bool` dense vector elements, subclassed containers, and shape mismatches; `max_pool <= 0` uniform safe empty return (`[]`, `pool_size=0`) across core retrieval, Adapter ON/OFF, default native RRF fallback, and custom `fallback_fn` (never invoking `fallback_fn` when `max_pool <= 0`); read-only `visible_idfs` & frozen `MultiPathResult`; bounded LRU snapshot cache (`max_snapshots=8`).

---

## 5. One-Line `ReMe` Integration, Exception Contract & Instant Rollback Toggle

The drop-in adapter (`src/reme_adapter.py`) defaults to **conservative OFF** (`REME_TWINWAKE_V12_RETRIEVAL=0`), routing to deterministic native `RRF@12`.

- **Enable V12 Retrieval**: set `REME_TWINWAKE_V12_RETRIEVAL=1`
- **Instant Rollback**: unset or set `REME_TWINWAKE_V12_RETRIEVAL=0`
- **Strict Input Contract vs Model/Runtime Fail-Safe Fallback**:
  - **Input Contract Violations (Always Raised, Never Swallowed)**: Invalid `turns` container/record types (must be an exact `list` or `tuple` of `Mapping` records; **prebuilt `mp_index` reuse exception**: when a valid `mp_index: MultiPathRecallIndex` is passed to `ReMeTwinWakeV12Adapter.retrieve()`, `turns=None` and/or `turn_vecs=None` are permitted to reuse `mp_index`'s backing data — `mp_index`'s live backing records/vectors are still strictly validated on every call, and any non-`None` caller `turns`/`turn_vecs` are also strictly validated), missing/invalid/duplicate `turn_id` (missing `id`, `None`, non-ASCII integer strings, `bool`, negative integers, floats, >18-digit integers, or duplicates — in caller `turns` or prebuilt `mp_index` backing records), malformed document or query vectors (`dtype=object` or non-real NumPy arrays, `None`/`bool`/`np.bool_`/`NaN`/`Inf`/`10**400`/2D query matrices/subclassed containers/shape mismatch — including when `q_vec=None`, `elig_indices=[]`, or prebuilt `mp_index` is passed), invalid `now_str` / `now_ns`, or invalid `top_k` types (including constructor `top_k` non-int or `<= 0`) **always raise `ValueError` or `TypeError` directly** across all core public entrypoints (`filter_eligible_indices`, `MultiPathRecallIndex.__init__`, `from_visible_subset`, `retrieve`, `get_visible_idfs`, `get_visible_tok_cache`, `get_visible_tok_cache_with_status`) and `ReMeTwinWakeV12Adapter` / `native_rrf_fallback` regardless of toggle state, prebuilt `mp_index`, empty candidate pool `[]`, `max_pool <= 0`, or weight availability. Whole `turn_vecs=None` is valid lexical-only mode (with `q_vec` still strictly validated as a finite 1D vector if provided), distinct from `None` elements inside vectors (always rejected). When `max_pool <= 0` with valid inputs, core retrieval, Adapter ON/OFF, default native RRF fallback, and custom `fallback_fn` all uniformly return an empty result (`top_k_tids=[]`, `pool_size=0`, without calling `fallback_fn`).
  - **Model Loading & Schema Corruption Faults (Zero-Crash Fallback via `ModelWeightError` + Transient Self-Healing)**: Missing or corrupt weights (`FileNotFoundError`, `OSError`, `json.JSONDecodeError`, or `ModelWeightError` on missing/empty `trees`, missing or mismatched required `num_trees` / `metadata.config.n_estimators` — which must strictly equal `len(trees)` and the frozen 50-tree count — or mismatched optional `metadata.num_trees` / `metadata.n_trees` when present, invalid 46-feature schema, non-finite/non-numeric leaves or thresholds, out-of-bounds child indices, cyclic trees, shared-child DAGs, or unreachable/disconnected nodes) and non-contract runtime errors (`RuntimeError`, etc.) are isolated with zero crash and seamlessly fall back to deterministic native `RRF@12`, recording a structured `fallback_reason` (e.g., `disabled_by_env`, `model_load_error:...`, `runtime_error:...`) and `order_changed: bool` in `runtime_trace`. `_get_engine()` does not permanently latch failed weight loads, allowing long-lived processes to self-heal automatically on subsequent calls once weights recover (`reset_engine()` is also provided to force a fresh reload).

```python
from src.reme_adapter import ReMeTwinWakeV12Adapter

adapter = ReMeTwinWakeV12Adapter()
result = adapter.retrieve(
    turns=turns,
    turn_vecs=turn_vecs,
    query=query,
    q_vec=q_vec,
    now_str=now_iso_utc,
    elig_indices=elig_indices,
    top_k=12,
)
top_12_turn_ids = result["top_k_tids"]
trace = result["runtime_trace"]
# trace keys: v12_enabled, v12_fallback, fallback_reason, order_changed, pool_size, latency_ms, backend, model_version
```

---

## 6. Read-Only Verification Commands

Run inside `nextgen_v12_retrieval_release/`:

```bash
# 1. Zero-disk-write self-test suite (strict sys.addaudithook write-ban; works on bare Python & NumPy)
python -B -X utf8 -m unittest discover -s tests -v

# 2. Recursive SHA-256 & byte-size integrity verification (outputs ALL_FILES_VERIFIED)
python -B -X utf8 verify_manifest.py
```
