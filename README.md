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
```

架构设计详见 [docs/architecture.md](docs/architecture.md)，开发实施计划详见 [docs/implementation-plan.md](docs/implementation-plan.md)。
