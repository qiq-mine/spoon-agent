# spoon-agent

以 `nano-harness` 为执行内核的通用 **SuperAgent 编排框架**，面向长耗时复杂任务（首期聚焦：**通用深度研究与报告交付**、**代码研发工程代理**）。

## 核心定位

- **编排层（`spoon-agent`）**：负责目标拆解（Planner）、DAG 并行/依赖调度（Scheduler）、结果验收（Verifier）、状态持久化与对外服务接口（Gateway / SSE）。
- **执行层（`nano-harness`）**：作为独立依赖引入，承担单次/单步骤的模型调用、工具循环、Skill/MCP 加载、长期记忆与 `docker_sandbox` 隔离执行。

## 技术选型基线

- **部署形态**：首期单机本地服务（SQLite 持久化 + 进程内异步调度 + FastAPI SSE），状态与队列接口抽象后可平滑演进至 Postgres + Redis 集群。
- **前端界面**：`web/` 采用 **LobeUI**（`@lobehub/ui` + `antd` + React），通过 SSE 订阅任务事件流、展示 DAG 计划与 Artifacts 产物。
- **默认沙箱**：`docker_sandbox`（隔离文件系统与命令执行）。
- **首期核心角色（`WorkerProfile`）**：
  - 深度研究：`researcher`、`writer`
  - 代码工程：`coder`、`verifier`

## 快速开始

```bash
pip install -e ".[dev]"
pytest
spoon-agent serve --help
```

### 当前默认入口的实际行为

`spoon-agent serve` 启动的网关**按单步线性方式执行每个任务**（`LinearTaskRunner`）。

本包不附带 LLM planner 后端，`LLMPlanner` 需要调用方注入实现了 `complete(prompt) -> str` 的客户端。因此 DAG 并行调度与任务级验收只有在嵌入方通过 `create_app(planner=..., verifier=...)` 注入时才会生效；只有 planner 而没有 verifier、或只有 verifier 而没有 planner，验收都不会执行。

`GET /health` 返回该进程真实生效的能力，客户端与评测脚本必须据此判断，而不是把任务终态当作「已通过验收」：

```json
{"status": "ok", "version": "0.1.0", "execution_mode": "linear", "task_verification": false}
```

`tests/evals/run_evals.py` 的代码套件会先探测 `/health`；当 `execution_mode` 不是 `dag` 或 `task_verification` 为 false 时，用例直接判失败并写明原因，不会出现「完成了所以算通过」的假阳性。

架构设计详见 [docs/architecture.md](docs/architecture.md)，开发实施计划详见 [docs/implementation-plan.md](docs/implementation-plan.md)。
