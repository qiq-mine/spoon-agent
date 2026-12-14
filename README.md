# spoon-agent

面向企业团队的共享 Agent 平台。人和 Agent 在同一个团队工作区里协作。

界面按 LobeHub 的风格用 LobeUI 自己写，不搬 LobeHub 源码。控制面用 Go 编写。对话和执行交给独立部署的 nano-harness。本仓库不包含 nano-harness 的源码。

旧工作台保留在 [`prototype`](https://github.com/qiq-mine/spoon-agent/tree/prototype) 分支，并已冻结。除非负责人之后明确解冻，否则不在该分支继续打磨，也不把旧的 `web/` 迁回 `main`。

## 方案和计划

- 方案：[docs/superpowers/specs/2026-12-05-team-agent-design.md](docs/superpowers/specs/2026-12-05-team-agent-design.md)
- 第一波计划：[docs/superpowers/plans/2026-12-05-team-agent.md](docs/superpowers/plans/2026-12-05-team-agent.md)

方案和计划是 PR-1 及之后的编码依据。验收看界面上能点完的路径。只交脚手架，或只证明侧栏能收起，不算完成。

## 本地启动

需要 Go 1.23 或以上、Node.js 22 和 pnpm 10。

在仓库根目录执行：

```bash
make dev
```

这会同时启动 Go 服务和前端。浏览器打开 <http://127.0.0.1:5173>。这一版不拦截壳内路由，未登录也能打开下面这些页面：

- <http://127.0.0.1:5173/login>
- <http://127.0.0.1:5173/conversations>
- <http://127.0.0.1:5173/agents>
- <http://127.0.0.1:5173/agents/detail>
- <http://127.0.0.1:5173/workspace>
- <http://127.0.0.1:5173/settings>
- <http://127.0.0.1:5173/more/discover>

`GET http://127.0.0.1:8080/healthz` 返回 200，正文是 `{"status":"ok"}`。

也可以用 Compose 启动同样的两个进程（这一版不包含数据库）：

```bash
docker compose -f deploy/compose.yml up
```

个人开发流程说明仍在 [docs/dev-pipeline.md](docs/dev-pipeline.md)，它不再是本仓库的产品目标。
