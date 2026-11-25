# AgentLab 分步实现方案

> 本文档将《AgentLab 项目定位与构建方案》中的 Phase 0–3 路线，细化为**可执行的任务清单**，每一条都对应到已建好的代码骨架上。
>
> 技术栈：LangGraph · FastAPI · SQLAlchemy 2 + asyncpg · Alembic · Celery + Redis · PostgreSQL · Next.js · Docker Compose · GitHub Actions

---

## 当前骨架总览

```
AgentLab/
├── pyproject.toml              # Poetry workspace 根
├── docker/docker-compose.yml   # 一键启动 postgres/redis/api/worker/web
├── docker/Dockerfile.*         # 三个服务的镜像
├── alembic.ini + alembic/      # 数据库迁移
├── .github/workflows/ci.yml    # CI 骨架
│
├── packages/
│   ├── core/                   # agentlab 核心库（纯 Python，无外部 web 依赖）
│   │   └── agentlab/
│   │       ├── config.py       # Settings + get_settings()
│   │       ├── enums.py        # 全部枚举：ExperimentStatus / FaultLayer / ...
│   │       ├── models/domain.py  # Pydantic 领域模型（Agent / TestCase / Run / ...）
│   │       ├── engine/
│   │       │   ├── fault_injection.py  # FaultInjectionEngine + FaultRunState
│   │       │   └── orchestrator.py     # ExperimentOrchestrator.expand()
│   │       ├── recording/response_store.py  # 录制/重放缓存
│   │       ├── scoring/deterministic.py     # 确定性评分器
│   │       ├── adapters/base.py            # AgentAdapter 抽象接口
│   │       └── utils/
│   │
│   ├── adapters/               # LangGraphAdapter（stub）
│   │   └── agentlab_adapters/langgraph/__init__.py
│   │
│   └── cli/                    # Typer CLI（stub）
│       └── agentlab_cli/main.py
│
└── apps/
    ├── api/                    # FastAPI
    │   └── app/
    │       ├── main.py                 # FastAPI app + lifespan
    │       ├── db/
    │       │   ├── session.py          # async engine / session factory
    │       │   └── models.py           # 全部 SQLAlchemy ORM 模型
    │       └── api/v1/{agents,suites,experiments,reports}.py  # 路由骨架
    │
    ├── worker/                  # Celery
    │   └── agentlab_worker/
    │       ├── celery_app.py            # Celery app 定义
    │       └── tasks/experiment.py      # run_experiment / run_run / score_run / finalize_experiment
    │
    └── web/                     # Next.js 14 (App Router)
        ├── package.json / tsconfig / tailwind
        ├── app/{page,experiments,suites,agents,runs,reports}/page.tsx
        └── lib/api.ts                   # agentlabFetch() 客户端
```

---

## 阶段 0 · 技术验证（≈ 1–2 周）

> 目标：跑通四个关键验证，为 MVP 闭环扫清技术障碍。
> 所有验证用**直接写 Python 脚本**或**单元测试**完成，不依赖完整 API/Worker。

### 0.0 环境初始化

1. **安装 Poetry & 依赖**
   ```bash
   poetry install
   ```
   预期：`packages/core` / `packages/adapters` / `apps/api` / `apps/worker` 均可导入。

2. **Docker 起 Postgres + Redis**
   ```bash
   docker compose up -d postgres redis
   ```

3. **生成初始 Alembic 迁移并执行**
   ```bash
   poetry run alembic revision --autogenerate -m "initial_schema"
   poetry run alembic upgrade head
   ```
   预期：`agents`、`experiments`、`runs` 等全部表创建成功。

### 0.1 验证 LangGraph Adapter 能执行并获取历史

**改动文件：** `packages/adapters/agentlab_adapters/langgraph/__init__.py`

任务清单：
- [ ] 写一个最小 LangGraph `StateGraph`（2–3 个节点，一个工具调用）。
- [ ] 在 `LangGraphAdapter.run()` 里真正 `await self._graph.ainvoke(...)`，采集节点事件。
- [ ] 接 `MemorySaver`（或 PostgresSaver 雏形）为 checkpoint 存储。
- [ ] `get_trajectory(run_id)` 返回 `checkpointer.list(thread_id)` 的结果。
- [ ] **验收脚本：** 调用 adapter.run()，拿到 thread_id → 调用 get_trajectory() → 打印完整节点序列。

### 0.2 验证 Checkpoint Replay / Fork

**改动文件：** 同上

任务清单：
- [ ] `replay(checkpoint_id)`：先从 checkpointer 加载 checkpoint，再把它塞进 `graph.astream(config=config_with_checkpoint_id)`。
- [ ] `fork(checkpoint_id, state_patch)`：新建一个不同的 thread_id，加载原 checkpoint，应用 state_patch，然后继续执行。
- [ ] **验收脚本：** 先 run → 拿到 checkpoint_id → replay 应该从同一位置继续；fork 应该在新 thread 上继续，原会话不动。
- [ ] **关键断言：** fork 后的 thread_id ≠ 原 thread_id。

### 0.3 验证在指定工具的第 N 次调用注入一次超时

**改动文件：** `packages/core/agentlab/engine/fault_injection.py` （已有骨架）

任务清单：
- [ ] 写单元测试 `tests/test_fault_injection.py`，验证：
  - 空 plan → 永远返回 None。
  - 精确匹配 target（node + tool + call_index）。
  - `FaultRunState.times_injected` 正确递增，`times=1` 不会重复。
  - call_index 单调递减时不会重入。
- [ ] 写一个**真实集成验证**：在 LangGraph 图里包一层工具调用 hook → 注入 FaultInjectionEngine → 配置"第一次 search_pois 调用 8s 超时" → 观察工具确实 hang 住。
- [ ] **验收脚本：** 记录开始时间 → 运行 → 耗时应在 7.5–8.5s 之间；去掉故障配置后耗时应 < 0.5s。

### 0.4 验证录制并重放模型/工具响应

**改动文件：** `packages/core/agentlab/recording/response_store.py` （已有骨架）

任务清单：
- [ ] 写单元测试验证 `build_response_key()` 对相同语义 args 产生相同 hash。
- [ ] 写一个"录制 → 重放"集成脚本：
  - 先正常跑一个 CLEAN，把每次模型/工具调用结果存入 `RecordingStore`。
  - 再跑第二次 FAULTED，在 hook 里先查 store → 命中就返回录制值 → 没命中再调用真实 API。
  - **验收：** 第二次运行中**无真实网络调用**，且节点序列与第一次完全一致（直到故障点）。
- [ ] 把 `RecordingStore` 从 in-memory 换成 Redis 后端（用 `redis-py`），确保跨进程可用。

### 阶段 0 验收 checklist（全部打钩才算过）

- [ ] 同一 checkpoint_id 能稳定 replay。
- [ ] fork 后原会话的 checkpoint 历史不变。
- [ ] `times=1` 的故障确实只命中第一次调用。
- [ ] 故障点之前的轨迹 100% 一致（字节级 compare node 名称和工具调用 args）。

---

## 阶段 1 · MVP 闭环（≈ 2–3 周）

> 目标：用户能**从页面创建实验**，看到一次故障从注入到评分报告的完整过程。

### 1.1 完整化 FastAPI（把 stub 路由都接上）

**改动文件：** `apps/api/app/api/v1/*.py`

任务清单：
- [ ] 为 4 个资源各写 CRUD 路由：`agents` / `suites` / `cases` / `experiments`。
- [ ] 每个路由在 `apps/api/app/services/` 里写对应 service 层函数（隔离 ORM）。
- [ ] Agent + AgentVersion / TestSuite + TestCase / FaultPlan 的创建用 POST；list 用 GET 支持分页和标签过滤。
- [ ] POST `/experiments/{id}/submit`：改 status 为 QUEUED，同时创建 Run 记录（调用 `ExperimentOrchestrator.expand()`）。
- [ ] **验收：** 用 Swagger（`http://localhost:8000/docs`）走完创建 agent → 创建 suite + cases → 创建 experiment → submit 全流程。

### 1.2 Worker 跑通真实执行

**改动文件：**
- `apps/worker/agentlab_worker/tasks/experiment.py`
- `apps/worker/agentlab_worker/executor/__init__.py`（新建执行器核心）

任务清单：
- [ ] 实现 `run_experiment`：加载实验 → 调用 orchestrator 展开 → 持久化 Run → 为每个 Run 发 `run_run.delay(run_id)`。
- [ ] 实现 `run_run`：
  1. 加载 Run + TestCase + AgentVersion + FaultPlan（FaultPlan 仅在 FAULTED / MITIGATED 时用到）。
  2. 实例化 LangGraphAdapter（读 agent_version.graph_config 构建图）。
  3. 挂 FaultInjectionEngine 和 ResponseStore 到 LangGraph 的 hook 上。
  4. 区分 RunKind：
     - **CLEAN：** 正常 run + 录制所有响应。
     - **FAULTED：** 从 CLEAN 的录制缓存加载 → 遇到故障点就走 fault engine → 分叉后可以真实执行。
     - **MITIGATED：** 同 FAULTED，但启用 retry / fallback 策略。
  5. 结束后写 RunEvent、更新 Run 状态和 token 用量。
- [ ] 幂等：Run.dedup_key 唯一约束已在 ORM 里，worker 启动前先查 dedup_key 是否存在。
- [ ] **验收：** 跑一个有 1 个 case + 1 个 fault 的实验，Celery 日志里能看到 FAULT_INJECTED 事件，Run 状态最终是 COMPLETED。

### 1.3 确定性评分跑通

**改动文件：** `packages/core/agentlab/scoring/deterministic.py` （已有骨架）

任务清单：
- [ ] 在 Worker 里，Run 完成后调用 DeterministicScorer.score()。
- [ ] 把 Score 结果写入 `scores` 表。
- [ ] 汇总每个 case 的通过/失败计数 → 写入 Experiment.metadata.summary。
- [ ] 扩展 TestCaseExpected：支持 `expected_tools`（list）和 `expected_tool_order`（bool）的具体断言实现。
- [ ] **验收：** 实验跑完后 GET `/api/v1/experiments/{id}/report` 返回 scores 聚合。

### 1.4 Next.js 控制台可用

**改动文件：** `apps/web/app/**/page.tsx` （已有骨架页面）

任务清单：
- [ ] Experiments 列表 + 状态 badge（draft / queued / running / completed / failed）。
- [ ] 实验详情页：三个 RunKind 的卡片（Clean / Faulted / Mitigated），点击看 Run 轨迹。
- [ ] Run 详情：Timeline 组件（node_start → tool_call → tool_result → fault_injected → node_end）。
- [ ] 简单报告：通过率、故障恢复率、故障传播率数字卡片。
- [ ] **验收：** 手动在 Swagger 里创建一个实验 → 从 Web UI 能看到实验状态变化和最终报告。

### 阶段 1 验收 checklist

- [ ] 从头到尾走完 Web UI → API → Worker → DB → Web UI 的闭环。
- [ ] 三种 RunKind（Clean / Faulted / Mitigated）都能正确跑。
- [ ] 至少一个故障类型（TOOL_TIMEOUT）能正确注入并被 RunEvent 记录。
- [ ] 能看到每个 Run 的 token 用量和耗时。

---

## 阶段 2 · 差异化能力（≈ 2–3 周）

> 目标：实现项目真正的技术深度，让 AgentLab 有别于通用评测平台。

### 2.1 Checkpoint 节点选择 + Fork UI

**改动文件：**
- `apps/web/app/experiments/[id]/page.tsx`（新建）
- `packages/adapters/agentlab_adapters/langgraph/__init__.py`

任务清单：
- [ ] Run 详情页展示**所有 checkpoint 节点**（从 LangGraph checkpointer 拉出）。
- [ ] 用户点击某节点 → 弹出 Fork 对话框（可以填 state_patch）。
- [ ] 后端 fork API（`POST /runs/{id}/fork`）创建新 Run 记录 + 触发 Worker fork。
- [ ] **验收：** 从某失败节点 fork 出去修改 state → 重新执行 → 不影响原 Run。

### 2.2 响应录制与受控重放（Phase 0 的 Redis 化 + 智能策略）

**改动文件：** `packages/core/agentlab/recording/response_store.py`

任务清单：
- [ ] Redis 持久化的 RecordingStore（支持 TTL、跨 worker 共享）。
- [ ] 实现**受控重放策略**：
  - 故障点之前 → 100% 命中缓存。
  - 故障点 → 返回 FaultEngine 结果。
  - 故障点之后（分叉后）→ 默认真实调用，也可配置 Mock。
- [ ] **验收：** FAULTED Run 的故障点前轨迹与 CLEAN Run 字节级一致。

### 2.3 多次重复实验 + Flaky Detection

**改动文件：**
- `apps/worker/agentlab_worker/tasks/experiment.py`
- `packages/core/agentlab/scoring/deterministic.py`

任务清单：
- [ ] `experiment.repeat_count > 1` 时，每个 trial 独立执行、独立评分。
- [ ] Flaky 判断：同一 case + run_kind，trials 里既有 passed 又有 failed → 标记 FLAKY。
- [ ] Flaky Rate 进入实验汇总 + Baseline 对比。

### 2.4 版本回归 + CI 门禁

**改动文件：**
- `packages/core/agentlab/engine/orchestrator.py`
- `apps/api/app/api/v1/reports.py`

任务清单：
- [ ] BaselineORM 聚合（从历史实验的 Run / Score 计算 pass_rate / fault_recovery_rate / flaky_rate / p95_duration_ms / avg_cost_usd）。
- [ ] 回归检测：`RegressionReport` 里比 baseline vs candidate 的每个 case。
- [ ] 质量门禁规则：`not_pass_rate_drop > 0.05` / `fault_recovery_rate >= baseline - 0.03` / `no_new_failure` 等。
- [ ] CI：在 `.github/workflows/ci.yml` 里新增一个 `quality-gate` job，调用 CLI `agentlab run --baseline v1 --candidate v2 --fail-on regression`。
- [ ] **验收：** 候选版本的 pass_rate 低于阈值时 CI 红。

### 2.5 Langfuse Trace 关联 + 检索故障

任务清单：
- [ ] 在 Worker 里用 Langfuse SDK 包模型/工具调用 span。
- [ ] RunEvent 里记录 langfuse_trace_id → Run 详情页加"在 Langfuse 中查看"链接。
- [ ] 检索故障（`FaultLayer.RETRIEVAL`）：空召回 / 错误召回 / 陈旧文档。

### 2.6 CLI 真正可用

**改动文件：** `packages/cli/agentlab_cli/main.py`（stub）

任务清单：
- [ ] `agentlab experiment run --suite X --baseline A --candidate B --fail-on regression` → 调用 API 提交 + 轮询状态 + 打印报告。
- [ ] `agentlab run replay --run-id <id> --from-checkpoint <hash>`。
- [ ] 用 `rich` 渲染表格（通过率矩阵、时延 P95、token 成本）。

### 阶段 2 验收 checklist

- [ ] 同一修复策略能**稳定**在相同故障条件下被重复验证（至少 5 次结果一致）。
- [ ] 版本对比页面/CLI 能直观展示 diff。
- [ ] CI 门禁能正确阻断回归。

---

## 阶段 3 · 工程化交付（≈ 1 周收尾）

> 目标：让 AgentLab 从"能跑的 Demo"变成"可交付的产品"。

### 3.1 Docker Compose 一键启动

任务清单：
- [ ] `docker compose up -d` → 所有服务健康 → 浏览器打开 `http://localhost:3000` 能看到控制台。
- [ ] `docker compose down -v` 干净清理。
- [ ] Postgres 启动时自动 `alembic upgrade head`。

### 3.2 GitHub Actions 完整化

**改动文件：** `.github/workflows/ci.yml`

任务清单：
- [ ] 后端 lint → mypy → pytest（含 postgres+redis service container）→ 前端 typecheck → build。
- [ ] 可选 `docker-build` job（build api/web/worker 镜像 → push 到 GHCR）。

### 3.3 SSE 实验进度 + 单元/集成/E2E 测试

任务清单：
- [ ] FastAPI SSE endpoint `GET /experiments/{id}/events` → Web UI 实时刷新状态。
- [ ] 单元测试：`packages/core/tests/` 覆盖 fault_injection、orchestrator、response_store、deterministic scoring。
- [ ] 集成测试：`apps/api/tests/` 覆盖完整 CRUD + Alembic 迁移。
- [ ] E2E：Playwright 跑一遍 Web UI 操作流（创建实验 → 提交 → 看结果）。

### 3.4 数据安全

任务清单：
- [ ] 实验级工具白名单（默认不允许写操作工具）。
- [ ] 数据脱敏：实验结果里的工具输出可配置脱敏（手机号、身份证、API key）。
- [ ] 实验预算：总 token / 总时长超阈值自动熔断。

### 3.5 示例 Agent + 真实测试集 + 演示报告

任务清单：
- [ ] 把"随食出发"第一项目（或一个简化版）接入 AgentLab。
- [ ] 准备 4 个演示 case（美食搜索超时 / 检索为空 / 模型非法输出 / checkpoint replay）。
- [ ] 跑一遍生成完整报告 → 录视频或写 blog post。

---

## 三个技术重点的投入建议

按照原方案的判断，**投入时间优先级**：

| 优先级 | 模块 | 为什么 |
|---|---|---|
| ① | **受控重放（Response Store + Fork）** | 决定 AgentLab 是否真的能做可复现实验；不是别的工具简单拼装就能做的 |
| ② | **故障注入准确性** | `times=1`、call_index 命中、幂等键——任何一个不准，实验数据就全错 |
| ③ | **版本回归与实验报告** | 这是给管理者/CI 看的产出物，但技术深度主要在前两个 |

**不要浪费时间在：** 几十种 LLM Judge 指标、Kubernetes 级混沌、支持所有 Agent 框架——这些明确在"不做"边界里。

---

## 快速启动指南（阶段 0 完成后可跑）

```bash
# 1. 装依赖
poetry install

# 2. 起 Postgres + Redis
docker compose up -d postgres redis

# 3. 建表
poetry run alembic upgrade head

# 4. 起 API
poetry run uvicorn apps.api.app.main:app --reload --port 8000

# 5. 起 Worker（另一个终端）
poetry run celery -A apps.worker.agentlab_worker.celery_app worker --loglevel=info --concurrency=2

# 6. 起前端（又一个终端）
cd apps/web && npm install && npm run dev
```
