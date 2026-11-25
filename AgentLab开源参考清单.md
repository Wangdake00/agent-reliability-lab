# AgentLab 开源参考清单（按模块对应）

> 本清单**严格对应 AgentLab 构建方案的核心模块**，每个条目明确：参考源、具体看什么、自研边界、文件路径。避免盲目照搬整个仓库，只取所需。

---

## 一、参考总览（按优先级排序）

| 优先级 | 仓库 | 适用模块 | 核心参考价值 |
|---|---|---|---|
| P0 | [aritra741/AgentCheck](https://github.com/aritra741/AgentCheck) | 故障注入、缓存重放、实验结构 | 最接近的研究原型，故障模型和实验设计直接可用 |
| P0 | [langchain-ai/langgraph](https://github.com/langchain-ai/langgraph) | 受控重放、Fork、状态管理 | 官方实现 Time-Travel/Checkpoint，AgentLab 必须原生绑定 |
| P1 | [langchain-ai/agentevals](https://github.com/langchain-ai/agentevals) | 轨迹评测、确定性评分 | LangChain 官方轨迹评分器，可直接集成 |
| P1 | [langwatch/scenario](https://github.com/langwatch/scenario) | Agent 适配、场景编排 | 通用 Agent Adapter 抽象，场景 DSL 设计 |
| P1 | [Shopify/toxiproxy](https://github.com/Shopify/toxiproxy) | 网络故障 | 成熟的网络故障注入方案，参数设计可复用 |
| P2 | [confident-ai/deepeval](https://github.com/confident-ai/deepeval) | 复合评测指标 | 任务完成度、步骤效率等指标定义 |
| P2 | [langfuse/langfuse](https://github.com/langfuse/langfuse) | Trace、实验对比 | 观测层基础设施，直接用 SDK 不重写 |
| P2 | [chaostoolkit/chaostoolkit](https://github.com/chaostoolkit/chaostoolkit) | 实验 DSL | 故障实验的 steady-state hypothesis 结构设计 |

---

## 二、按模块拆解参考点

### ▶️ 模块 1：故障注入引擎（AgentLab 核心差异化）

#### 参考源 1：AgentCheck（P0）
- **仓库**：`https://github.com/aritra741/AgentCheck`
- **参考文件**：
  - `agentcheck/fault_injection.py`：故障命中逻辑（`node + tool + call_index` 三级选择）、12 种故障类型的定义（超时、异常、空结果等）
  - `agentcheck/experiment.py`：Clean/Faulted/Mitigated 三组对照的展开逻辑
  - `agentcheck/pass_fail.py`：确定性故障处理检查（是否重试、是否降级）
- **参考内容**：
  1. 故障模型 JSON 结构：`layer + target + type + times`，直接复用
  2. 故障命中的幂等性：`run_id + fault_id + call_index` 键，避免重试时重复注入
  3. 12 种故障类型的参数设计（比如 timeout 要传 `delay_ms`，error 要传 `status_code`）
- **自研边界**：AgentCheck 绑定 MCP，AgentLab 必须自己写 **LangGraph 节点执行 Hook** 来注入故障（不能用 MCP 工具响应 Hook）

#### 参考源 2：Toxiproxy（P1）
- **仓库**：`https://github.com/Shopify/toxiproxy`
- **参考文件**：
  - `proxies.go`：toxic 类型定义（latency、bandwidth、timeout、down）
  - `client/client.go`：toxic HTTP API 调用方式
- **参考内容**：toxic 参数设计（比如 latency 支持 `jitter`），后续扩展网络故障时复用
- **自研边界**：Toxiproxy 是 TCP 代理，AgentLab 用它的参数设计，不用代理层（首版不做网络故障）

---

### ▶️ 模块 2：受控重放（AgentLab 另一核心差异化）

#### 参考源 1：LangGraph 官方实现（P0）
- **仓库**：`https://github.com/langchain-ai/langgraph`
- **核心文件**：
  - `libs/langgraph/langgraph/checkpoint/memory.py`：`MemorySaver`（内存 Checkpoint 存储，POC 阶段用）
  - `libs/langgraph/langgraph/checkpoint/postgres.py`：`PostgresSaver`（生产可用的 Checkpoint 存储）
  - `libs/langgraph/langgraph/graph/state.py`：`CompiledStateGraph.replay()` / `.fork()` 方法实现
  - 官方文档：[Use Time Travel](https://docs.langchain.com/oss/python/langgraph/use-time-travel)
- **参考内容**：
  1. Checkpoint 的存储键：`thread_id + checkpoint_id`
  2. Replay 的真实语义：**重跑 Checkpoint 后的节点，模型/API 会重新调用**
  3. Fork 的实现：基于 Checkpoint 修改状态后继续执行，不修改原始线程
- **自研边界**：LangGraph 只负责状态恢复，**响应录制层必须自己写**（否则 Replay 时模型返回不同结果，实验条件不一致）

#### 参考源 2：AgentCheck（P0）
- **参考文件**：
  - `agentcheck/cache.py`：响应缓存的 Key 设计（`agent_version + case_id + node + tool/model + normalized_args_hash + call_index`）
  - `agentcheck/cache.py`：故障点后的分叉逻辑（缓存命中故障点后切换为真实执行）
- **参考内容**：
  1. 响应缓存的 Key 格式，直接复用
  2. 故障触发后的执行切换：`cache → fault → live`
- **自研边界**：AgentCheck 的缓存是 MCP 工具响应缓存，AgentLab 要扩展为 **LangGraph 节点输出缓存 + 模型调用缓存**

---

### ▶️ 模块 3：评测引擎（确定性评分优先）

#### 参考源 1：AgentEvals（P1）
- **仓库**：`https://github.com/langchain-ai/agentevals`
- **参考文件**：
  - `langchain/evals/trajectory/deterministic.py`：`TrajectoryMatchEvaluator`（工具调用序列的确定性匹配）
  - `langchain/evals/trajectory/llm.py`：LLM Judge 的 Prompt 模板（`TRAJECTORY_ACCURACY_PROMPT`）
- **参考内容**：
  1. 轨迹匹配的三种模式：`exact`（完全匹配）、`subset`（包含匹配）、`superset`（超集匹配）
  2. LLM Judge 的 Prompt 结构（角色设定、评分维度、输出格式）
- **自研边界**：直接复用确定性评分器，LLM Judge 部分可以直接集成 AgentEvals 的实现

#### 参考源 2：DeepEval（P2）
- **仓库**：`https://github.com/confident-ai/deepeval`
- **参考文件**：
  - `deepeval/metrics/agent/task_completion.py`：`TaskCompletionMetric`（任务完成度评分）
  - `deepeval/metrics/agent/step_efficiency.py`：`StepEfficiencyMetric`（步骤效率评分）
- **参考内容**：指标的定义和评分逻辑，选 1-2 个首版实现
- **自研边界**：不要全集成 DeepEval，只取需要的指标定义

---

### ▶️ 模块 4：实验编排与 CI 门禁

#### 参考源 1：Scenario（P1）
- **仓库**：`https://github.com/langwatch/scenario`
- **参考文件**：
  - `scenario/agent_adapter.py`：通用 Agent Adapter 接口（`async def call(user_input, context)`）
  - `scenario/scenario.py`：场景 DSL 的结构定义（输入、预期输出、边界条件）
- **参考内容**：
  1. Agent Adapter 的抽象接口，AgentLab 的 LangGraph Adapter 要实现这个接口
  2. 测试用例的 DSL 结构：`input + expected_output + expected_trajectory`
- **自研边界**：Scenario 是用户模拟测试，AgentLab 要扩展支持故障计划绑定

#### 参考源 2：Chaos Toolkit（P2）
- **仓库**：`https://github.com/chaostoolkit/chaostoolkit`
- **参考文件**：
  - `chaostoolkit/experiment.py`：实验 DSL 的结构（`steady-state hypothesis + action + probe`）
- **参考内容**：AgentLab 的 `fault_plan.json` 结构可以参考这个：`hypothesis（预期故障后状态） + action（注入故障） + probe（验证状态）`
- **自研边界**：不要集成 Chaos Toolkit，只复用它的 DSL 结构设计

---

### ▶️ 模块 5：观测与 Trace（基础设施）

#### 参考源 1：Langfuse（P2）
- **仓库**：`https://github.com/langfuse/langfuse`
- **参考内容**：直接用官方 Python SDK（`pip install langfuse`），不用自己写 Trace
- **集成方式**：
  ```python
  from langfuse import Langfuse
  langfuse = Langfuse()
  # 每个实验作为一个 session
  # 每个 run 作为一个 trace
  # 每个节点/工具调用作为一个 span
  ```

---

## 三、自研必做项（开源没有，必须自己写）

这些是 AgentLab 区别于开源项目的核心，**不能抄，必须独立实现**：

| 自研项 | 为什么开源没有 | 实现要点 |
|---|---|---|
| LangGraph 原生故障注入 Hook | AgentCheck 绑定 MCP，LangGraph 没有内置故障 Hook | 用 LangGraph 的 `node_hook` 或自定义 `Checkpoint` 包装，在节点执行前后注入故障 |
| 响应录制 + LangGraph Checkpoint 绑定 | LangGraph Replay 会重跑节点，没有响应缓存 | 自定义 `ResponseStore`，用 `thread_id + checkpoint_id + node_id + args_hash + call_index` 做键 |
| 版本对比的量化差异计算 | AgentCheck 只有单次实验，没有版本对比 | 聚合两次版本的指标（通过率、恢复率、时延），计算差异并生成报告 |
| CI 门禁阈值规则 | 开源没有 Agent 回归的门禁 | 自定义 YAML 规则：`thresholds: { regression_rate: 0.0, recovery_rate_drop: 0.05 }` |
| 故障命中审计日志 | AgentCheck 只有结果，没有详细审计 | 每次注入记录：故障 ID、目标节点、调用序号、注入前后请求、实际注入次数 |

---

## 四、参考优先级与编码顺序

```text
1. 先读 LangGraph Time-Travel 官方文档 → 写 LangGraph Adapter 跑通 Checkpoint/Replay/Fork
2. 读 AgentCheck 的 fault_injection.py → 写故障注入模型 JSON 和命中逻辑
3. 读 AgentCheck 的 cache.py → 写响应录制层（适配 LangGraph 节点）
4. 读 AgentEvals 的 deterministic evaluator → 集成轨迹评分
5. 读 Scenario 的 Agent Adapter → 完善 LangGraph Adapter 接口
6. 最后集成 Langfuse 做 Trace
```

---

## 五、避坑指南

1. **AgentCheck 是研究原型**：最后提交停在 2026.7，代码质量一般，只参考设计，不要 Fork 当底座。
2. **LangGraph Replay 会重跑节点**：必须自己做响应录制，否则实验条件不一致。
3. **不要集成完整 Langfuse/Phoenix**：直接用 SDK，不重写 Trace 平台。
4. **故障必须支持 `times=1`**：否则重试时会重复注入，实验失真（AgentCheck 已经踩过这个坑）。
