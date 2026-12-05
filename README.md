# spoon-agent

面向企业团队的共享 Agent 平台。人和 Agent 在同一个团队工作区里协作。

界面按 LobeHub 的风格用 LobeUI 自己写，不搬 LobeHub 源码。控制面用 Go 编写。对话和执行交给独立部署的 nano-harness。本仓库不包含 nano-harness 的源码。

旧工作台保留在 [`prototype`](https://github.com/qiq-mine/spoon-agent/tree/prototype) 分支，并已冻结。除非负责人之后明确解冻，否则不在该分支继续打磨，也不把旧的 `web/` 迁回 `main`。

## 方案和计划

- 方案：[docs/superpowers/specs/2026-12-05-team-agent-design.md](docs/superpowers/specs/2026-12-05-team-agent-design.md)
- 第一波计划：[docs/superpowers/plans/2026-12-05-team-agent.md](docs/superpowers/plans/2026-12-05-team-agent.md)

方案和计划是 PR-1 及之后的编码依据。验收看界面上能点完的路径。只交脚手架，或只证明侧栏能收起，不算完成。

个人开发流程说明仍在 [docs/dev-pipeline.md](docs/dev-pipeline.md)，它不再是本仓库的产品目标。
