# Java agent 评测目标（开源项目 · 零业务逻辑改动）

用 AgentLab HTTP 模式评测**真实开源 Java Agent**，证明语言无关能力。

## 目标项目

- **langchain4j/langchain4j-examples · spring-boot-example**（官方示例，1.9k star）
- 技术栈：Java 21 / Spring Boot 3.5 / LangChain4j AiService + Tool Calling
- 拉取方式：`git clone --depth 1 --filter=blob:none --sparse ...` + `git sparse-checkout set spring-boot-example`

## 为评测做的最小改动（3 处，均非业务逻辑）

1. `EvalChatController.java` — 新增 `POST /chat`（`{"query"}`→`{"answer"}`）薄适配端点，委托给原 `Assistant`，不改 Agent 逻辑
2. `application-eval.properties` — 新建 profile：LLM `base-url` 指向 AgentLab 反代 `127.0.0.1:18901/v1`，模型 qwen-flash，key 从 `DASHSCOPE_API_KEY` 环境变量读
3. `pom.xml` — Spring Boot parent 3.4.2 → 3.5.0（上游版本错配：langchain4j 1.24.0-beta34 的 spring-restclient 依赖 3.5+ 的 `ClientHttpConnectorBuilder`，否则启动失败）

## 复现步骤

```bash
# 1. 构建 + 启动 Java agent（需 JAVA 21 / Maven）
source /path/to/.env   # 提供 DASHSCOPE_API_KEY
cd examples/java_target/langchain4j-spring-boot/spring-boot-example
./mvnw.cmd -DskipTests package
java -jar target/spring-boot-example-*.jar --spring.profiles.active=eval

# 2. 另开终端跑实验（反代由 CLI 自动起）
cd ../../../../   # 回 AgentLab 根目录
.venv/Scripts/python.exe -m agentlab_cli.main local run examples/experiments/matrix_java_agent.json
```

## 实验结果（2026-12-01，9 runs 真 LLM）

| 指标 | 结果 |
|---|---|
| 注入命中率 | 100%（6/6） |
| CLEAN 基线成功率 | 100%（3/3） |
| FAULTED 传播率 / 优雅降级率 | 0% / 100% |
| MITIGATED 恢复率 | 100%（3/3） |
| 恢复延迟开销 | mean 504ms / max 654ms |
| 降级质量差 | 0.0（judge 5.0 vs 5.0） |

**发现**：LangChain4j 的 OpenAI 客户端内置 429 自动重试，故障在模型客户端层被吸收——被测 Agent 业务层无感知。这是与随食出发（业务层重试）不同的恢复路径，也说明 HTTP 模式的注入必须按被测框架分层解读。
