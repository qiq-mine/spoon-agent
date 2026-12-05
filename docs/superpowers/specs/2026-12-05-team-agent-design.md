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

第一波要把主要系统页面做成能点进去的同款壳：可收起侧栏、对话、助手资料、工作区首页、工作区设置、个人设置。发现、知识库、记忆，以及设置里的用量、审计等入口可以点进去，先显示空状态。

功能只打通登录会话、能停止的对话、工作区与共享 Agent，以及设置里的通用、成员和个人资料。

## 核心类型

名称固定，后面的计划和代码沿用这些名字。

- `User`：登录用户。第一波用邮箱和密码。标识为 `UserID`。
- `Workspace`：人的团队空间，不是 nano-harness 的文件工作目录。标识为 `WorkspaceID`。
- `Membership`：用户与工作区的关系。角色是 `owner`、`member`、`viewer`。`viewer` 只读，不能发起会消耗模型的对话。
- `Agent`：一个可发布的智能体配置。有所属工作区和创建者。未发布时只有创建者和该工作区的 `owner` 能看见。
- `AgentAccess`：发布后，工作区成员对该 Agent 的默认权限，取值为 `view`、`use`、`edit`。默认 `use`。`view` 只能看配置，不能对话。`use` 可以对话，不能改配置。`edit` 可以改配置，不能转让所有权或改可见性。
- `Conversation`：一次对话。第一波里，即使 Agent 已共享，对话记录也按成员隔离。成员共享的是 Agent 配置，不是彼此的聊天内容和记忆。是否改为同一份记忆，作为后续产品决策单独验收，不在第一波默认打开。
- `Session`：浏览器登录会话，存在服务端，通过 httpOnly cookie 传递。

nano-harness 自己的 `workspace_dir` 仍是 Agent 的文件目录。Go 服务为每个 `Agent` 分配并记录这个目录，前端不直接接触它。为避免两个词混用，文档和代码里把人的团队空间叫 `Workspace`，把内核文件目录叫 `HarnessDir`。

## 请求怎么走

登录之后，前端只打 Go 服务的 `/api`。

发一条聊天时：`apps/web` 把消息发给 `apps/server`。Go 服务先检查会话、工作区成员身份、以及对该 Agent 的 `use` 或 `edit` 权限，再把请求转到 nano-harness 的 OpenAI 兼容流式接口，并把 chunk 原样写回浏览器。用户点击停止，或浏览器断开连接时，Go 服务必须取消这次对 nano-harness 的下游请求，而不能只关闭对本端的响应。验收时要看到生成真正停下，而不是界面不再更新、内核还在跑。

共享一个 Agent 时：创建者在工作区里发布该 `Agent`。其他成员看到同一条 `Agent` 记录，并带有共享标记。成员各自打开自己的 `Conversation`。

## 技术选择

- 语言：Go 1.23 或以上。模块路径 `github.com/qiq-mine/spoon-agent`。
- HTTP：标准库 `net/http` 与 `chi`。
- 数据：PostgreSQL 16，驱动 `pgx/v5`，查询用 `sqlc`，迁移用 `golang-migrate`。
- 前端：React 19，Vite，`@lobehub/ui` 的 6.x。具体版本在脚手架 PR 的锁文件里钉死。不引入 antd。
- 本地编排：Docker Compose 同时启动 Postgres、Go 服务、nano-harness、前端开发服务。nano-harness 的镜像或安装来自内部来源，不写进本仓库的发布物。
- 配置：环境变量。Go 服务通过 `NANO_HARNESS_BASE_URL` 找到内核。不把第三方模型密钥写进前端。

选 Go 而不是 Rust，是为了在还要试方向时保持第一刀的速度。选 Go 而不是 TypeScript，是为了让控制面和界面分开。选 Go 而不是 Python，是为了避免再写成另一套 AoWork。这些选择只作用于 `apps/server`。

## 第一波怎样算做成

负责人能在界面上完成下面这条路径，才算第一波做成。测试全绿不够。

1. 打开应用能看到按 LobeHub 风格排好的侧栏和系统页面壳，主要入口都能点进去。
2. 用邮箱和密码登录。
3. 进入一个团队工作区，并在工作区设置的「通用」「成员」里完成可见的管理动作；在个人设置里改自己的资料。
4. 在 LobeUI 的聊天列表和输入区里，向一个 Agent 发消息，看到流式回复。
5. 在生成过程中点停止，回复不再继续产生，下游内核也停下。
6. 把该 Agent 发布为共享。第二个已加入工作区的成员能看到同一个 Agent，并能用它开启自己的对话。

## 第一波之后

下面这些项已经有方向，但不进入第一波的实现计划。

- 工作区角色与 `AgentAccess` 的强制检查要在共享之后补严。第一波先做到发布、可见、各自对话，以及设置里的成员管理。
- 把发现、知识库、记忆、用量、审计等空状态做成功能。
- 频道里 @ Agent 派活，并在话题中跟进。这是更接近 LobeHub 的交互，单独做。
- SSO、组织级审计、用量、多团队强隔离、对外多租户。
- 把 HITL 审批卡接到 LobeUI。第一波只保证停止键有效。nano-harness 的 HITL 默认关闭，保持不变，直到单独做这一项。
- 是否让共享 Agent 使用同一份记忆。

## 决策依据

- 不把整套 AoWork 接进仓库。复用的是领域模型，不是它的服务。
- 不在 AoWork 上改界面。负责人不打算继续在 antd 后台里做 UI。
- 控制面用 Go 新写，和 LobeUI 前端一起落在本仓库。
- 界面按 LobeHub 的风格用 LobeUI 自己写，不搬 LobeHub 源码。
- 执行内核继续用 nano-harness，通过协议对接。
