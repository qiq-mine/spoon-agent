# 团队 Agent 设计

本文是 spoon-agent 产品方向调整后的方案，供负责人验收。验收通过前不要写实现代码。

## 要做成什么

spoon-agent 做成面向企业团队的共享 Agent 平台。人和 Agent 在同一个团队工作区里协作。第一刀先做到两件事：用 LobeUI 完成一次能停下的对话，再把已有智能体发布成共享 Agent，成员用的是同一个。

这不是再做一个 coding agent，也不再把本仓库当成开发流水线工作台。个人开发流程仍可参考 `docs/dev-pipeline.md`，它不再是产品目标。

对照对象是 LobeHub 的团队工作区：共享 Agent、在协作入口里点名派活。本项目不 fork、不拷贝 `lobehub/lobehub` 的源码。LobeHub Community License 允许不改源码就拿来使用，但基于它开发并分发衍生作品需要商业许可。spoon-agent 是公开的 Apache-2.0 仓库，不能把 LobeHub 页面源码搬进来。界面按 LobeHub 的风格，用官方 LobeUI 自己写。

## 不做什么

- 不把 AoWork 的代码搬进本仓库。只把它的领域划分当参考：登录、组织、权限、审计、共享 Agent 登记。
- 不在本仓库里改 AoWork 的 antd 后台。
- 不用 Rust 重写 nano-harness，也不把 nano-harness 的源码 vendoring 进本仓库。spoon-agent 是公开的 Apache-2.0 仓库。nano-harness 未授予许可证，仅限内部使用，禁止再分发。运行时以独立进程部署，通过协议对接。
- 不把 `lobehub/lobehub` 的路由、页面或业务代码拷进本仓库。
- 第一波不做 SSO、MFA、审计日志、用量计费、对外多租户 SaaS、频道里 @ Agent 派活。这些在第一波验收通过后再单独立项。发现、知识库、记忆等页面第一波只做同款空状态，不做功能。

## 系统怎么分层

三个进程，职责分开。

1. `apps/web`：LobeUI 前端。主框架用 `ConsoleShell` 和 `ConsoleNav`，聊天列表用 `ChatList`，输入区用 `ChatInputArea`。浏览器只请求本仓库的 Go 服务，不直接请求 nano-harness，也不直接请求 AoWork。
2. `apps/server`：Go 控制面和网关。负责身份、团队工作区、成员、共享 Agent 登记、权限，以及把对话流转给 nano-harness。
3. nano-harness：已有的 Python 执行内核。对外使用它已有的 OpenAI 兼容流式协议。`call` / `stream` / `stream_events` 仍由它实现。

第一波只部署一个 nano-harness 进程。它的 HITL 恢复、取消和注册表是进程内存，多副本需要粘性会话。第一波不解决多副本。

## 界面怎么做

界面按 LobeHub 的信息架构和视觉风格来写，代码是本仓库自己的页面。

第一波要把主要系统页面做成能点进去的同款壳：可收起侧栏、对话、助手资料、工作区首页、工作区设置、个人设置。发现、知识库、记忆，以及设置里的用量、审计等入口可以点进去，先显示空状态。空状态里明确写「第一波未开放」，不放假数据，也不放能点但没有反应的按钮，免得被当成已经做好的功能。

功能只打通登录会话、能停止的对话、工作区与共享 Agent，以及设置里的通用、成员和个人资料。

## 核心类型

名称固定，后面的计划和代码沿用这些名字。

- `User`：登录用户。第一波用邮箱和密码。只有库里还没有用户时开放注册，第一个用户注册后关闭公开注册。其他用户由 `owner` 在工作区设置的「成员」里用邮箱和初始密码创建。标识为 `UserID`。
- `Workspace`：人的团队空间，不是 nano-harness 的文件工作目录。标识为 `WorkspaceID`。
- `Membership`：用户与工作区的关系。角色是 `owner`、`member`、`viewer`。`viewer` 只读，不能发起会消耗模型的对话。`owner` 在「成员」里能添加成员、改角色、移除成员。工作区至少保留一个 `owner`。第一个用户注册时，同时创建默认工作区，该用户是它的 `owner`。
- `Agent`：一个可发布的智能体配置。有所属工作区和创建者。未发布时只有创建者和该工作区的 `owner` 能看见。第一波不做新建和编辑 Agent 的界面，只有一个种子 Agent：归属默认工作区，创建者是第一个用户，初始未发布。
- `AgentAccess`：发布后，工作区成员对该 Agent 的默认权限，取值为 `view`、`use`、`edit`。默认 `use`。`view` 只能看配置，不能对话。`use` 可以对话，不能改配置。`edit` 可以改配置，不能转让所有权或改可见性。第一波建表并写入默认值 `use`，但不按取值区分行为，见下文「权限门槛」。
- `Conversation`：一次对话。第一波里，即使 Agent 已共享，对话记录也按成员隔离。成员共享的是 Agent 配置，不是彼此的聊天内容和记忆。是否改为同一份记忆，作为后续产品决策单独验收，不在第一波默认打开。对话记录存在 Go 服务的数据库里。OpenAI 兼容协议不保存状态，每次请求由 Go 带上该对话的完整历史。
- `Message`：对话里的一条消息，角色是 `user` 或 `assistant`。助手消息的状态是 `streaming`、`done`、`stopped`、`failed`。用户点停止或断开时，已经收到的半截回复保留，状态记为 `stopped`，下一轮请求照常把它带进历史。
- `Session`：浏览器登录会话，存在服务端，通过 httpOnly cookie 传递。

nano-harness 自己的 `workspace_dir` 是 Agent 运行时的文件目录。为避免两个词混用，文档和代码里把人的团队空间叫 `Workspace`，把内核文件目录叫 `HarnessDir`。

Go 服务按「Agent + 用户」分配并记录 `HarnessDir`。同一个成员和同一个 Agent 的多次对话共用一个目录。不同成员即使用同一个共享 Agent，目录也分开，不会通过文件看到对方的内容。前端不直接接触它。Agent 配置和 `HarnessDir` 怎样随请求传给 nano-harness，见下文「PR-3 开工前要确认的事」。

## 请求怎么走

登录之后，前端只打 Go 服务的 `/api`。

发一条聊天时：`apps/web` 把消息发给 `apps/server`。Go 服务先按下面的「权限门槛」检查，再把这条消息存库，连同该对话的历史一起转到 nano-harness 的 OpenAI 兼容流式接口，并把 chunk 原样写回浏览器。用户点击停止，或浏览器断开连接时，Go 服务必须取消这次对 nano-harness 的下游请求，而不能只关闭对本端的响应。Go 断开下游只能保证连接断了，内核会不会马上停，取决于 nano-harness 能否感知断开，见「PR-3 开工前要确认的事」。验收时要看到生成真正停下，而不是界面不再更新、内核还在跑。

共享一个 Agent 时：创建者在工作区里发布该 `Agent`。其他成员看到同一条 `Agent` 记录，并带有共享标记。成员各自打开自己的 `Conversation`。

### 权限门槛

第一波转发一条聊天之前，Go 只检查下面四条，全部满足才转发：

1. 已登录。
2. Agent 存在，且请求者是它所属工作区的成员。
3. 请求者在该工作区的角色不是 `viewer`。
4. Agent 已发布，或请求者是它的创建者。

`AgentAccess` 的 `view` / `use` / `edit` 区分不在第一波检查。PR-3 时还没有工作区，门槛只有「已登录」和「Agent 存在」。PR-4 补齐四条。

### PR-3 开工前要确认的事

下面三点在 PR-3 写代码之前，对着真实运行的 nano-harness 确认，结论补进本节，再开工。

1. 取消：Go 断开流式请求后，nano-harness 多久停止生成。纯文本生成和工具调用进行中两种情况分别看。如果它只在下一次写 chunk 时才发现断开，工具调用期间还会继续跑，就在它已有的接口里找显式取消的办法，由 Go 在断开时调用。找不到，就把第一波的验收改成「Go 在 2 秒内断开下游，内核在下一个 chunk 边界停下」，并写进「仍未证明」。
2. 传参：Agent 的 system prompt、模型、工具开关以及 `HarnessDir`，怎样随 OpenAI 兼容请求传给 nano-harness，例如映射到 `model` 字段、请求体扩展字段或请求头。这层映射只写在 Go 的 `harness` 包里。
3. 流式链路：Go 每写一个 chunk 就 flush，SSE 响应不走压缩中间件。Vite 开发代理按 SSE 配置，不缓冲，浏览器断开能传到 Go。

## 技术选择

- 语言：Go 1.23 或以上。模块路径 `github.com/qiq-mine/spoon-agent`。
- HTTP：标准库 `net/http` 与 `chi`。
- 数据：PostgreSQL 16，驱动 `pgx/v5`，查询用 `sqlc`，迁移用 `golang-migrate`。
- 前端：React 19，Vite，`@lobehub/ui` 的 6.x。具体版本在脚手架 PR 的锁文件里钉死。主框架从 `@lobehub/ui/dashboard` 引入，聊天组件从 `@lobehub/ui/chat` 引入。不引入 antd，包括间接依赖：脚手架 PR 要用锁文件证明依赖树里没有 `antd`。
- 本地编排：Docker Compose 启动 Postgres、Go 服务、前端开发服务。nano-harness 放在单独的 compose profile 里，只在本机实机验收时打开。它的镜像或安装来自内部来源，不写进本仓库的发布物。
- CI：本仓库是公开仓库，CI 拉不到内部的 nano-harness，只用假下游。需要数据库的测试在 CI 里用 Postgres service 容器。
- 登录安全：密码用 argon2id 哈希。会话 cookie 设 `HttpOnly`、`SameSite=Lax`，走 HTTPS 时加 `Secure`。所有写接口校验 `Origin` 头，不是本站来源就拒绝，用来防 CSRF。
- 配置：环境变量。Go 服务通过 `NANO_HARNESS_BASE_URL` 找到内核。不把第三方模型密钥写进前端。

选 Go 而不是 Rust，是为了在还要试方向时保持第一刀的速度。选 Go 而不是 TypeScript，是为了让控制面和界面分开。选 Go 而不是 Python，是为了避免再写成另一套 AoWork。这些选择只作用于 `apps/server`。

## 第一波怎样算做成

负责人能在界面上完成下面这条路径，才算第一波做成。测试全绿不够。

1. 打开应用能看到按 LobeHub 风格排好的侧栏和系统页面壳，主要入口都能点进去。
2. 第一个用户用邮箱和密码注册并登录。再打开注册页，提示已关闭注册。
3. 进入默认工作区。在工作区设置的「成员」里添加第二个成员并指定角色，在「通用」里改工作区名称；在个人设置里改自己的资料。
4. 在 LobeUI 的聊天列表和输入区里，向一个 Agent 发消息，看到流式回复。
5. 在生成过程中点停止，回复不再继续产生，下游内核也停下。
6. 把种子 Agent 发布为共享。第二个成员登录后能看到同一个 Agent 和共享标记，并能用它开启自己的对话，看不到第一个人的对话。

## 第一波之后

下面这些项已经有方向，但不进入第一波的实现计划。

- 按 `AgentAccess` 的 `view` / `use` / `edit` 区分行为，以及更细的工作区角色管理。第一波只做「权限门槛」那四条。
- 新建和编辑 Agent 的界面。第一波只有种子 Agent。
- 开放注册和邀请链接。第一波只有第一个用户能自己注册。
- 把发现、知识库、记忆、用量、审计等空状态做成功能。
- 频道里 @ Agent 派活，并在话题中跟进。这是更接近 LobeHub 的交互，单独做。
- SSO、组织级审计、用量、多团队强隔离、对外多租户。
- 把 HITL 审批卡接到 LobeUI。第一波只保证停止键有效。nano-harness 的 HITL 默认关闭，保持不变，直到单独做这一项。
- 把写回浏览器的流改成本仓库自己的事件格式。第一波原样转发 OpenAI 兼容 chunk，前端和这个格式绑在一起，`stream_events` 里的工具事件也没有传到前端。做 HITL 审批卡前先做这一项。
- 是否让共享 Agent 使用同一份记忆。

## 决策依据

- 不把整套 AoWork 接进仓库。复用的是领域模型，不是它的服务。
- 不在 AoWork 上改界面。负责人不打算继续在 antd 后台里做 UI。
- 控制面用 Go 新写，和 LobeUI 前端一起落在本仓库。
- 界面按 LobeHub 的风格用 LobeUI 自己写，不搬 LobeHub 源码。
- 执行内核继续用 nano-harness，通过协议对接。
