# 团队 Agent 实施计划

> 本计划是验收清单，不是开工许可。负责人验收方案和本计划之前，不要写实现代码。执行须等负责人明确说可以开始。

**目标：** 在 `qiq-mine/spoon-agent` 上做出第一波可见产品：按 LobeHub 风格排好的系统壳，LobeUI 里一次能停下的对话，加上可发布的共享 Agent。

**方案：** [2026-12-05-team-agent-design.md](../specs/2026-12-05-team-agent-design.md)

本文按可单独合并的 PR 拆开。每个 PR 必须同时勾上单元、实机、性能三格，才算验证通过。只看测试全绿不算通过。会改变交互的 PR，合并前要等负责人看过界面。

## 这次会改什么

`main` 现在是重写基线，只有许可证、README 和 `docs/dev-pipeline.md`。本次先提交方案和本计划，并改掉 README 里已经过时的产品定位。实现从方案被验收之后开始，按下面的顺序往 `main` 上叠 PR。

旧实现继续留在 `prototype` 分支，本计划不从那里恢复功能。

## PR 落地顺序和依赖

```
main
 └── PR-0  docs（本批文档，无实现代码）
      └── 验收通过后，从当时的 main 切开：
           └── PR-1  scaffold         ← 负责人看界面后再合并
                └── PR-2  auth
                     └── PR-3  chat-gateway    ← 负责人看界面后再合并
                          └── PR-4  workspace-share ← 负责人看界面后再合并
```

PR-1 到 PR-4 串行，都从已合并的前一个 PR 往前做，不互相平行切分支。PR-5 及以后不在本计划的执行范围。

本批文档合并后，把实际 PR 编号补到本节。在此之前用 PR-0 到 PR-4 指代。

会改变交互、合并前必须负责人过目的 PR：PR-1、PR-3、PR-4。

## PR-0：方案与计划入仓

- [ ] 依赖：无，基于当前 `main`。
- [ ] 改动的文件：
  - `docs/superpowers/specs/2026-12-05-team-agent-design.md`（新建）
  - `docs/superpowers/plans/2026-12-05-team-agent.md`（新建，本文件）
  - `README.md`（改产品定位，链到方案和本计划）
  - `docs/dev-pipeline.md`（文首注明它不再是产品目标，只保留个人开发流程说明）
- [ ] 这一次做的事：把已对齐的方案和第一波计划写进仓库，不添加应用代码。
- [ ] 能看到的结果：打开方案和本计划，能独立验收。README 不再把本仓库写成开发流水线工作台。

验证：

- [ ] 单元：不适用。本 PR 没有可执行代码。
- [ ] 实机：在 GitHub 上打开上述四个文件，核对方案里的分层、界面做法、类型、第一波验收路径，与本计划的 PR 顺序一致，且没有实现代码混入，也没有 LobeHub 源码混入。
- [ ] 性能：不适用。本 PR 不改变运行时。未测项保持未证明。

## PR-1：仓库脚手架

- [ ] 依赖：PR-0 已合并，并且方案已通过验收。
- [ ] 改动的文件：
  - `apps/server/go.mod`、`apps/server/cmd/server/main.go`、`apps/server/internal/http/health.go`
  - `apps/web/package.json`、`apps/web/vite.config.ts`、`apps/web/src/main.tsx`
  - `apps/web/src/` 下的主框架、侧栏路由，以及对话、助手资料、工作区、设置、发现、知识库、记忆等页面入口
  - `deploy/compose.yml`、`.github/workflows/ci.yml`、根目录 `Makefile` 或同等入口、`.gitignore`
- [ ] 这一次做的事：建立 monorepo 布局。Go 服务只提供 `GET /healthz`。前端用 `@lobehub/ui/dashboard` 的 `ConsoleShell` 和 `ConsoleNav` 搭出按 LobeHub 风格排好的主框架：可收起侧栏，对话、工作区、设置可进入，发现、知识库、记忆等入口点进去是空状态。空状态写「第一波未开放」，不放假数据，不放点了没反应的按钮。不接聊天，不引入 antd（包括间接依赖），不拷贝 LobeHub 源码。CI 能构建前后端，不依赖 nano-harness。
- [ ] 能看到的结果：本地按文档启动后，浏览器打开前端能看到可收起侧栏和系统页面壳，主要入口都能点进去，且 `GET /healthz` 返回 200。

验证：

- [ ] 单元：`go test ./...` 覆盖 health 处理函数，返回 200 和固定 JSON 体。CI 里加一步依赖检查，前端依赖树里出现 `antd` 就失败（如 `pnpm why antd` 或 `npm ls antd` 结果非空即失败）。
- [ ] 实机：按 README 或 `deploy/compose.yml` 启动后，用浏览器打开前端，截到带侧栏的 LobeUI 壳，并点开至少一个后续页的空状态，确认上面写着「第一波未开放」；`curl -sf http://127.0.0.1:<port>/healthz` 退出码为 0。PR 描述里写明 `@lobehub/ui` 的实际版本和引入路径。
- [ ] 性能：在合并前的 `main` 上没有服务，基线记为「无进程」。探针是连续 100 次 `GET /healthz` 的 p95 延迟。失败线：p95 大于 20ms（本机 loopback）。先在实现分支上测，并记下命令和数字。

本 PR 改变交互，合并前要负责人看过上述实机路径。

## PR-2：登录会话

- [ ] 依赖：PR-1 已合并。
- [ ] 改动的文件：
  - `apps/server/internal/user/`、`apps/server/internal/auth/`、`apps/server/internal/http/` 下的路由和中间件
  - `apps/server/migrations/` 中用户表和会话表
  - `apps/web/src/` 下登录页和会话保持
  - `deploy/compose.yml` 中增加 Postgres
  - `.github/workflows/ci.yml` 中增加 Postgres service 容器，跑迁移和需要数据库的测试
- [ ] 这一次做的事：邮箱加密码登录。只有库里还没有用户时开放注册，第一个用户注册后，注册接口返回 403，注册页提示已关闭。登录后写入服务端会话，浏览器只带 httpOnly cookie。登录页按 LobeHub 风格写，登录后进入已有的系统壳。未登录访问 `/api` 下的受保护路由返回 401。密码用 argon2id 哈希。cookie 设 `HttpOnly`、`SameSite=Lax`，写接口校验 `Origin`。不做 SSO，不做 MFA。
- [ ] 能看到的结果：第一个邮箱注册并登录成功，刷新页面仍保持登录并留在系统壳里；再打开注册页提示已关闭；退出后受保护接口返回 401。

验证：

- [ ] 单元：密码校验、错误密码拒绝、会话过期、未带 cookie 的请求返回 401、已有用户后注册返回 403、写接口收到外站 `Origin` 时拒绝、库里存的是 argon2id 哈希而不是明文，都有测试。
- [ ] 实机：在浏览器里完成注册或登录、刷新保登、退出。用第二个浏览器或无痕窗口证明没有 cookie 时进不了受保护页。
- [ ] 性能：基线是 PR-1 的 `/healthz` p95。探针是登录成功后 `GET /api/me` 的 p95。失败线：本机 p95 大于 50ms。先测 PR-1 的 health 数字，再测本 PR 的 `/api/me`。

## PR-3：对话网关

- [ ] 依赖：PR-2 已合并，并且方案里「PR-3 开工前要确认的事」三点已有结论、已补进方案。取消方式和传参方式以那里的结论为准。
- [ ] 改动的文件：
  - `apps/server/internal/chat/`、`apps/server/internal/harness/`、`apps/server/internal/conversation/`
  - `apps/server/internal/agent/` 中种子 Agent 的配置（本 PR 不入库，PR-4 再落库）
  - `apps/server/migrations/` 中 `conversations`、`messages` 两张表
  - `apps/web/src/` 下已有对话页，接入 `ChatList`、`ChatInputArea`、停止按钮和对话列表
  - `deploy/compose.yml` 中用单独的 profile 增加 nano-harness 进程和 `NANO_HARNESS_BASE_URL`。不开这个 profile 时，其余服务照常启动。CI 不开它，只用假下游。
- [ ] 这一次做的事：已登录用户在已有系统壳的对话页里向种子 Agent 发消息。Go 服务按方案「权限门槛」里 PR-3 的部分检查（已登录、Agent 存在），把用户消息存入 `messages`，带上该对话的完整历史转到 nano-harness 的 OpenAI 兼容流式接口，并把 chunk 写回浏览器，每个 chunk 都 flush。助手回复边收边存，结束时记 `done`，出错记 `failed`。用户点停止或断开连接时，Go 按开工前确认的办法取消下游，半截回复保留并记 `stopped`。前端不直连 nano-harness。对话列表只列出当前用户自己的对话。
- [ ] 能看到的结果：在 LobeUI 风格的聊天界面发出一条消息，看到流式回复，点停止后回复不再增加，nano-harness 侧也不再继续跑这次任务。刷新页面后对话仍在列表里，半截回复带「已停止」标记。接着发下一条，回复能接上前文。

验证：

- [ ] 单元：已登录且 Agent 存在时转发，未登录或 Agent 不存在时拒绝。用假的下游流证明 chunk 被原样写回。取消请求时，测试夹具能观察到下游 context 被取消（如果开工前确认要显式取消，还要观察到那次调用）。停止后半截回复以 `stopped` 存下。发给下游的请求带上完整历史。对话列表不含其他用户的对话。
- [ ] 实机：对着真实运行的 nano-harness 发一条短消息，看到流式字逐段出现。生成过程中点停止，界面停止更新。再检查 nano-harness 或 Go 服务日志，确认下游请求已取消，而不是只关了浏览器连接。刷新后确认对话和「已停止」标记还在，再发一条确认能接上前文。
- [ ] 性能：先在假下游（立即输出固定 chunk）上测。探针是点击发送到第一个 chunk 到达浏览器的时间，以及点击停止到下游取消被观察到的时间。失败线：假下游时首 chunk 大于 500ms，停止到取消大于 2s。对真实模型的首字延迟只记录，不作为本 PR 的失败线，因为那受模型供应商影响。

本 PR 改变交互，合并前要负责人看过上述实机路径。

## PR-4：工作区与共享 Agent

- [ ] 依赖：PR-3 已合并。
- [ ] 改动的文件：
  - `apps/server/internal/workspace/`、`apps/server/internal/agent/`、`apps/server/internal/harness/` 中 `HarnessDir` 分配
  - `apps/server/migrations/` 中工作区、成员、Agent、发布状态、`AgentAccess`、`HarnessDir` 相关表，以及给 `conversations` 补上工作区和 Agent 外键
  - `apps/server/internal/auth/` 中第一个用户注册时创建默认工作区和种子 Agent
  - `apps/web/src/` 下工作区首页、发布动作、共享标记，以及工作区设置（通用、成员）和个人设置（资料）
- [ ] 这一次做的事：引入 `Workspace`、`Membership`、可发布的 `Agent`。第一个用户注册时创建默认工作区和种子 Agent，该用户是 `owner` 和种子 Agent 的创建者。PR-2 时已注册的第一个用户由迁移补上。PR-3 留下的对话迁到种子 Agent 名下。`owner` 在「成员」里用邮箱和初始密码添加成员、改角色、移除成员，工作区至少保留一个 `owner`。「通用」里能改工作区名称。个人设置里能改自己的显示名。创建者把种子 Agent 发布到工作区，第二个成员能看到同一个 Agent 和共享标记，然后用它打开自己的 `Conversation`。转发前按方案「权限门槛」检查全部四条。`HarnessDir` 按「Agent + 用户」分配。对话记录按成员隔离。
- [ ] 能看到的结果：A 注册后在「成员」里添加 B。A 发布种子 Agent。B 登录后在列表里看到同一个 Agent 和共享标记，并能完成一次自己的对话。B 看不到 A 的对话内容。A 把 B 改成 `viewer` 后，B 再发消息被拒绝。A 能在「通用」里改工作区名称，B 能在个人设置里改自己的显示名。

验证：

- [ ] 单元：发布、成员可见、未发布对普通成员不可见、权限门槛四条各自的拒绝情况、对话按用户隔离、同一 Agent 的两个用户拿到不同的 `HarnessDir`、添加和移除成员、改角色、不能移除或降级最后一个 `owner`、第一个用户注册时生成工作区和种子 Agent、通用和个人资料的更新，都有测试。
- [ ] 实机：用两个浏览器会话走完上面的可见路径，确认 B 的对话列表里没有 A 的消息，以及 B 被改成 `viewer` 后发不出消息。
- [ ] 性能：探针是共享 Agent 的一次发消息首 chunk 时间（假下游）。失败线：首 chunk 大于 500ms。同时重测 PR-3 的假下游首 chunk 作参考：只有比 PR-3 多出 10ms 以上、并且多出 20% 以上时，才算回退，要在 PR 里说明原因。假下游的数字只有几毫秒，单看百分比会被噪声误判。

本 PR 改变交互，合并前要负责人看过上述实机路径。

## 本计划不包含的后续 PR

这些项在方案里已有方向，需要单独开计划后再做。

- 按 `view` / `use` / `edit` 区分共享 Agent 的权限，并补齐更细的工作区角色管理。
- 新建和编辑 Agent 的界面。
- 开放注册和邀请链接。
- 把发现、知识库、记忆、用量、审计等空状态做成功能。
- 频道里 @ Agent 派活，并在话题中跟进。
- SSO、审计日志、用量、多团队强隔离。
- LobeUI 上的 HITL 审批卡。
- 浏览器侧改用本仓库自己的流式事件格式，把工具事件传到前端。
- 共享 Agent 是否共用一份记忆。

## 提交约定

提交作者使用 `qiq-mine <qiuweibine@163.com>`，不要写成助手或 Cursor 机器人。不要把 nano-harness 或 LobeHub 的源码提交到本仓库。不要合并任何 PR，除非负责人明确要求合并。

## 仍未证明的事项

- 真实模型供应商的首字延迟和稳定性。PR-3 只把假下游的延迟当作失败线。
- 多个 nano-harness 副本下的取消和 HITL。第一波只有一个内核进程。
- nano-harness 在断开后是否马上停止，尤其是工具调用进行中时。PR-3 开工前确认后更新本条。
- 共享记忆、频道点名、SSO 和审计，以及发现、知识库、记忆等空状态背后的功能。它们不在本计划里，故未证明。
