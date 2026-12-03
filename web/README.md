# spoon-agent-web (LobeUI)

基于 `@lobehub/ui` + `antd` + React 构建的 `spoon-agent` SuperAgent 工作台前端，通过 FastAPI SSE 接口与后端编排引擎通信。

## 规划视图模块

- **会话与任务流**：复用 LobeUI `ChatList` / `ChatInputArea` / `Markdown` 渲染任务流与思维链。
- **PlanGraph 面板**：实时展示 DAG 步骤拓扑、当前执行 Worker（`researcher` / `writer` / `coder` / `verifier`）及耗时。
- **Artifacts 预览**：右侧抽屉预览研究报告、代码 diff 与生成产物。
- **HITL 审批交互**：高危操作或断点人工确认卡片。
