# Steno

## 3.3.0 · 2026-12-27

### 中文

- **均衡回填**（默认 `STENO_BALANCED_REFILL=1`）：以原包已交付证据 `BaseDelivered` 为底线，复用预算余量和助手标题中重复时间占用的空间。补句与新增证据共用一份账本，逐步核验可逆性，不以新换旧。撤权优先。读取进程改为 `0`，下一读即走原路径。
- **L3 接口**：`arbitrate_and_pack` 可显式接收 `pruner` 和 `observer`，将句子打分与最终采纳的可逆折叠记录分开。
- **保留 3.2.1 五项修复**：同行不同片段保留、跨时区更正排序、取消事项过滤、Codex 画像「避免：」标注、DSH 异常队列批次隔离。

### English

- **Balanced refill** (`STENO_BALANCED_REFILL=1` by default) preserves `BaseDelivered`. Restored sentences and new evidence share one budget, using spare room and savings from duplicate assistant timestamps. Each edit must be reversible; revocation takes precedence. Set the flag to `0` in the reader process for the original path on the next read.
- **L3 API**: `arbitrate_and_pack` takes explicit `pruner` and `observer` callbacks, separating sentence scoring from observation of accepted, reversible folds.
- **All five 3.2.1 fixes retained**: distinct same-line fragments, cross-time-zone correction order, cancelled reminder filtering, Codex persona constraint labels and isolation of invalid DSH queue batches.
