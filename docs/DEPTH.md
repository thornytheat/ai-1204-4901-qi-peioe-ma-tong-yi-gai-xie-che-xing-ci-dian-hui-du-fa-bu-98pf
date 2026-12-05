# 工程深度与模块登记（DEPTH）

- 领域：AI/ML - 搜索与推荐
- 规模：精简
- 形态：纯后端（CLI + ThreadingHTTPServer HTTP API + SQLite WAL，纯 Python 3.11 标准库）

## 功能模块

| 编号 | 模块名 | 职责边界 | 核心源码 | 独立单元测试 |
| --- | --- | --- | --- | --- |
| M1 | `vin_query_lexer` | 中英混排/全角/连字符/表情/年款字符级偏移对齐分词与规范化 | `src/auto_oe_rewriter/vin_query_lexer/contracts.py` `src/auto_oe_rewriter/vin_query_lexer/lexer_engine.py` `src/auto_oe_rewriter/vin_query_lexer/service.py` | `tests/test_vin_query_lexer.py` |
| M2 | `oe_alias_graph` | OE 料号多跳同义等价类归并、环路检测、代表元确定性选择与指纹校验 | `src/auto_oe_rewriter/oe_alias_graph/contracts.py` `src/auto_oe_rewriter/oe_alias_graph/equivalence_engine.py` `src/auto_oe_rewriter/oe_alias_graph/service.py` | `tests/test_oe_alias_graph.py` |
| M3 | `dict_epoch_gate` | 车型词典灰度版本半开生效窗校验、重叠冲突拦截、激活回滚与 SQLite WAL 持久化 | `src/auto_oe_rewriter/dict_epoch_gate/contracts.py` `src/auto_oe_rewriter/dict_epoch_gate/epoch_gate_engine.py` `src/auto_oe_rewriter/dict_epoch_gate/service.py` | `tests/test_dict_epoch_gate.py` |
| M4 | `fitment_qualifier` | 车型适配规则特异性优先级裁决、安全优先冲突消解与 OOD 温度校准拒识 | `src/auto_oe_rewriter/fitment_qualifier/contracts.py` `src/auto_oe_rewriter/fitment_qualifier/qualifier_engine.py` `src/auto_oe_rewriter/fitment_qualifier/service.py` | `tests/test_fitment_qualifier.py` |
| M5 | `part_beam_planner` | 带 Wu 长度归一化与 n-gram/等价类重复阻断的确定性束搜索改写规划器 | `src/auto_oe_rewriter/part_beam_planner/contracts.py` `src/auto_oe_rewriter/part_beam_planner/beam_engine.py` `src/auto_oe_rewriter/part_beam_planner/service.py` | `tests/test_part_beam_planner.py` |
| M6 | `recall_query_compiler` | 结合上游词典指纹的改写树编译、空命中安全度量、极端分值钳位与缓存失效 | `src/auto_oe_rewriter/recall_query_compiler/contracts.py` `src/auto_oe_rewriter/recall_query_compiler/compiler_engine.py` `src/auto_oe_rewriter/recall_query_compiler/service.py` | `tests/test_recall_query_compiler.py` |
| M7 | `rewrite_version_journal` | 跨模块改写回执 SQLite WAL 落盘、基线/灰度对账、审计回放与原子 JSON 导出 | `src/auto_oe_rewriter/rewrite_version_journal/contracts.py` `src/auto_oe_rewriter/rewrite_version_journal/journal_engine.py` `src/auto_oe_rewriter/rewrite_version_journal/service.py` | `tests/test_rewrite_version_journal.py` |

## 陷阱登记

| 编号 | 领域问题与失效模式 | 工程处理机制 | 处理位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| TRAP-19 | 宽泛品牌规则覆盖精确车系/发动机/年款排除规则，或同优先级 ALLOW/DENY 冲突无确定性裁决 | 按 `(-specificity, -priority, deny_rank, rule_id)` 排序，高特异性优先，同级安全优先 DENY 并记录 `FitmentConflictRecord` | `src/auto_oe_rewriter/fitment_qualifier/qualifier_engine.py:95` | `tests/test_fitment_qualifier.py::TestFitmentQualifier::test_trap19_narrow_deny_overrides_broad_allow_and_logs_conflict` `tests/test_fitment_qualifier.py::TestFitmentQualifier::test_trap19_equal_specificity_and_priority_tie_prefers_deny` |
| TRAP-22 | 多跳 OE 替换链未求传递闭包，或代表元受边/节点输入顺序与替换环路影响而漂移 | 使用路径压缩并查集归并多跳等价类，输入边排序归一化，以 `(tier_rank, -revision_date, len, code)` 确定性选代表元并防环遍历 | `src/auto_oe_rewriter/oe_alias_graph/equivalence_engine.py:26` | `tests/test_oe_alias_graph.py::TestOeAliasGraph::test_trap22_multihop_transitive_closure_and_order_invariance` |
| TRAP-25 | 词典灰度生效窗误用闭区间判重导致紧邻版本被误拦，或并发重叠版本同时生效导致改写漂移 | 在 SQLite `BEGIN IMMEDIATE` 事务中按半开区间 `[effective_from, effective_to)` 校验重叠，允许 `end_a == start_b` 紧邻衔接并拦截真重叠 | `src/auto_oe_rewriter/dict_epoch_gate/epoch_gate_engine.py:59` | `tests/test_dict_epoch_gate.py::TestDictEpochGate::test_trap25_adjacent_half_open_windows_allowed_and_overlap_rejected` |
| TRAP-43 | 冷门/空命中查询触发 Recall/NDCG 除零或 NaN，或极端原始分值导致 softmax 指数溢出 | 空命中显式降级返回有限 `0.0` 指标与 `empty_hit_degraded=True`，softmax 先过滤非有限值并钳位再做 max-shift 稳定归一化 | `src/auto_oe_rewriter/recall_query_compiler/compiler_engine.py:26` | `tests/test_recall_query_compiler.py::TestRecallQueryCompiler::test_trap43_empty_hit_metrics_never_divide_by_zero_or_emit_nan` `tests/test_recall_query_compiler.py::TestRecallQueryCompiler::test_trap43_extreme_and_nonfinite_logits_normalize_safely` |
| TRAP-44 | 未知车型或非汽配 OOD 查询经未校准启发式打分后高置信误匹配 OE 料号 | 计算未知词比例与车型/品类锚点缺失的 OOD 风险分，结合温度缩放与先验收缩校准概率，超阈值时输出 `ABSTAIN_OOD` 拒识 | `src/auto_oe_rewriter/fitment_qualifier/qualifier_engine.py:39` | `tests/test_fitment_qualifier.py::TestFitmentQualifier::test_trap44_ood_non_automotive_query_abstains` `tests/test_fitment_qualifier.py::TestFitmentQualifier::test_trap44_temperature_scaling_calibrates_overconfident_logit` |
| TRAP-45 | 中英混排、全角数字字母、表情符号与零宽字符先清洗后切分导致原始字符偏移 `[start, end)` 错位 | 构造逐字符 `norm_chars` 与 `orig_indices` 映射表，所有 token 区间回投原始字符串并逐条校验 `raw_query[raw_start:raw_end] == raw_surface` | `src/auto_oe_rewriter/vin_query_lexer/lexer_engine.py:40` | `tests/test_vin_query_lexer.py::TestVinQueryLexer::test_trap45_fullwidth_emoji_zwsp_exact_offsets` |
| TRAP-49 | 束搜索未做长度归一化导致偏向截断短改写，且扩展步重复输出相同词元或同组 OE 码 | 引入 Wu 长度惩罚 `((5 + L) / 6) ** alpha` 归一化分值，并基于已用词元、n-gram 与 `group_key` 严格阻断重复扩展 | `src/auto_oe_rewriter/part_beam_planner/beam_engine.py:20` | `tests/test_part_beam_planner.py::TestPartBeamPlanner::test_trap49_length_normalization_reduces_short_beam_bias` `tests/test_part_beam_planner.py::TestPartBeamPlanner::test_trap49_repetition_blocking_prevents_duplicate_tokens_and_groups` |
| TRAP-54 | 改写树缓存仅按查询词做键，上游词典灰度切换或回滚后持续命中过期 OE 映射 | 以 `(normalized_query, brand_scope, channel, epoch_fingerprint, policy_digest)` 为复合键，域指纹切换或回滚时自动清扫旧缓存并记录 `stale_evictions` | `src/auto_oe_rewriter/recall_query_compiler/compiler_engine.py:124` | `tests/test_recall_query_compiler.py::TestRecallQueryCompiler::test_trap54_epoch_fingerprint_change_evicts_stale_cache_entries` |
