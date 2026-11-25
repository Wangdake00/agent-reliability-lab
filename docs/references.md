# AgentLab 开源参考 → 代码映射

> 本文件把《AgentLab 开源参考清单》中的每一个参考点，精确对应到 AgentLab 代码库里的具体文件。实现阶段按此对照，避免重复造轮子或漏抄关键设计。
>
> 总原则：**只取设计，不 Fork 仓库**。参考源的代码质量参差不齐（尤其 AgentCheck 是研究原型），只借鉴其数据结构、参数约定和算法思路。

---

## 一、参考源 → 模块 → 代码文件 总表

| 优先级 | 参考源 | 对应模块 | AgentLab 代码位置 |
|---|---|---|---|
| P0 | aritra741/AgentCheck | 故障注入 / 缓存重放 / 实验结构 | `packages/core/agentlab/engine/fault_injection.py`、`recording/response_store.py`、`recording/replay_policy.py` |
| P0 | langchain-ai/langgraph | 受控重放 / Fork / 状态管理 | `packages/adapters/agentlab_adapters/langgraph/`、`recording/checkpoint_binding.py` |
| P1 | langchain-ai/agentevals | 轨迹评测 / 确定性评分 | `packages/core/agentlab/scoring/deterministic.py`、`scoring/llm_judge.py` |
| P1 | langwatch/scenario | Agent 适配 / 场景编排 | `packages/core/agentlab/adapters/base.py`、`models/domain.py` (TestCaseExpected) |
| P1 | Shopify/toxiproxy | 网络故障 / toxic 参数 | `enums.py` (FaultType)、`engine/fault_injection.py` (jitter_ms) |
| P2 | confident-ai/deepeval | 复合评测指标 | `packages/core/agentlab/scoring/metrics.py` |
| P2 | langfuse/langfuse | Trace / 实验对比 | `packages/core/agentlab/observability/tracer.py` |
| P2 | chaostoolkit/chaostoolkit | 实验 DSL | `models/domain.py` (FaultPlan.hypothesis/probes) |

---

## 二、按模块详细映射

### 模块 1：故障注入引擎

**参考：AgentCheck `agentcheck/fault_injection.py`**

| 参考设计点 | 复用方式 | AgentLab 位置 |
|---|---|---|
| 故障模型 JSON：`layer + target + type + times` | 直接复用结构 | `models/domain.py` → `FaultSpec` / `FaultTarget` / `FaultPlan` |
| 三级选择：`node + tool + call_index` | 直接复用 | `engine/fault_injection.py` → `_target_matches()`、`CallContext` |
| 幂等键：`run_id + fault_id + call_index` | 直接复用，避免重试重复注入 | `engine/fault_injection.py` → `FaultRunState.times_injected` + `last_fired_call_index`；`models/domain.py` Run.dedup_key 注释 |
| 12 种故障类型参数约定（timeout→delay_ms, error→status_code） | 参数对齐 | `engine/fault_injection.py` → `_build_injected_fault()`；`enums.py` → `FaultType` |
| Clean/Faulted/Mitigated 三组展开 | 复用思路 | `engine/orchestrator.py` → `expand()` |

**参考：Toxiproxy `proxies.go`**

| 参考设计点 | 复用方式 | AgentLab 位置 |
|---|---|---|
| latency toxic 支持 `jitter` | 延迟类故障加 `jitter_ms` | `models/domain.py` → `FaultSpec.jitter_ms`；`InjectedFault.effective_delay_ms()` |

**⚠️ 自研必做（AgentCheck 没有）：LangGraph 节点级故障 Hook**
- AgentCheck 绑定 MCP 工具响应 Hook；LangGraph 无内置故障 Hook。
- 实现位置：`packages/core/agentlab/engine/langgraph_hooks.py` → `LangGraphFaultHook`、`RunCallTracker`。
- 集成方式：`LangGraphAdapter` 在节点执行时，每次模型/工具调用前调 `hook.on_model_call()` / `on_tool_call()`，命中则返回 `InjectedFault` 不调真实 API。

---

### 模块 2：受控重放

**参考：LangGraph `checkpoint/memory.py`、`checkpoint/postgres.py`、`graph/state.py`**

| 参考设计点 | 复用方式 | AgentLab 位置 |
|---|---|---|
| Checkpoint 存储键：`thread_id + checkpoint_id` | LangGraph 原生，直接用 MemorySaver/PostgresSaver | `packages/adapters/.../langgraph/__init__.py`（阶段 0 实现 run/replay/fork）|
| Replay 语义：重跑 Checkpoint 后节点 | 理解这一点，知道为何必须自己做响应录制 | `recording/checkpoint_binding.py` docstring |
| Fork：基于 Checkpoint 改状态继续执行，不改原线程 | 直接用 LangGraph fork 机制 | adapter `fork()` + `recording/checkpoint_binding.py` |

**参考：AgentCheck `agentcheck/cache.py`**

| 参考设计点 | 复用方式 | AgentLab 位置 |
|---|---|---|
| 缓存键：`agent_version + case_id + node + tool/model + normalized_args_hash + call_index` | 键格式完全一致 | `recording/response_store.py` → `build_response_key()` |
| 故障点后分叉：`cache → fault → live` | 复用切换逻辑 | `recording/replay_policy.py` → `ReplayPolicy.decide()` / `ReplayPhase` |

**⚠️ 自研必做：响应录制与 LangGraph Checkpoint 绑定**
- LangGraph Replay 重跑节点会让模型/API 返回新结果 → 实验条件不一致。
- 实现位置：`recording/checkpoint_binding.py` → `CheckpointBoundKey`，键扩展为 `thread_id + checkpoint_id + node + target + args_hash + call_index`。
- 一致性校验：`trajectories_match()`（验收"故障点前轨迹保持一致"）。

---

### 模块 3：评测引擎

**参考：AgentEvals `langchain/evals/trajectory/deterministic.py`、`trajectory/llm.py`**

| 参考设计点 | 复用方式 | AgentLab 位置 |
|---|---|---|
| 轨迹匹配三模式：`exact` / `subset` / `superset` | 直接实现（+ contains 子序列） | `scoring/deterministic.py` → `match_trajectory()`；`enums.py` → `TrajectoryMatchMode`；`models/domain.py` → `TestCaseExpected.trajectory_match_mode` |
| LLM Judge Prompt 结构（角色/维度/输出格式） | 复用 Prompt 模板 | `scoring/llm_judge.py` → `TRAJECTORY_ACCURACY_PROMPT`、`TASK_COMPLETION_PROMPT` |

**参考：DeepEval `metrics/agent/task_completion.py`、`step_efficiency.py`**

| 参考设计点 | 复用方式 | AgentLab 位置 |
|---|---|---|
| 任务完成度、步骤效率指标定义 | 取指标名和计算思路，自己从轨迹算 | `scoring/metrics.py` → `ExperimentMetrics.task_completion` / `step_efficiency` |

**边界**：首版只取 1–2 个指标；不全量集成 DeepEval。

---

### 模块 4：实验编排与 CI 门禁

**参考：Scenario `scenario/agent_adapter.py`、`scenario.py`**

| 参考设计点 | 复用方式 | AgentLab 位置 |
|---|---|---|
| Agent Adapter 抽象接口 `call(user_input, context)` | 参考其接口形状，扩展为 run/replay/fork/cancel | `adapters/base.py` → `AgentAdapter` ABC |
| 测试用例 DSL：`input + expected_output + expected_trajectory` | 复用结构 | `models/domain.py` → `TestCase` / `TestCaseExpected` |

**参考：Chaos Toolkit `experiment.py`**

| 参考设计点 | 复用方式 | AgentLab 位置 |
|---|---|---|
| 实验 DSL：`steady-state hypothesis + action + probe` | fault_plan 增加 hypothesis/probes 字段 | `models/domain.py` → `FaultPlan.hypothesis` / `.probes` |

**⚠️ 自研必做：CI 门禁阈值规则**
- 配置：`config/quality_gate.yaml`（`thresholds: { regression_rate, recovery_rate_drop, ... }`）。
- 解析：`packages/core/agentlab/config/quality_gate.py` → `QualityGateConfig`。
- 判定：`packages/core/agentlab/engine/regression.py` → `evaluate_gate()`。
- CI：`.github/workflows/quality-gate.yml`（对应 CLI `--fail-on regression`）。

**⚠️ 自研必做：版本对比量化差异计算**
- AgentCheck 只有单次实验，无版本对比。
- 实现：`engine/regression.py` → `compare_versions()` 聚合 baseline vs candidate 指标，计算差异、逐 case 分类（IMPROVED/UNCHANGED/REGRESSED/NEW_FAILURE），产出 `RegressionReport`。
- 指标聚合：`scoring/metrics.py` → `compute_experiment_metrics()` / `diff_metrics()`。

---

### 模块 5：观测与 Trace

**参考：Langfuse**

| 参考设计点 | 复用方式 | AgentLab 位置 |
|---|---|---|
| 直接用官方 SDK，不重写 Trace | `pip install langfuse` | `pyproject.toml` 依赖；`observability/tracer.py` → `AgentLabTracer` |
| 实验=session / run=trace / 节点工具=span | 按此映射 | `AgentLabTracer.start_experiment()` / `start_run_trace()` / `span()` |

**硬性要求（平台自身测试）**：Langfuse 不可用时实验仍能完成 → tracer 全程 degrade-safe，所有方法 try/except no-op。

---

## 三、自研必做项总览（开源没有，必须自己写）

| 自研项 | 代码位置 | 状态 |
|---|---|---|
| LangGraph 原生故障注入 Hook | `engine/langgraph_hooks.py` | ✅ 骨架已建，阶段 0 接 LangGraph |
| 响应录制 + Checkpoint 绑定 | `recording/checkpoint_binding.py` | ✅ 骨架已建 |
| 版本对比量化差异计算 | `engine/regression.py` + `scoring/metrics.py` | ✅ 已实现 |
| CI 门禁阈值规则 | `config/quality_gate.yaml` + `config/quality_gate.py` | ✅ 已实现 |
| 故障命中审计日志 | `engine/fault_injection.py` (FAULT_HIT/MISSED 事件) | ✅ 已实现 |

---

## 四、编码顺序（按参考清单第四节）

```text
1. LangGraph Time-Travel 官方文档
   → packages/adapters/.../langgraph/__init__.py  跑通 run/replay/fork

2. AgentCheck fault_injection.py
   → engine/fault_injection.py  写故障模型 JSON 和命中逻辑  ✅ 已对齐

3. AgentCheck cache.py
   → recording/response_store.py + replay_policy.py  响应录制层  ✅ 已对齐

4. AgentEvals deterministic evaluator
   → scoring/deterministic.py  集成轨迹评分  ✅ 已对齐（4 模式）

5. Scenario agent_adapter.py
   → adapters/base.py  完善 LangGraph Adapter 接口  ✅ 已建

6. Langfuse SDK
   → observability/tracer.py  做 Trace  ✅ 已建（degrade-safe）
```

---

## 五、避坑指南（落地检查项）

1. **AgentCheck 是研究原型**：只参考设计，不 Fork 当底座。代码里不 import agentcheck。
2. **LangGraph Replay 会重跑节点**：必须做响应录制（`recording/`），否则 FAULTED Run 的故障点前轨迹不一致。验收用 `trajectories_match()`。
3. **故障必须支持 `times=1`**：`FaultRunState` 已保证 `times` 不超、call_index 单调不重入。单元测试必须覆盖"重试不重复注入"。
4. **不集成完整 Langfuse/Phoenix**：只用 SDK。`AgentLabTracer` 配置缺失时必须 no-op。
5. **LLM Judge 失败时确定性评分仍有效**：`scoring/llm_judge.py` 的 `evaluate()` 返回 None 时，调用方必须回退到 `DeterministicScorer` 的结果，不得让 Run 无评分。
6. **幂等键**：Run 用 `experiment_id + case_id + run_kind + trial_no`（`Run.build_dedup_key`），DB 层 `dedup_key` 唯一约束保证重复队列消息不产生重复 Run。
