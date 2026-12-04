# 工程约束

这些约束来自 #15。pre-commit 跑 `ruff check` 已由 #25 落地。下面三条用来判断流程有没有生效。

1. 宣称某功能可用之前，必须从 `spoon-agent serve` 的装配（`build_runtime` + `create_app`）跑通一次。默认路径到不了的功能视为未交付。`tests/integration/test_open_issues.py` 里的 `test_serve_runtime_plans_and_verifies` 守这条。
2. 可选依赖和它的使用代码同一批提交钉进 `pyproject.toml`，并有一个真正 import 它的测试。Postgres / Redis 各有一条连真服务的测试；没有 `SPOON_POSTGRES_DSN` 或 `SPOON_REDIS_URL` 时显式跳过并写明原因。内存替身不能代替这条。
3. 事件词表、产物路径边界、replan 额度各自只有一处定义，或有对账测试。不要写「production 会做 X」而不让 production 做 X。

另外：

- 取消、超时、关闭、重规划各自要有测试，而且要测执行中，不只测事先置好的标志。
- 终态事件只由真正把状态写成终态的那段代码发布。
- 等人（HITL）的时间不计入步骤执行超时。
- 通配 CORS 与无鉴权不得同时存在。来源由 `SPOON_CORS_ORIGINS` 列出，`*` 会被丢掉。
- 验收命令只在任务沙箱里执行。命令不存在是 `missing_tool`，不是测试失败，也不是静默通过。
