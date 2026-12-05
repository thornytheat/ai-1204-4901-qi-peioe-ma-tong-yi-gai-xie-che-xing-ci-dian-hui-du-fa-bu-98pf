# 架构契约与数据规范（SPEC）

## 1. 核心业务流与跨模块版本传播

本系统围绕“汽修厂非标配件检索词 + 车型 OE 别名词典 → 规范化 OE 料号改写树 + 灰度生效回执”构建严格无环（DAG）的 7 模块架构，跨模块只经公开门面（`__init__.py`、`contracts.py`、`service.py`）通信：

```text
[M1 vin_query_lexer] ──────────────────────────┐
                                               ▼
[M3 dict_epoch_gate] ─(epoch_fingerprint)─▶ [M2 oe_alias_graph] ─▶ [M4 fitment_qualifier]
        │                                                                   │
        │ (SQLite WAL 生效/回滚)                                            ▼
        ├──────────────▶ [M8 store_rollout_router] ─(StoreRoute)────────▶ [M5 part_beam_planner]
        │                          │                                        │
        │                          ▼                                        ▼
        │                   单版本快照抉择                           [M6 recall_query_compiler]
        ▼                                                                   │
[M7 rewrite_version_journal] ◀───(CompiledRewriteTree + StoreRoute)────────┘
```

关键跨模块状态传播链路（跨越 M3/M8 → M2 → M4 → M6 → M7）：

1. `dict_epoch_gate`（M3）在 SQLite WAL 事务中发布、激活或回滚车型词典版本，生成绑定内容、生效窗与配对关系的 `epoch_fingerprint` 与 `ActiveLexiconSnapshot`。
2. `store_rollout_router`（M8）在配对共存的基线/灰度快照之间，按 `(scope, channel, canary_epoch_id, store_id)` 加盐哈希确定性地裁决唯一 `StoreRoute`；无 `store_id` 时走旧的单快照时间窗路径。
3. `oe_alias_graph`（M2）仅基于被选中的那一个 `ActiveLexiconSnapshot` 构建 OE 同义等价类，并在每次解析时校验 `expected_epoch_fingerprint`，拒绝过期图谱查询。一次查询只构建所选版本的别名关系。
4. `fitment_qualifier`（M4）仅加载与当前快照绑定的适配规则集，输出携带 `epoch_fingerprint` 的 `FitmentDecision`。
5. `recall_query_compiler`（M6）以 `(normalized_query, brand_scope, channel, epoch_fingerprint, policy_digest)` 作为复合缓存键，并在同域指纹变更或回滚时自动驱逐旧版本缓存条目。
6. `rewrite_version_journal`（M7）将 `CompiledRewriteTree` 连同 `epoch_id`、`epoch_fingerprint`、`policy_digest` 与 `StoreRoute` 证据（门店、桶、裁决、裁决时放量比例）持久化到 `rewrite_journal`，对账只对两版都实际跑过的规范化查询生效。

## 2. SQLite WAL 表结构

| 表名 | 用途 | 关键字段 |
| --- | --- | --- |
| `lexicon_epochs` | 词典版本主表 | `epoch_id` (PK), `brand_scope`, `channel`, `effective_from`, `effective_to`, `rollout_percent`, `status`, `epoch_fingerprint`, `paired_epoch_id`, `payload_json` |
| `epoch_transitions` | 版本生命周期审计流水 | `transition_id` (PK), `epoch_id`, `action` (`PUBLISH`/`PROMOTE`/`ROLLBACK`/`RESTORE`), `from_status`, `to_status`, `previous_fingerprint`, `new_fingerprint` |
| `rewrite_journal` | 改写回执与召回指标台账 | `receipt_id` (PK), `query_id`, `normalized_query`, `epoch_id`, `epoch_fingerprint`, `policy_digest`, `decision_status`, `canonical_oe_list_json`, `store_id`, `route_bucket`, `route_decision`, `rollout_percent_at_route`, `cache_hit`, `degraded_empty_hit`, `metrics_json` |

> 旧版账本通过 `OeLedgerDB.initialize()` 的幂等 `ALTER TABLE ADD COLUMN` 迁移补齐 `paired_epoch_id`、`store_id`、`route_bucket`、`route_decision`、`rollout_percent_at_route`，迁移后再建依赖新列的索引；重复初始化无副作用。

## 3. 核心契约对象

- `ParsedVehicleQuery`（M1）：保留 `raw_query`、`normalized_query`、每条 `LexToken(kind, normalized, raw_surface, raw_start, raw_end)` 及 `offsets_verified` 审计标志。
- `ActiveLexiconSnapshot`（M3）：包含 `epoch_id`、`epoch_fingerprint`、半开生效窗 `[effective_from, effective_to)`、`rollout_percent`、`paired_epoch_id` 及规范化节点/边/规则元组。
- `StoreRoute`（M8）：门店分流裁决，包含 `store_id`、`bucket ∈ [0,100)`、`decision`（`BASELINE`/`CANARY`）、`baseline_epoch_id`、`canary_epoch_id`、`selected_epoch_id`、`canary_rollout_percent` 与 `routing_salt`；为纯函数结果，无随机、无查询文本参与。
- `AliasResolutionResult`（M2）：包含 `queried_oe`、`canonical_oe`、`cluster_id`、`synonyms`、`hop_distance` 与绑定的 `epoch_fingerprint`。
- `FitmentDecision`（M4）：包含 `status`（`QUALIFIED` / `ABSTAIN_OOD` / `ABSTAIN_EMPTY` / `DENIED_BY_RULE`）、`allowed_candidates`、`denied_oe_codes`、`conflicts`、`raw_confidence`、`calibrated_confidence`、`ood_score`。
- `BeamPlanResult`（M5）：包含按长度归一化分值排序的 `BeamCandidate` 列表、`blocked_repetitions`、`pruned_hypotheses`。
- `CompiledRewriteTree`（M6）：包含 `should_clauses`、`must_not_clauses`、`filter_tags`、`RecallMetricSnapshot`、`CacheTelemetry` 与 `extreme_logits_clamped`。
- `EpochReconciliationReport`（M7）：以 `normalized_query` 为对账单元，汇总两版都实际跑过查询的 OE 变更数、平均召回差值及逐条差异清单；`ReconciliationCoverage` 显式给出 `dual_coverage_rate`、`coverage_sufficient`（默认阈值 0.8）与单侧 `CoverageGap` 清单，单侧查询绝不计为零差异。

## 4. 策略配置（`configs/oe_rewrite_policy.json`）

- `lexer`：已知品牌、车系、发动机型号、安装方位与配件品类映射表。
- `qualifier`：`calibration_temperature`（默认 `1.65`）、`abstain_confidence_threshold`（`0.42`）、`ood_score_threshold`（`0.62`）、`prior_shrinkage`（`0.15`）、`conflict_deny_wins`（`true`）。
- `beam_planner`：`beam_width`（`4`）、`max_steps`（`4`）、`length_penalty_alpha`（`0.72`）、`no_repeat_ngram_size`（`2`）、`max_candidates`（`6`）。
- `compiler`：`cache_max_entries`（`256`）、`max_clause_terms`（`12`）、`min_score_clamp`（`-50.0`）、`max_score_clamp`（`50.0`）、`default_top_k`（`5`）。

## 5. HTTP API 契约

- `GET /healthz` → `200 OK`：返回服务状态、策略摘要、SQLite `journal_mode` 与各表行数。
- `GET /routes` → `200 OK`：返回全部已注册路由说明。
- `GET /api/epochs?brand_scope=&channel=` → `200 OK`：列出版本、流转流水与缓存统计。
- `POST /api/epochs/publish` → `201 Created`（窗口重叠返回 `409 Conflict` 并附冲突区间明细；字段非法返回 `400 Bad Request`；灰度包可带 `paired_epoch_id` 申请与指定基线的受控共存窗口，配对非法返回 `400`）。
- `POST /api/epochs/promote` → `200 OK`：灰度放量仅允许持平或上调；下调返回 `400 Bad Request`（`RolloutMonotonicityError`），退回基线须走回滚。
- `POST /api/epochs/rollback` → `200 OK`：回滚指定版本并驱逐对应指纹的编译缓存。
- `POST /api/rollout/preview` → `200 OK`：对一批 `store_ids` 预览确定性版本归属；无存活配对灰度时返回 `409 Conflict`。
- `POST /api/rewrite` → `200 OK`：执行 M1..M8..M7 全链路改写并落盘带路由证据的回执；配对灰度存活期缺 `store_id` 返回 `409 Conflict`。
- `GET /api/journal?epoch_id=&query_id=&limit=` → `200 OK`：回放台账与健康度统计。
- `POST /api/journal/reconcile` → `200 OK`：返回两版逐条对账报告与覆盖缺口清单，支持 `min_dual_coverage_rate` 阈值。
