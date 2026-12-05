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
│   ├── dict_epoch_gate/                 # M3: 车型词典灰度生效窗与重叠冲突拦截
│   ├── fitment_qualifier/               # M4: 适配规则优先级裁决与 OOD 置信拒识
│   ├── part_beam_planner/               # M5: 长度归一化与重复阻断束搜索改写规划
│   ├── recall_query_compiler/           # M6: 指纹缓存失效与空命中安全改写树编译
│   ├── rewrite_version_journal/         # M7: 改写台账落盘、灰度对账与审计回放
│   ├── cli.py                           # CLI 命令行入口与全链路运行编排
│   └── api.py                           # HTTP JSON 服务与可测 dispatch 路由
└── tests/                               # 7 套模块独立单测 + 1 套端到端集成测试
```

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
- `POST /api/epochs/publish`：发布并校验词典生效窗（重叠返回 `409 Conflict`）
- `POST /api/epochs/rollback`：回滚灰度版本并清理过期改写缓存
- `POST /api/rewrite`：执行全链路查询改写并写入改写台账
- `GET /api/journal`：回放改写台账与健康度统计
- `POST /api/journal/reconcile`：对比基线与灰度版本的改写差异与召回变化
