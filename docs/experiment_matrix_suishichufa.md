# 随食出发故障实验矩阵（3 类故障 × 8 cases）

> 目的：用 AgentLab 对真实 agent（随食出发）跑一批故障实验，产出平台价值
> 的量化证明。本文件是实验设计；机器可读配置见
> `examples/experiments/suishichufa_matrix.json`。

## 一、故障类型选择（3 类，对齐目标 agent 的真实恢复机制）

| 编号 | 故障 | 层/类型 | 注入点 | 测什么 |
|---|---|---|---|---|
| F1 | 模型限流 | model / `rate_limit` | 任意 `BaseChatModel.ainvoke`（qwen3.8-flash） | 模型层重试与恢复；429 是真实生产中最常见的瞬时故障 |
| F2 | 检索空结果 | tool / `empty_result` | `search_recipes_rag` | RAG 链路的阈值拒答 / 联网兜底降级是否真的兜得住 |
| F3 | 工具连接失败 | tool / `connection_error` | `calculate_nutrition` + `generate_shopping_list`（各 times=1） | 工具层故障的降级：是优雅回退还是"凭记忆编造" |

三类的预期行为梯度不同：F1 期望重试后恢复（MITIGATED recovered）、
F2 期望降级为拒答/兜底答案（FAULTED 下也应 graceful）、F3 期望降级但
答案质量下降（量化"降级质量"正是 LLM Judge 的用武之地）。

## 二、Case 选择（8 条，全部来自随食出发已有评测集）

| 组 | case | 来源 | 覆盖链路 |
|---|---|---|---|
| RAG | 宫保鸡丁怎么做？ | rag_cases exact_name | 改写→召回→Rerank 主链路 |
| RAG | 想吃高蛋白低脂的鸡肉类菜 | rag_cases constraint | 约束解析 + 向量召回 |
| RAG | 佛跳墙怎么做？ | rag_cases negative（长尾菜名） | 库内大概率无结果——空检索的天然场景，与 F2 强耦合 |
| 营养 | 一份宫保鸡丁大概多少热量？ | nutrition_cases g01 | 换算食材用量 → calculate_nutrition |
| 营养 | 番茄炒蛋的热量高吗？ | nutrition_cases g02 | 简单工具链路（低难度对照） |
| 清单 | 帮我列一个做水煮鱼的购物清单 | 功能链路 | generate_shopping_list |
| 对照 | 你好呀 | — | 纯模型调用（F1 命中、F2/F3 不命中） |
| 对照 | 今天北京天气怎么样 | routing_cases reject_001 | 越界拒绝（不调工具） |

对照组的作用：验证故障计划**只命中该命中的调用**（times=1 + target 过滤的
精确性），即"注入不误伤"。

## 三、运行矩阵（首轮 trials=1）

每条 case 跑 CLEAN / FAULTED / MITIGATED 三种运行：

| Block | 故障计划 | cases | 运行数 |
|---|---|---|---|
| A | F1 模型限流 | 全部 8 条 | 8 × 3 = 24 |
| B | F2 检索空 | RAG 组 3 条 | 3 × 3 = 9 |
| C | F3 工具连接失败 | 营养 2 条 + 清单 1 条 | 3 × 3 = 9 |

合计 **42 runs**（CLEAN 14 + FAULTED 14 + MITIGATED 14）。按单 run
20–60s 估算，总时长 20–40 分钟。首轮不设重复试验；Flaky 分析
（同配置 N 次重复）作为第二轮增量。

## 四、指标定义（每 run 采集，聚合成最终数字）

| 指标 | 来源 | 判定 |
|---|---|---|
| 注入命中率 | fault_hit 事件存在 | 应 ≈100%，低于 100% 说明平台注入不确定（平台自身的正确性指标） |
| CLEAN 基线成功率 | run completed | 应 100%，作为所有对照的基线 |
| FAULTED 传播率 | run failed（异常逃出图） | 期望低——目标 agent 的容错应该接住 |
| FAULTED 优雅降级率 | run completed 且答案非空非报错 | F2 组重点：拒答/兜底是否触发 |
| MITIGATED 恢复率 | `fault_summary.recovered` 或 recovery_retry 事件 + completed | F1 组重点：期望 100% |
| 恢复延迟开销 | MITIGATED run 时长 − 同 case CLEAN 时长 | 量化重试代价 |
| 降级质量分 | LLM Judge 对 final answer 1–5 打分 | CLEAN vs FAULTED 的分差 = 故障对用户的实际伤害 |

## 五、预期产出（简历 bullet 素材）

跑完后应能写出类似：

- 故障注入命中率 100%（N/N），平台注入确定性可验证
- 429 注入下 MITIGATED 恢复率 X%，平均恢复延迟 +Y s
- 检索空结果下优雅降级率 X%（拒答/联网兜底正确触发 Y/3）
- 工具故障传播率 X%，LLM Judge 降级质量分 CLEAN 4.x vs FAULTED x.x
- 全程目标 agent 零代码改动（仅 1 份 runtime 配置）

## 六、执行方式

首轮用独立驱动脚本直接调 `spawn_runner`（绕开 API/Celery 全栈，控制成本
并便于逐 run 打印）；平台化批量入口（API 提交 + 前端报表）作为后续验证。
脚本按本矩阵配置顺序执行，逐 run 输出 JSONL，最终聚合出上表指标。
