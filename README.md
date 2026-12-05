# spoon-agent

面向企业团队的共享 Agent 平台。人和 Agent 在同一个团队工作区里协作。

界面按 LobeHub 的风格用 LobeUI 自己写，不搬 LobeHub 源码。控制面用 Go 编写。对话和执行交给独立部署的 nano-harness。本仓库不包含 nano-harness 的源码。

旧的实现完整保留在 [`prototype`](https://github.com/qiq-mine/spoon-agent/tree/prototype) 分支。`main` 从重写基线重新开始。

## 方案和计划

- 方案：[docs/superpowers/specs/2026-12-05-team-agent-design.md](docs/superpowers/specs/2026-12-05-team-agent-design.md)
- 第一波计划：[docs/superpowers/plans/2026-12-05-team-agent.md](docs/superpowers/plans/2026-12-05-team-agent.md)

方案和计划经负责人验收后，再按计划中的 PR 顺序实现。验收看界面上能点到的行为。

个人开发流程说明仍在 [docs/dev-pipeline.md](docs/dev-pipeline.md)，它不再是本仓库的产品目标。
