# spoon-agent 架构设计

## 1. 分层架构

1. **接入层 (`gateway/` / `cli/`)**：提供 REST + SSE 接口与本地 CLI，负责提交 `Task`、订阅统一 `Event` 流、处理 HITL 审批回调与产物下载。
2. **编排层 (`orchestrator/`)**：
   - `Planner`：将用户目标拆解为 `PlanGraph`（DAG），并在步骤失败或发现新信息时支持局部重规划（Re-plan）。
   - `Scheduler`：按依赖拓扑异步调度可并行的 `Step`，控制并发度、超时与重试预算。
   - `Verifier`：对关键步骤或最终产出执行独立校验（如测试执行、文件完整性与引用核查）。
3. **状态层 (`state/`)**：
   - 首期基于 SQLite (`aiosqlite`) 持久化 `Task`、`PlanGraph`、`Step`、`Artifact` 与 `Event`（支持断线游标重放与跨请求取消信号）。
   - 接口抽象为 `StateStore` / `EventBus`，后续可替换为 Postgres + Redis 集群实现。
4. **执行层 (`worker/`)**：
   - 封装 `nano-harness` 的 `HarnessAgent` 与 `HarnessAgentConfig`。
   - 按 `WorkerProfile` 注入 `model`、`skills`、`mcp_servers`、`SecurityPolicy` 与默认 `docker_sandbox` 后端。

## 2. 首期重点场景与 WorkerProfile

| 场景 | 角色 | 职责 | 关键能力 / 约束 |
|---|---|---|---|
| 通用深度研究与报告交付 | `researcher` | 多轮检索、网页抓取与证据收集 | 网页搜索、`browser_use`、`web_fetch`、只读或受限工作区 |
| 通用深度研究与报告交付 | `writer` | 综合证据、撰写结构化报告与图表产物 | 读写工作区产物、引用溯源 |
| 代码研发工程代理 | `coder` | 理解仓库、编码实现、运行构建与单测 | 强制 `docker_sandbox`、代码读写与 shell 执行 |
| 代码研发工程代理 | `verifier` | 独立运行测试与静态检查，核验交付物 | 强制 `docker_sandbox`、只读或独立校验指令 |
