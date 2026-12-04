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
pre-commit install   # 提交前自动跑 ruff check，见 .pre-commit-config.yaml
pytest
spoon-agent serve --help
```

### 当前默认入口的实际行为

`spoon-agent serve` 的执行形态由模型配置决定（`.env`，可用 `--env-file` 指定，或进程环境变量 `BASE_URL` / `API_KEY` / `MODEL_ID`；也可用带 `SPOON_MODEL_` 前缀的变量覆盖）：

- **已配置模型**：任务由 `LLMPlanner` 规划成 DAG，各步骤经 `HarnessWorkerAdapter` 在 docker 沙箱中执行，任务级验收由 `ScenarioVerifier` 调用 `SandboxCommandRunner`，在同一沙箱内运行 `SPOON_VERIFY_COMMANDS` 白名单命令（默认 `pytest -q`、`ruff check .`）。
- **未配置模型**：退化为单步线性执行（`LinearTaskRunner`），不规划、不验收。

默认沙箱镜像是 `python:3.12-slim`（`SPOON_SANDBOX_IMAGE` 可改）。这个镜像没有 pytest 和 ruff。`SPOON_SANDBOX_BOOTSTRAP_TOOLS` 默认开启时，验收会先在**沙箱内** `pip install pytest ruff`（容器需要网络）；安装失败记为 `missing_tool`，不会当成测试没通过，也不会退回宿主机 shell。不依赖网络时先构建带工具链的镜像：

```bash
docker build -t spoon-agent-sandbox:py312 -f docker/sandbox/Dockerfile .
SPOON_SANDBOX_IMAGE=spoon-agent-sandbox:py312 spoon-agent serve
```

同一 `ticket_key` 的追问走 `POST /api/tasks/by-ticket/{ticket_key}/followup`，复用原工作区。任务进入完成、失败、取消或等待人工时会写入 `brief.json`，`GET /api/briefs?since=&status=` 按窗口查询。外部事件先过 `POST /api/triggers` 的规则过滤（类型、权限、去重），再立项。CORS 默认只放行本机工作台来源，用 `SPOON_CORS_ORIGINS` 追加，不接受 `*`。

流程约束见 [docs/engineering-rules.md](docs/engineering-rules.md)。

`GET /health` 返回该进程真实生效的能力，客户端与评测脚本必须据此判断，而不是把任务终态当作「已通过验收」：

```json
{"status": "ok", "version": "0.1.0", "execution_mode": "dag", "task_verification": true}
```

只有 planner 而没有 verifier、或只有 verifier 而没有 planner，验收都不会执行，`/health` 也会如实报告 `execution_mode` 与 `task_verification`。

模型调用不自行实现 OpenAI 客户端：planner 走 nano-harness 的 `build_chat_model`（`HarnessLLMClient`），worker 侧由 `HarnessWorkerAdapter` 用同一个 endpoint 构造 `HarnessAgentConfig.providers`。

**追踪（可选）**：安装 `pip install -e ".[observability]"` 并设置 `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`（可选 `LANGFUSE_HOST`）后，事件总线会被 `TracedEventBus` 包装，按 `task_id` 聚合成一条 Langfuse trace（input 为任务目标，规划与验收阶段各成 span，worker token 汇总为步骤输出）。extra 钉在 `langfuse>=2,<3`：hook 用的是 2.x 的 `client.trace()` / `trace.span()`，3.x 换成 `start_observation` 后异常会被吞掉，表现为「有追踪但面板为空」。任务终态与网关关闭都会结束未完成的 span 并 flush。

`tests/evals/run_evals.py` 的代码套件会先探测 `/health`；当 `execution_mode` 不是 `dag` 或 `task_verification` 为 false 时，用例直接判失败并写明原因，不会出现「完成了所以算通过」的假阳性。

架构设计详见 [docs/architecture.md](docs/architecture.md)，开发实施计划详见 [docs/implementation-plan.md](docs/implementation-plan.md)。
