# AgentLab

![License](https://img.shields.io/badge/license-MIT-green) ![Python](https://img.shields.io/badge/Python-3.11%2B-blue) ![Tests](https://img.shields.io/badge/tests-145%20passed-brightgreen)

**AI Agent 可靠性评测平台** —— 对 Agent 做故障注入、恢复验证与回归评测，目标项目零代码改动。

AgentLab 回答的问题不是"这个 Agent 答得好不好"，而是：**它挂的时候怎么挂？能恢复吗？降级后还可用吗？** 通过向目标 Agent 注入真实的故障（模型 429、工具连接失败、检索空结果……），量化其容错行为，并在真实 Agent 上捕获过静默可靠性缺陷。

## 特性

- **零侵入接入**：目标项目不需要安装任何 AgentLab 代码、不改动一行源码。只需一个可导入的 LangGraph graph factory 和一份 runtime 配置（venv 路径 + factory + .env）。依赖池完全隔离——AgentLab 与目标项目各自的 venv 互不污染。
- **故障注入**：runner 在目标进程内类级 patch `langchain_core` 的 `BaseChatModel` / `BaseTool` 公共接口，从外部拦截调用并注入故障，目标 Agent 全程无感知。支持 model 层 4 类 + tool 层 4 类故障（见下表）。
- **三种运行**：CLEAN（正常基线）/ FAULTED（故障注入，观察传播与降级）/ MITIGATED（注入 + 自动重试，验证恢复能力）。
- **注入审计**：每次注入产生 `fault_hit` / `fault_error` / `recovery_retry` 审计事件，注入/恢复摘要随结果回传——恢复率、传播率统计的数据源。
- **评分与断言**：确定性断言（`state_contains` / `state_equals` / `answer_contains` / `answer_not_contains`）+ 可选 LLM Judge（OpenAI 兼容 API，degrade-safe）。
- **单机模式**：一条命令跑完实验矩阵并产出自包含 HTML 报告，不需要数据库和消息队列。
- **fail-fast 接入校验**：case 输入键与图 input schema 无交集时立刻报错并列出可用键，杜绝"传错键静默烧掉整轮实验"。

## 支持的故障类型

| 层 | 类型 | 行为 |
|---|---|---|
| model / tool | `timeout` / `delay` | 延迟真实调用（真实超时的样子） |
| model | `rate_limit` | 抛出 429 限流异常 |
| model / tool | `connection_error` | 抛出连接重置异常 |
| model | `invalid_output` | 返回畸形输出 |
| tool | `http_error` | 抛出 HTTP 5xx 异常 |
| tool | `empty_result` | 返回空结果（软故障） |
| tool | `bad_fields` | 返回缺失关键字段的结果 |

## 快速开始

### 单机模式（推荐，10 分钟上手）

```bash
git clone https://github.com/Wangdake00/agent-reliability-lab.git && cd agent-reliability-lab
uv sync

# 1. 扫描目标项目，自动生成接入配置（自动探测 graph factory / venv / .env）
uv run agentlab local init /path/to/your-langgraph-agent

# 2. 按生成的骨架补 cases 和故障计划（结构见下节），然后一条命令测完
uv run agentlab local run examples/experiments/smoke_matrix.json
#   → 逐 run 进度 → LLM Judge 评分 → 指标汇总 → results/report.html

# 3. 从已有结果重建报告（不重跑）
uv run agentlab local report examples/experiments/smoke_matrix.json
```

`local run` 支持断点续跑：结果记录在 JSONL 中，中断后重跑只补未完成/失败的 run。

### HTTP 模式（任意语言）

目标不限于 Python——**任何暴露 HTTP 接口的 agent（Java / Go / JS / …）都能测**。功能评测走 HTTP 调用，故障注入在网络层做：AgentLab 启动一个 LLM 反向代理，把目标 agent 的 LLM base_url 指到代理即可，拦截 `*/chat/completions` 注入 429 / 500 / 畸形输出 / 连接重置 / 延迟，其余请求（含鉴权头）原样透传。

```bash
# 1. 把你的 agent 的 LLM base_url 指向代理端口（如 http://127.0.0.1:18901/v1）并启动它
# 2. 矩阵配置 target.mode = "http"（示例：examples/experiments/smoke_matrix_http.json）
uv run agentlab local run examples/experiments/smoke_matrix_http.json
```

HTTP 模式配置（参考 [`examples/experiments/smoke_matrix_http.json`](examples/experiments/smoke_matrix_http.json)）：`base_url`（agent 接口）、`request`（POST body 模板）、`answer_path`（响应中答案的点路径）、`llm_upstream`（LLM 服务商 base）。最小可运行 demo 见 [`examples/http_demo/`](examples/http_demo/)，真实开源 Java Agent 实测见 [`examples/java_target/`](examples/java_target/)。

### 矩阵配置

实验 = case 矩阵 × 三种 run_kind，参考 [`examples/experiments/smoke_matrix.json`](examples/experiments/smoke_matrix.json)（完整 42-run 配置见 [`suishichufa_matrix.json`](examples/experiments/suishichufa_matrix.json)）：

```jsonc
{
  "target": {
    "factory": "app.agents.graph:_build_graph",   // 模块:函数，返回 LangGraph 图
    "venv_python": ".../.venv/Scripts/python.exe",
    "cwd": "/path/to/target", "env_file": "/path/to/.env",
    "timeout_seconds": 240
  },
  "cases": [{"id": "c1", "group": "rag", "query": "宫保鸡丁怎么做？",
             "assertions": [{"type": "answer_not_contains", "value": "对话处理失败"}]}],
  "fault_plans": {"F1": {"faults": [{"id": "f-429", "layer": "model",
                                     "type": "rate_limit", "times": 1}]}},
  "blocks":  [{"id": "A", "fault_plan": "F1", "case_groups": ["rag"]}],
  "judge":   {"model": "qwen-flash"}              // 可选，需 DASHSCOPE_API_KEY / OPENAI_API_KEY
}
```

### 产出指标

| 指标 | 含义 |
|---|---|
| 注入命中率 | 故障实际触发的比例（平台自身正确性，期望 100%） |
| CLEAN 基线成功率 | 无故障下的通过率 |
| FAULTED 传播率 | 异常冲出图外的比例（越低说明降级越优雅） |
| 优雅降级率 | 注入后答案仍可用的比例（LLM Judge ≥ 3 分） |
| MITIGATED 恢复率 | 注入 + 重试后恢复正常工作的比例（**硬故障口径**：软故障如空检索不抛异常、无重试语义，不计入分母，分层明细见 summary 的 `recovery_breakdown`） |
| 恢复延迟开销 | 注入/恢复引入的额外耗时 |
| 降级质量分差 | CLEAN vs FAULTED 的 LLM Judge 分数差 |

报告同时自动高亮捕获到的可靠性缺陷（如"空检索直接崩溃""偶发失败路径"）。

## 真实验证

已对两个异构 Agent 目标完成端到端故障注入实验（累计 69 组真 LLM runs），覆盖 venv-spawn 与 HTTP 双通道：

**目标 1：随食出发烹饪 Agent**（LangGraph + DashScope qwen3.8-flash，venv-spawn 模式）

- **42-run 全量实验**（3 类故障 × 8 cases × CLEAN/FAULTED/MITIGATED）：注入命中率 92.9%、CLEAN 基线 100%、FAULTED 传播率 0%、优雅降级 78.6%，**捕获 2 个开发者未知的真实可靠性缺陷**（长尾查询空检索时优雅降级失效、购物清单链路偶发失败）
- **修复后 18-run 回归**：优雅降级 67%→100%、失败答复 5→0、LLM Judge 质量分 3.82→4.91、硬故障恢复率 100%——「实验 → 修复 → 回归」完整闭环
- 设计与数据见 [`docs/experiment_matrix_suishichufa.md`](docs/experiment_matrix_suishichufa.md)

**目标 2：LangChain4j 官方 spring-boot-example**（Java 21 + Spring Boot，HTTP 模式）

- **9-run 端到端实验**：注入命中率 100%、恢复率 100%、恢复延迟开销 mean 504ms，语言无关评测链路打通
- 有价值的发现：LangChain4j 的 OpenAI 客户端内置 429 自动重试，故障在模型客户端层即被吸收——与目标 1 的业务层重试是两种不同的恢复路径，说明 HTTP 模式的注入结果需按被测框架分层解读
- 见 [`examples/java_target/README.md`](examples/java_target/README.md)

## 架构

```
├─ packages/
│  ├─ core/       故障注入引擎、断言评分、LLM Judge、回归对比、录制/回放
│  ├─ runner/     agentlab-runner：零依赖 subprocess runner + spawn 协议 client
│  ├─ adapters/   LangGraph 适配器（import 模式）
│  └─ cli/        agentlab 命令行：local run/init/report（单机）+ 平台模式命令
├─ apps/
│  ├─ api/        FastAPI 控制面（实验/测试集/报告管理）
│  ├─ worker/     Celery 执行器（import / spawn 双模式，支持平台化编排）
│  └─ web/        Next.js 中文控制台
```

**spawn 模式工作原理**：worker/CLI 不 import 目标项目，而是 spawn 目标 venv 的 `python -m agentlab_runner`（经 PYTHONPATH 注入，零依赖 shim），runner 在目标进程内加载 graph factory、装故障 patch、跑一次 `astream`，结果以 marker JSON blob 从 stdout 回传。目标项目与 AgentLab 的依赖池完全隔离。

## 平台模式（可选）

单机模式之外，还有完整平台链路：Postgres + Redis + FastAPI API + Celery worker + Next.js 控制台，支持实验编排、版本回归对比、质量门禁、Checkpoint Replay/Fork（仅 import 模式）。

```bash
docker compose up -d     # 起 PG + Redis
uv run uvicorn app.main:app --port 8000   # apps/api
uv run celery -A agentlab_worker.tasks worker   # apps/worker
```

## 已知边界

- Python LangGraph agent 走 spawn 模式；任意语言的 HTTP agent 走 HTTP 模式（模型层故障，工具层不可观测）。
- spawn 模式下 Checkpoint Replay/Fork 与录制回放不可用（子进程无法回传 checkpoint_id）——这两个能力目前仅在 import 模式有效。
- `node` 维度的故障定位在 spawn 模式不可观测；retrieval 层故障要求目标使用 `BaseRetriever`。

## 开发

```bash
uv sync
uv run python -m pytest packages/core/tests apps/worker/tests packages/cli/tests -q
```

当前 145 个测试全部通过。Python ≥ 3.11。

## License

[MIT](LICENSE)
