# spoon-agent-web (LobeUI)

基于 `@lobehub/ui` + `antd` + React + Vite 构建的 `spoon-agent` SuperAgent 工作台前端，通过 FastAPI REST + SSE 接口与后端编排引擎通信。

## 功能模块

- **会话与任务流**：左侧历史任务列表（状态徽标），中间对话流使用 LobeUI `Markdown` 渲染 Agent 输出，工具调用以折叠块展示，支持新建任务与中止任务。
- **PlanGraph 面板**：右侧抽屉实时展示 DAG 步骤树、各 Step 状态高亮与所属 Worker 角色（`researcher` / `writer` / `coder` / `verifier`）。
- **Artifacts 预览**：Markdown 报告渲染、代码文件语法预览与文件下载（后端带目录穿越防护）。
- **HITL 审批交互**：收到 `hitl.requested` 事件时在对话流内嵌审批卡片（允许 / 拒绝），调用 `/api/tasks/{id}/hitl` 恢复任务。
- **SSE 断线重连**：`TaskEventStream` 客户端记录 `lastSeq`，断线后携带 `after_seq` 自动重连，事件按 seq 去重。

## 开发与构建

```bash
npm install
npm run dev      # http://localhost:5173，/api 代理到 http://127.0.0.1:8080
npm run build    # tsc 类型检查 + vite 产物构建（dist/）
npm run preview  # 本地预览构建产物
npm test         # node 内置 test runner 跑 web/test/*.test.ts，无需额外依赖
```

后端启动方式（仓库根目录）：

```bash
spoon-agent serve --port 8080
# 或
PYTHONPATH=src python3 -m uvicorn --factory spoon_agent.gateway.app:create_app --port 8080
```
