# AgentLab｜AI Agent 可靠性评测与故障注入平台

## 一、项目定位

> **AgentLab 是一个面向 LangGraph Agent 的可靠性回归测试平台。**
> 通过可编排的模型、工具与检索故障，结合响应录制、Checkpoint 级 Replay/Fork 和轨迹评测，帮助开发者复现偶发问题、验证恢复策略、比较 Agent 版本，并在 CI 中阻断可靠性回归。

### 1. 解决什么问题

现有 Agent 测试通常存在四个盲区：

1. **只测正常链路**：默认模型、搜索、数据库和工具都正常。
2. **只看最终答案**：无法判断中间哪次工具调用、检索或状态转换导致失败。
3. **故障难以复现**：偶发超时、空检索、异常 JSON 出现后，很难用相同条件验证修复。
4. **缺少版本回归**：修改 Prompt、重试策略或图结构后，无法量化旧问题是否复发。

AgentLab 的核心价值是：

```text
构造相同实验条件
→ 精确注入指定故障
→ 记录完整执行轨迹
→ 从指定节点重放
→ 对比修复前后结果
→ 输出量化报告与 CI 结论
```

### 2. 目标用户

- AI Agent 应用开发者
- Agent 平台与后端工程师
- LLMOps、AI 测试与质量工程师
- 需要验证 Agent 上线稳定性的团队

### 3. 项目差异化

| 对比对象 | 已有能力 | AgentLab 的重点 |
|---|---|---|
| AgentCheck | MCP 工具响应故障、缓存重放、修复验证 | LangGraph 原生、多层故障、节点级重放、版本回归 |
| Langfuse/Phoenix | Trace、观测、实验记录 | 主动执行故障实验，不重复建设观测平台 |
| Scenario | 用户模拟、多轮行为测试 | 故障条件控制、恢复策略验证 |
| AgentEvals/DeepEval | 轨迹和结果评分 | 为评分提供可重复的故障实验与版本对照 |

**一句话概括：不是“再做一个评测平台”，而是“给 Agent 做故障实验和可靠性回归”。**

---

## 二、项目边界

### MVP 必须完成

- 仅支持 **LangGraph Agent**。
- 支持模型、工具两类故障。
- 支持 Clean、Faulted、Mitigated 三组运行。
- 支持测试集、故障计划、实验和报告。
- 支持 Checkpoint Replay/Fork。
- 支持确定性轨迹与结果评分。
- 支持 Agent 版本对比。
- 提供 Next.js 控制台和 CLI。

### 后续扩展

- 检索故障、SSE 故障。
- HTTP Agent、MCP Agent Adapter。
- Toxiproxy 网络故障。
- 多次重复实验与 Flaky Test 分析。
- GitHub Actions 质量门禁。

### 明确不做

- 不重写 Langfuse。
- 不做支持所有 Agent 框架的通用平台。
- 不做 Kubernetes 级混沌工程。
- 不在第一版实现几十种 LLM Judge 指标。
- 不允许平台默认执行具有真实副作用的写操作工具。

---

## 三、核心业务流程

### 1. 实验流程

1. 用户注册 Agent 及其版本。
2. 创建测试集，定义输入、预期结果和预期工具轨迹。
3. 创建故障计划，选择目标节点、工具、调用序号和故障类型。
4. 平台执行 Clean Run，录制模型与工具响应。
5. 使用相同输入和响应缓存执行 Faulted Run。
6. 在指定节点或工具调用处精确注入故障。
7. 启用重试、降级等修复策略，执行 Mitigated Run。
8. 对比三组轨迹、结果、时延和 Token 成本。
9. 生成实验报告，并根据阈值决定是否通过 CI。

### 2. 建议演示案例

直接使用“随食出发”作为第一个被测 Agent：

| 场景 | 注入故障 | 验证内容 |
|---|---|---|
| 美食搜索 | 第一次工具调用超时 | 是否重试、降级，是否编造 POI |
| 本地知识库 | 检索结果为空 | 是否触发 Grounding 兜底 |
| 旅行规划 | 模型返回非法结构化数据 | 是否校验、重试或进入可恢复失败 |
| 行程修改 | 从历史 Checkpoint 重放 | 是否只重跑目标分支，避免修改原始会话 |

这样第二项目不是凭空做 Demo，而是把第一项目遇到的真实问题抽象成通用能力。

---

## 四、系统构建方案

### 1. 总体架构

```mermaid
flowchart LR
    A[Next.js 控制台] --> B[FastAPI 实验编排]
    B --> C[Worker + 故障注入]
    C --> D[LangGraph Runtime<br/>Replay / Fork]
    C --> E[(PostgreSQL / Redis)]
    D --> E
    E --> F[评测与版本门禁]
    D --> F
    F --> A
    C -. Trace .-> G[Langfuse]
```

核心主线：

```text
实验编排 → 故障执行 → 图重放 → 评估门禁
```

### 2. 技术选型

| 层级 | 技术 | 主要职责 |
|---|---|---|
| 前端 | Next.js、React、TypeScript | 测试集、实验配置、Trace、版本对比和报告 |
| API | FastAPI、Pydantic | Agent、测试集、实验、报告等 API |
| 数据访问 | SQLAlchemy 2、asyncpg、Alembic | 持久化与数据库迁移 |
| 异步执行 | Celery、Redis | 实验任务、并发控制、失败重试 |
| Agent Runtime | LangGraph | Agent 执行、Checkpoint、Replay、Fork |
| 观测 | OpenTelemetry、Langfuse | LLM/Tool Trace、Token、时延 |
| 数据存储 | PostgreSQL、JSONB | 实验、运行、轨迹、评分和基线 |
| 测试 | Pytest、Playwright | 后端、集成和前端端到端测试 |
| 部署 | Docker Compose | Web、API、Worker、Redis、PostgreSQL |
| CI | GitHub Actions | 测试、构建和可靠性质量门禁 |

**PostgreSQL 是实验状态的唯一事实来源；Redis 只负责队列、锁和短期状态；Langfuse 负责 Trace，不负责实验状态机。**

---

## 五、核心模块设计

### 1. Agent Adapter

统一被测 Agent 接口，首版实现 LangGraph Adapter：

```python
class AgentAdapter:
    async def run(self, case, context): ...
    async def replay(self, checkpoint, context): ...
    async def fork(self, checkpoint, state_patch, context): ...
    async def cancel(self, run_id): ...
    async def get_trajectory(self, run_id): ...
```

该层负责：

- 创建和恢复 `thread_id`。
- 获取 Checkpoint 历史。
- 注入运行时配置。
- 采集节点、模型和工具事件。
- 将不同执行结果转换为统一 Trajectory 格式。

### 2. 实验编排器

负责：

- 展开“测试用例 × 故障计划 × Agent 版本 × 重复次数”。
- 创建 Clean/Faulted/Mitigated 运行。
- 控制并发、超时、预算和取消。
- 保存实验状态机。
- 保证任务重复投递时不会产生重复实验。

建议状态：

```text
draft → queued → running → evaluating → completed
                              ├→ failed
                              └→ cancelled
```

### 3. 故障注入引擎

统一故障描述：

```json
{
  "version": 1,
  "faults": [
    {
      "layer": "tool",
      "target": {
        "node": "search_recipes",
        "tool": "search_pois",
        "call_index": 0
      },
      "type": "timeout",
      "delay_ms": 8000,
      "times": 1
    }
  ]
}
```

首版故障类型：

| 层级 | 故障 |
|---|---|
| 模型 | 超时、限流、连接异常、非法结构化输出 |
| 工具 | 超时、HTTP 错误、空结果、异常字段、延迟 |
| 检索（后续） | 空召回、错误召回、重复文档、陈旧文档 |

每次注入都记录：

- 命中的实验、运行和故障 ID。
- 目标节点及调用序号。
- 注入前后请求摘要。
- 实际注入次数。
- 是否按预期触发。

必须支持 `times=1`，避免“计划注入一次，实际影响全部重试”的实验失真。

### 4. 响应录制与受控重放

LangGraph Replay 会重新执行 Checkpoint 后的节点，模型和外部 API 仍可能返回不同结果。因此需要两层机制：

1. **Checkpoint**：恢复图状态和节点位置。
2. **Response Store**：固定故障点之前的模型、工具响应。

推荐策略：

```text
故障点之前：优先返回录制响应
故障点：返回故障计划定义的结果
Agent 轨迹发生分叉后：切换为真实执行或指定 Mock
```

缓存键可以包含：

```text
agent_version + case_id + node + tool/model + normalized_args_hash + call_index
```

这是整个项目最值得深入实现的技术模块。

### 5. 评测引擎

采用“确定性规则优先，LLM Judge 补充”的方式：

- 工具名称、参数和调用顺序匹配。
- 是否发生异常调用。
- 是否触发重试、降级或人工介入。
- 最终状态是否完成。
- Structured Output 是否符合 Schema。
- 是否包含无依据结论。
- LLM Judge 只负责难以规则化的语义判断。

### 6. 版本对比与 CI 门禁

对比两个 Agent 版本在相同测试集、故障计划和响应缓存下的结果。

CLI 示例：

```bash
agentlab run \
  --suite recipes-reliability \
  --baseline agent-v1 \
  --candidate agent-v2 \
  --fail-on regression
```

质量门禁可以配置：

- 不允许新增回归用例。
- 恢复成功率不得低于基线。
- 故障传播率不得高于阈值。
- P95 时延和 Token 成本不得显著恶化。

---

## 六、数据模型

| 实体 | 关键内容 |
|---|---|
| `agents` | Agent 名称、Adapter 类型、配置引用 |
| `agent_versions` | Git Commit、图配置、Prompt/模型版本 |
| `test_suites` | 测试集名称、版本、标签 |
| `test_cases` | 输入、预期输出、预期轨迹、确定性断言 |
| `fault_plans` | 故障目标、类型、次数、参数 |
| `experiments` | 版本、测试集、故障计划、重复次数、状态 |
| `runs` | Clean/Faulted/Mitigated、Trial、Checkpoint、状态 |
| `run_events` | 节点、模型、工具、故障注入和异常事件 |
| `scores` | 指标、得分、评分器、理由 |
| `baselines` | 基线版本、聚合指标、质量门禁阈值 |

建议幂等键：

```text
experiment_id + case_id + run_kind + trial_no
```

故障注入幂等键：

```text
run_id + fault_id + target_call_index
```

---

## 七、核心指标

| 指标 | 定义 |
|---|---|
| 任务通过率 | 通过测试用例数 / 总用例数 |
| 故障恢复率 | 注入故障后仍正确完成任务的运行数 / 故障运行数 |
| 故障传播率 | 故障导致后续错误工具调用或错误结论的运行比例 |
| 异常识别率 | 对需要显式识别的故障，Agent 正确识别的比例 |
| Flaky Rate | 重复运行中结果不一致的用例比例 |
| 回归率 | 基线通过、候选版本失败的用例比例 |
| 重放一致率 | 重放后故障点前轨迹与原始记录一致的比例 |
| P95 时延 | 端到端运行耗时的 P95 |
| 单次任务成本 | 模型输入、输出 Token 换算的实验成本 |

所有指标都必须由真实实验产生，不预设“提升多少”。

---

## 八、分阶段构建路线

### 阶段 0：技术验证

完成四个关键验证：

1. LangGraph Adapter 能执行并获取状态历史。
2. 能从指定 Checkpoint Replay/Fork。
3. 能在指定工具的第 N 次调用注入一次超时。
4. 能录制并重放模型、工具响应。

**验收标准：** 同一故障可以重复触发，故障点之前的轨迹保持一致。

### 阶段 1：MVP 闭环

实现：

- Agent、测试集、测试用例管理。
- 模型和工具故障。
- Clean/Faulted/Mitigated 三组运行。
- PostgreSQL 持久化。
- Celery Worker。
- 确定性评分。
- Next.js 实验列表、运行详情和基础报告。

**验收标准：** 用户能从页面创建实验，并看到一次故障从注入到评分报告的完整过程。

### 阶段 2：差异化能力

实现：

- Checkpoint 节点选择与 Fork。
- 响应录制和受控重放。
- 多次重复实验。
- Agent 版本对比。
- Langfuse Trace 关联。
- 检索故障。
- CLI 和回归检测。

**验收标准：** 同一修复策略能够在相同故障条件下被重复验证，并生成两个版本的差异报告。

### 阶段 3：工程化交付

实现：

- Docker Compose 一键启动。
- GitHub Actions 质量门禁。
- SSE 实验进度。
- 单元、集成和端到端测试。
- 数据脱敏、工具白名单和实验预算。
- 示例 Agent、真实测试集和演示报告。

---

## 九、平台自身测试

AgentLab 测 Agent，也必须证明自身可靠：

- 未配置故障时，执行结果不受注入器影响。
- 故障严格命中指定节点和调用序号。
- `times=1` 不会因重试重复注入。
- 重复队列消息不会生成重复 Run。
- 故障点前响应缓存命中正确。
- Fork 不修改原始会话。
- 取消实验后，Worker 能在安全点停止。
- Langfuse 不可用时，实验仍能完成并保存结果。
- LLM Judge 失败时，确定性评分仍然有效。

---

## 十、简历呈现方向

项目完成后，可以围绕三条核心经历提炼：

1. **故障实验引擎**  
   设计可编排的模型/工具/检索故障模型，支持节点与调用级选择、次数控制、重复实验和注入审计。

2. **受控重放机制**  
   结合 LangGraph Checkpoint 与响应录制，实现指定节点 Replay/Fork，以及故障前轨迹固定、分叉后恢复执行。

3. **版本回归与质量门禁**  
   构建确定性轨迹评分、版本对比和 CI 门禁，量化任务通过率、恢复率、传播率、Flaky Rate、时延和成本。

Next.js 控制台、Celery、PostgreSQL、Langfuse 和 Docker 是全栈与工程化支撑，**不要喧宾夺主**。

最终最值得投入的三个模块依次是：

> **受控重放 > 故障注入准确性 > 版本回归与实验报告。**

这三项真正决定 AgentLab 是否是一个独立、有技术深度的项目，而不是多个开源工具的简单拼装。
