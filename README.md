> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# auto_oe_rewriter — 汽配 OE 码同义改写与车型词典灰度发布服务

面向汽修厂非标配件检索词与车型 OE 别名词典的后端检索改写与词典灰度治理服务。输入非标汽配查询（中英混排、全角字符、连字符变体、年款与底盘代码）与车型词典版本，输出规范化 OE 料号改写树、适配裁决结果以及冲突车型词典的灰度生效与对账回执。

## 运行环境与约束

- 语言与运行时：Python 3.11 纯标准库（零第三方依赖，无需 `pip`/`uv` 联网装包）
- 持久化存储：SQLite WAL 模式（词典灰度生效窗、状态切换流水、改写版本台账）
- 交付形态：CLI (`auto_oe_rewriter.cli`) + `ThreadingHTTPServer` JSON API (`auto_oe_rewriter.api`)
- 容器端口映射：容器监听 `8000`，Compose 默认映射宿主端口 `18201`

## 目录结构

```text
.
├── configs/oe_rewrite_policy.json       # 分词词表、校准温度、束搜索与编译器参数
├── docs/
│   ├── DEPTH.md                         # 7 模块清单与 8 项边界陷阱登记
│   └── SPEC.md                          # 数据契约、跨模块状态传播与接口规范
├── sample_data/                         # 正常查询、退化脏查询、基线/灰度/冲突词典样例
├── src/auto_oe_rewriter/
│   ├── core/oe_ledger_db.py             # SQLite WAL 事务账本与原子 JSON 落盘
│   ├── vin_query_lexer/                 # M1: 字符偏移对齐分词与规范化
│   ├── oe_alias_graph/                  # M2: OE 同义等价类归并与代表元选择
│   ├── dict_epoch_gate/                 # M3: 车型词典灰度生效窗、配对共存拦截与单调放量
│   ├── fitment_qualifier/               # M4: 适配规则优先级裁决与 OOD 置信拒识
│   ├── part_beam_planner/               # M5: 长度归一化与重复阻断束搜索改写规划
│   ├── recall_query_compiler/           # M6: 指纹缓存失效与空命中安全改写树编译
│   ├── store_rollout_router/            # M8: 门店级确定性哈希分流与单版本裁决
│   ├── rewrite_version_journal/         # M7: 改写台账落盘、灰度对账（覆盖缺口显式标注）与审计回放
│   ├── cli.py                           # CLI 命令行入口与全链路运行编排
│   └── api.py                           # HTTP JSON 服务与可测 dispatch 路由
└── tests/                               # 8 套模块独立单测 + 1 套端到端集成测试
```

## 分流与对账裁定（门店灰度）

- **分流依据（在线服务单元 = 门店）**：分流键只取 `(brand_scope, channel, canary_epoch_id, store_id)` 的加盐 SHA-256，映射到 `[0,100)` 桶，桶号 `< rollout_percent` 落新版（CANARY），否则落基线（BASELINE）。查询文本不参与分桶，因此同门店的连续查询与并发查询永远解析到同一个版本，一次查询只构建所选版本的别名关系，绝不双跑。
- **放量单调性**：`rollout_percent` 只允许持平或上调；已在新版桶内的门店在上调后仍是新版（桶集合只扩不缩）。下调比例被 `RolloutMonotonicityError` 拒绝，退回基线只能走显式 `rollback`。
- **受控共存窗口**：灰度包通过 `paired_epoch_id` 显式声明配对的 ACTIVE 基线才允许窗口重叠；任何未配对的重叠仍是 `409 EPOCH_WINDOW_OVERLAP`，同一 scope/channel 同时只允许一个存活 CANARY。
- **对账范围（对账单元 = 规范化查询）**：仅对两版都实际跑过的 `normalized_query` 做 OE 变更与召回差对照；只在单侧出现的查询进入 `coverage.uncovered_queries` 缺口清单，不计入零差异。报告给出 `dual_coverage_rate` 与 `coverage_sufficient`（默认阈值 0.8），覆盖不足时明确告警，不能当成没有差异。
- **版本回执**：每次改写都把 `store_id / route_bucket / route_decision / rollout_percent_at_route` 与所选 `epoch_id/epoch_fingerprint` 一并冻结到 `rewrite_journal`，可逐条审计回放。

## 快速验证

### 1. 运行全套单元测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

### 2. 运行 CLI 演示与退化故障演练

```bash
# 基线词典发布 -> 紧邻灰度发布 -> 重叠冲突拦截 -> 缓存失效 -> 灰度对账
PYTHONPATH=src python3 -m auto_oe_rewriter.cli demo

# 全角/表情偏移校验 + OOD 未知车型拒识 + 空命中指标兜底 + 极端分值钳位
PYTHONPATH=src python3 -m auto_oe_rewriter.cli degraded

# 门店级确定性分流 + 30%->60% 单调放量 + 并发单版本 + 覆盖缺口对账
PYTHONPATH=src python3 -m auto_oe_rewriter.cli rollout-demo
```

### 3. CLI 单步发布、改写与台账审计

```bash
PYTHONPATH=src python3 -m auto_oe_rewriter.cli --db ./data/oe.sqlite3 publish --file sample_data/oe_lexicon_v1_baseline.json
PYTHONPATH=src python3 -m auto_oe_rewriter.cli --db ./data/oe.sqlite3 rewrite --query "大众 帕萨特 2019款 EA888 06H-115-561B 机油滤芯" --as-of 2026-04-15T00:00:00Z
PYTHONPATH=src python3 -m auto_oe_rewriter.cli --db ./data/oe.sqlite3 inspect --export-json ./data/audit_export.json
```

### 4. 启动 HTTP 服务或 Docker Compose

```bash
PYTHONPATH=src python3 -m auto_oe_rewriter.api
# 或通过容器一键启动（默认映射 18201 -> 8000）
docker compose up --build
```

主要接口：

- `GET /healthz`：健康检查与 SQLite WAL 状态
- `GET /routes`：列出全部 HTTP 路由
- `GET /api/epochs`：查询词典版本与状态流转记录
- `POST /api/epochs/publish`：发布并校验词典生效窗（重叠返回 `409 Conflict`；配对共存需带 `paired_epoch_id`）
- `POST /api/epochs/promote`：灰度放量（仅允许持平/上调，下调返回 `400` 并提示走回滚）
- `POST /api/epochs/rollback`：回滚灰度版本并清理过期改写缓存
- `POST /api/rollout/preview`：预览一批门店的确定性版本归属（不执行改写）
- `POST /api/rewrite`：执行全链路查询改写并写入带路由证据的改写台账（门店灰度期必须带 `store_id`）
- `GET /api/journal`：回放改写台账与健康度统计
- `POST /api/journal/reconcile`：两版对账，仅双跑查询进差异，单侧查询进覆盖缺口（支持 `min_dual_coverage_rate`）
