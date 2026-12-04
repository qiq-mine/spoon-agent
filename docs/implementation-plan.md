# spoon-agent 开发实施计划

> **目标**：基于已锁定的技术基线（Python 3.12 + FastAPI + SQLite + `nano-harness[docker]` + LobeUI），分阶段完成从最小可运行闭环到多场景、可评测的 SuperAgent 平台交付。

---

## 阶段总览

| 阶段 | 周期建议 | 核心交付 | 验收标准 |
|---|---|---|---|
| **Phase 0：本地执行闭环** | 第 1 周 | SQLite 状态层 + `HarnessWorkerAdapter` + 线性调度 + FastAPI SSE | 提交一个简单任务，能在 `docker` 沙箱中跑完 `nano-harness` 并通过 SSE 收到完整事件流 |
| **Phase 1：DAG 编排与双场景跑通** | 第 2–3 周 | `Planner` / `DAGScheduler` / `Verifier` + 深度研究 & 代码工程场景 | 多步骤并行/依赖调度跑通，支持失败重试与局部 Re-plan，支持跨请求 Cancel 与 HITL 挂起恢复 |
| **Phase 2：LobeUI 工作台联调** | 第 3–4 周 | `web/`（`@lobehub/ui`）完整界面 + Artifacts 预览 + HITL 审批卡片 | 浏览器中完成提问、实时看 DAG 进度树、审批高危操作、预览/下载报告与代码产物 |
| **Phase 3：可观测、评测与集群演进准备** | 第 5 周+ | Langfuse 全链路 Trace + 场景 Eval 基准 + Postgres/Redis 适配层 | 基准集自动化回归通过；`StateStore` / `EventBus` 可通过配置切换至集群后端 |

---

## Phase 0：本地执行闭环（打通后端主干）

### 0.1 状态与事件总线（`src/spoon_agent/state/sqlite.py`）
- 实现基于 `aiosqlite` 的 `SqliteStateStore`（实现 `StateStore` 协议）：
  - 建表：`tasks`、`plans`、`steps`、`artifacts`、`events`（含自增 `seq`）、`cancel_flags`。
  - 支持任务级工作区目录初始化（默认 `~/.spoon-agent/workspaces/<task_id>/`）。
- 实现进程内 `InMemoryEventBus` + SQLite 落盘双写：
  - `publish(event)` 先落库分配单调 `seq`，再广播给当前订阅者。
  - `subscribe(task_id, after_seq)` 先从 SQLite 回放历史事件，再无缝切换实时流（支持 SSE 断线重连）。

### 0.2 `nano-harness` Worker 适配（`src/spoon_agent/worker/harness_adapter.py`）
- 实现 `HarnessWorkerAdapter`（实现 `WorkerRunner` 协议）：
  - 将 `WorkerProfile` 映射为 `nano_harness.HarnessAgentConfig`（`name`、`workspace_dir`、`backend`，以及由 `ModelEndpoint` 生成的 `providers` / `default_model`）；`model`、`skills`、`mcp_servers`、`conversation_mode` 属于单次调用参数，映射到 `ChatRequest`。
  - 强制装配 `docker` 后端（支持配置降级开关仅限本地调试）。backend spec 由 `config.profiles.docker_backend_spec` 统一生成，并把 `task.workspace_dir` 以 rw 挂载到容器内**同一路径**：nano-harness 默认不挂载宿主工作区，不挂载则 worker 产物只存在于容器内，Artifacts 接口与验收命令都看不到。挂载边界仅限该任务工作区，不挂宿主根，不启用 `allow_host_root`。
  - 消费 `HarnessAgent.stream(request)` 的字典 chunk，将 `nano-harness` 原生事件（token、reasoning、tool_call_chunk、tool_result、usage、state_update、state_snapshot、custom）归一化为 `spoon_agent.models.Event`；`hitl_required` 交给 `HitlCoordinator`，凭 `resume_hitl(thread_id, [decision])` 续跑。
  - 监听 `StateStore.is_cancelled(task_id)`，触发时调用 `HarnessAgent.cancel(thread_id)` 中止当前执行（`thread_id` 为 `f"{task.id}:{step.id}"`）。

### 0.3 最小调度与 Gateway API（`src/spoon_agent/gateway/`）
- 实现 `POST /api/tasks`（创建任务并投递后台 `asyncio.Task`）。
- 实现 `GET /api/tasks/{task_id}`、`POST /api/tasks/{task_id}/cancel`。
- 实现 `GET /api/tasks/{task_id}/events`（SSE `text/event-stream`，支持 `Last-Event-ID` / `after_seq`）。
- **Phase 0 验收**：编写集成测试（基于 Fake LLM + mock/local sandbox），验证创建任务 → Worker 执行 → SSE 收到 `task.completed`。

---

## Phase 1：DAG 编排与首期双场景落地

### 1.1 Planner 与 DAG Scheduler（`src/spoon_agent/orchestrator/`）
- `LLMPlanner`（实现 `Planner` 协议）：
  - 根据 `task.goal` 与 `scenario` 生成结构化 `PlanGraph`（JSON Schema 校验 + `has_cycles()` 环检测）。
  - 针对失败步骤支持 `replan()`：保留已完成节点，替换/插入补救步骤。
- `DAGScheduler`：
  - 循环获取 `plan.ready_steps()`，使用 `asyncio.Semaphore` 控制并发度并行派发给 `WorkerRunner`。
  - 处理步骤超时（`step.timeout_seconds`）、重试（`max_retries`）与上下文传递（将上游完成步骤的 `result_summary` 与 `Artifact` 列表注入下游 Prompt）。

### 1.2 独立验收器 `Verifier`（`src/spoon_agent/orchestrator/verifier.py`）
- **代码研发场景**：自动在沙箱中执行 `pytest` / `ruff` / 指定验收命令，核验退出码而非轻信 Agent 自述。
- **深度研究场景**：校验报告 `Artifact` 是否落盘、关键章节是否完整、引用链接/来源是否可追溯。

### 1.3 HITL 挂起与恢复
- 当 `HarnessWorkerAdapter` 捕获 `nano-harness` 的 HITL 中断时：
  - 将挂起上下文（`step_id`、待审批工具及参数）写入 `StateStore`，任务状态置为 `waiting_hitl` 并推送 `hitl.requested` 事件。
  - 新增 `POST /api/tasks/{task_id}/hitl` 接收用户审批（`approve` / `reject` / `edit`），唤醒对应 Worker 恢复执行。

### 1.4 产物管理接口
- 实现 `GET /api/tasks/{task_id}/artifacts` 与 `GET /api/tasks/{task_id}/artifacts/{artifact_id}/content`（支持安全路径校验，防止目录穿越）。

---

## Phase 2：LobeUI 前端工作台建设（`web/`）

基于 `@lobehub/ui` + `antd` + React + Vite 实现单页工作台：

1. **基础布局与状态管理**
   - 左侧任务列表栏（历史任务、状态徽标、新建任务）。
   - 中间主交互区：复用 LobeUI `ChatList`、`ChatInputArea`、`Markdown` 渲染用户目标、Agent 思考流与工具调用折叠块。
   - 右侧上下文抽屉：Tab 1 **PlanGraph 执行树**（实时高亮各 Step 状态与所属 Worker 角色）；Tab 2 **Artifacts 产物预览**（Markdown 报告渲染、代码 diff / 文件下载）。
2. **SSE 客户端与交互**
   - 封装 `EventSource` / `fetch-event-source` 客户端，支持断线自动携带 `after_seq` 重连。
   - 实现 **HITL 审批卡片**：收到 `hitl.requested` 时在对话流内嵌确认按钮（允许 / 拒绝），调用 `/hitl` 接口继续任务。
   - 实现**任务中止按钮**：调用 `/cancel` 实时中断运行中任务。

---

## Phase 3：可观测性、评测基准与集群演进

1. **全链路观测**：打通 `nano-harness` 的 Langfuse Trace，按 `task_id` 聚合所有 `Step` 与 `Worker` 的 Token 消耗、耗时与成功率。
2. **评测集（`tests/evals/`）**：
   - 深度研究集：5–10 个典型调研命题（竞品分析、技术选型、行业简报），评估信息覆盖度与引用真实性。
   - 代码工程集：5–10 个典型仓库任务（修 Bug、加单测、小特性开发），以沙箱内测试通过率为硬指标。
3. **集群后端适配（按需开启）**：实现 `PostgresStateStore` 与 `RedisEventBus` / 任务队列，支持多 API 实例 + 多 Worker 容器水平扩展。
