# spoon-agent

把日常开发协同编排成一条可见、可过关的固定流水线。

旧的实现已经完整保留在 [`prototype`](https://github.com/qiq-mine/spoon-agent/tree/prototype) 分支，`main` 从这里重新开始。方案见 [docs/dev-pipeline.md](docs/dev-pipeline.md)。

## 流水线

1. Gemini 4 写出书面方案
2. Cursor 评审方案
3. 负责人确认后，由 Cursor 按方案实现（交付分支和 diff）
4. Claude Code 评审代码
5. Qoder CLI 以非交互模式执行 CI/CD，以命令输出为准

每一站都要留下能打开的产物，关卡未通过就不能进入下一站。工作台使用 LobeUI 的 `ChatList` 和 `ChatInputArea`。验收看工作台上能点到的行为，而不是测试是否全绿。

## 当前状态

`main` 只保留许可证、本说明和方案文档，实现尚未开始。方案经 Cursor 评审、并由负责人确认后，再由 Cursor 按方案开发。
