# 团队 Agent 设计

本文是 spoon-agent 第一波的产品与工程方案，用来指导 PR-1 及之后的编码。负责人 Qiu McCartney 已于 2026-12-05 选定这个方向：LobeHub 风格的团队共享 Agent 平台。本版合并了首版方案（#28）、其后必须补上的修订，以及原先作为建议、现改为必须的工程约束。承载本版的改动只含文档，不包含应用代码、CI 工作流或 Docker 文件。

## 要做成什么

spoon-agent 做成面向企业团队的共享 Agent 平台。人和 Agent 在同一个团队工作区里协作。第一波先做到两件事：用 LobeUI 完成一次能停下、刷新后还在的对话，再把种子智能体发布成共享 Agent，成员用的是同一个配置、各自的对话。

个人开发流程仍可参考 `docs/dev-pipeline.md`，它是当时的流程备忘，不再是产品目标。

对照对象是 LobeHub 的团队工作区：共享 Agent，以及以后在协作入口里点名派活。本项目不 fork、不拷贝 `lobehub/lobehub` 的源码。LobeHub Community License 允许不改源码就拿来使用，但基于它开发并分发衍生作品需要商业许可。spoon-agent 是公开的 Apache-2.0 仓库，不能把 LobeHub 页面源码搬进来。界面按 LobeHub 的风格，用官方 LobeUI 自己写。

后续代码 PR 按用户能点完的路径验收。脚手架、测试全绿、或「页面上有一块侧栏」，都单独构成不了合并条件。

## 不做什么

- 不把 AoWork 的代码搬进本仓库。只把它的领域划分当参考：登录、组织、权限、审计、共享 Agent 登记。
- 不在本仓库里改 AoWork 的 antd 后台。
- 不用 Rust 重写 nano-harness，也不把 nano-harness 的源码 vendoring 进本仓库。spoon-agent 是公开的 Apache-2.0 仓库。nano-harness 未授予许可证，仅限内部使用，禁止再分发。运行时以独立进程部署，通过协议对接。
- 不把 `lobehub/lobehub` 的路由、页面或业务代码拷进本仓库。
- 第一波不做 SSO、MFA、审计日志、用量计费、对外多租户 SaaS、频道里 @ Agent 派活。这些在第一波验收通过后再单独立项。
- 第一波不做发现、知识库、记忆。它们不进入主导航。
- 第一波不做新建或编辑 Agent 的界面，不做开放注册，不做邀请链接，不按 `AgentAccess` 的 `view` / `use` / `edit` 区分行为。

## 旧工作台与 prototype

`prototype` 分支上的旧 SuperAgent 工作台（含当时的 `web/`）自 2026-12-05 起冻结，视为遗留。负责人以后明确解冻之前，停在那里：不在 `prototype` 上继续打磨，也不把旧 `web/` 迁回 `main`。`main` 上的界面按本文重新写。

旧工作台只作反面参照。第一波界面里不出现下面这些：

- antd 默认空状态：灰底、通用插画、文案「暂无任务」「暂无执行计划」「暂无数据」。
- 整站只有一条聊天信息架构：左侧任务列表加重右侧整页对话，工作区、智能体和发布状态没有自己的主画布。
- 把工具调用或审批内容以原始 JSON 贴在页面上。第一波没有 HITL 审批卡。

## 系统怎么分层

三个进程，职责分开。

1. `apps/web`：LobeUI 前端。壳使用 `@lobehub/ui/dashboard` 的 `ConsoleShell` 和 `ConsoleNav`。`ChatList` 和 `ChatInputArea` 从 `@lobehub/ui/chat` 引入，并且只放在「对话」页。浏览器只请求本仓库的 Go 服务，不直接请求 nano-harness，也不直接请求 AoWork。
2. `apps/server`：Go 控制面和网关。负责身份、团队工作区、成员、共享 Agent 登记、权限、对话持久化，以及把对话流转给 nano-harness。
3. nano-harness：已有的 Python 执行内核。对外使用它已有的 OpenAI 兼容流式协议。`call` / `stream` / `stream_events` 仍由它实现。

第一波只部署一个 nano-harness 进程。它的 HITL 恢复、取消和注册表是进程内存，多副本需要粘性会话。第一波不解决多副本。

## 界面怎么做

界面按 LobeHub 的视觉密度自己写，代码是本仓库的页面。`ChatList` / `ChatInputArea` 是「对话」页的默认组件，不是整站的信息架构。

### 主导航

第一波侧栏的主导航只有四项，顺序固定：

| 路径 | 界面文案 | 主画布 |
|---|---|---|
| `/conversations` | 对话 | 对话空状态，或该用户自己的对话 |
| `/agents`、`/agents/:id` | 智能体 | 智能体列表、智能体详情 |
| `/workspace` | 工作区 | 工作区首页 |
| `/settings` | 设置 | 通用、成员、个人资料 |

发现、知识库、记忆、用量、审计不出现在这四项里。它们收在侧栏底部的第二组，分组标题为「更多（第一波未开放）」。这一组与主导航分开，不是第五个主入口。点进去的路径是 `/more/discover`、`/more/knowledge`、`/more/memory`、`/more/usage`、`/more/audit`，每页都是诚实空状态。

设置页内只有三个分区：通用、成员、个人资料。分区可以切换。功能还没接入时，分区里只有说明文字，不放保存、添加或发布按钮。

### 哪一页用聊天，哪一页不用

- 「对话」页：有对话时，主区用 `ChatList`，底部用 `ChatInputArea`。对话列表只列出当前用户自己的对话，它是这一页里的列表，不代替主导航。
- 「工作区」首页：非聊天画布。展示工作区名称、成员概况、已共享智能体。不在这里铺对话记录。
- 「智能体」列表和详情：非聊天画布。详情展示名称、发布状态和共享标记。发布动作和「已共享 / 未发布」放在详情上。从详情用「开始对话」进入「对话」页。
- 第一波没有新建智能体、编辑智能体的入口，这两处都不放按钮。

PR-1 先把四块主画布和「更多」空状态页搭出来。对话发送要到 PR-3 才接入，所以 PR-1 的「对话」页不挂会发送的 `ChatInputArea`，空状态用「还没有对话」。PR-3 再把 `ChatList` 和 `ChatInputArea` 接上，没有历史时用「开始对话 / 在下方输入第一条消息」，发送目标是进程内的种子 Agent。智能体详情上的「开始对话」和「发布」到 PR-4 才出现，那时详情已经能完成这两件事。

### 文案表

界面文案用简体中文，按下表写。同一概念不另造说法。要新增用户可见的句子，先改本表。

主导航与分组：

| 键 | 文案 |
|---|---|
| nav.conversations | 对话 |
| nav.agents | 智能体 |
| nav.workspace | 工作区 |
| nav.settings | 设置 |
| nav.more | 更多（第一波未开放） |
| more.discover | 发现 |
| more.knowledge | 知识库 |
| more.memory | 记忆 |
| more.usage | 用量 |
| more.audit | 审计 |

壳与账号：

| 键 | 文案 |
|---|---|
| shell.title | spoon-agent |
| shell.primaryNav | 主导航 |
| shell.collapse | 收起侧栏 |
| shell.expand | 展开侧栏 |
| shell.openNav | 打开导航 |
| shell.closeNav | 关闭导航 |
| shell.skip | 跳到主内容 |
| auth.email | 邮箱 |
| auth.password | 密码 |
| auth.login | 登录 |
| auth.register | 注册 |
| auth.logout | 退出 |
| auth.registerClosed.title | 注册已关闭 |
| auth.registerClosed.body | 请让工作区所有者在「设置」的「成员」里添加你。 |
| auth.notYet | 账号将在下一阶段接入 |

设置与成员：

| 键 | 文案 |
|---|---|
| settings.general | 通用 |
| settings.members | 成员 |
| settings.profile | 个人资料 |
| settings.workspaceName | 工作区名称 |
| settings.displayName | 显示名 |
| settings.save | 保存 |
| settings.addMember | 添加成员 |
| settings.removeMember | 移除 |
| role.owner | 所有者 |
| role.member | 成员 |
| role.viewer | 只读 |
| settings.pending | 这一项将在后续步骤接入。 |

智能体与对话：

| 键 | 文案 |
|---|---|
| agent.unpublished | 未发布 |
| agent.shared | 已共享 |
| agent.publish | 发布 |
| agent.startChat | 开始对话 |
| agent.empty.title | 还没有可显示的智能体 |
| agent.empty.body | 种子智能体会在后续步骤出现在这里。本页不是对话。 |
| agent.detail.title | 智能体详情 |
| agent.detail.body | 名称、发布状态和共享标记会在后续步骤出现在这里。本页不是对话。 |
| conversation.empty.title | 还没有对话 |
| conversation.empty.body | 从「智能体」进入后再开始。这里不放示例消息。 |
| conversation.composerReady.title | 开始对话 |
| conversation.composerReady.body | 在下方输入第一条消息。 |
| message.streaming | 生成中 |
| message.done | 已完成 |
| message.stopped | 已停止 |
| message.failed | 失败 |
| message.stop | 停止 |
| chat.viewerDenied | 当前角色不能发起对话 |
| wave1.unavailable.title | 第一波未开放 |
| wave1.unavailable.body | 这个功能不在第一波里。页面上没有示例数据。 |
| workspace.homePending | 工作区首页。名称、成员和已共享智能体会在后续步骤出现在这里。本页不是对话。 |

空状态、登录关闭和未开放页都用上表，不用组件库自带的「暂无数据」。

### 空状态

「更多」里的每一页写「第一波未开放」，说明这个功能不在第一波。页面上没有示例数据，没有可点但没有反应的按钮。

第一波会做、但还没接到当前 PR 的区块，用「将在后续步骤接入」这类句子，不用「第一波未开放」，避免把已承诺的登录、成员和发布说成不做。这种区块在接入前不放主按钮。

### PR-1 视觉验收线

PR-1 合并前，下面几条都要满足。侧栏能收起只说明壳的一项行为，不能单独作为合并理由。

1. 字号、颜色、间距来自本仓库的令牌，页面从 `apps/web/src/theme.ts`（或同等的单一令牌模块）取值。令牌至少包括：字体族、正文字号、标题字号、行高、页面背景、主文字、次文字、边框、强调色、壳层内边距、导航项间距、画布区块间距。沿用 LobeUI 预设时，PR 描述写明预设名称，截图里要同时看出字号、颜色和间距。只改一个 `colorPrimary: #1677ff`，或沿用 antd 默认主题，不能通过。
2. 依赖树里没有 `antd`。页面不使用 antd 的 Empty、Layout、Button，空状态不用 antd 默认插画。
3. 导航、状态、空状态和登录文案与文案表一致。
4. 空状态诚实：未开放的功能写明不在第一波，不放假数据，不放点了没反应的按钮。
5. 负责人看过下面四张截图后再合并：
   - 登录页
   - 系统壳，以及「对话」空状态
   - 一个「第一波未开放」页（来自「更多」，不在主导航四项里）
   - 375px 窄屏：侧栏收起后主画布占满剩余宽度，标题和空状态全文可见，没有把内容裁掉的横向滚动

PR-1 的登录页和壳内页面都能直接打开，壳内路由先不拦截，以便完成上面的截图。登录页按文案表画出来。账号服务要到 PR-2 才接入，所以 PR-1 不放可点击的「登录」主按钮，旁边用「账号将在下一阶段接入」。PR-2 去掉这句，按钮接上真实注册和登录，并在未登录时把壳内路由转到登录页。

## 核心类型

名称固定，后面的计划和代码沿用这些名字。

- `User`：登录用户。第一波用邮箱和密码。只有库里还没有用户时开放注册，第一个用户注册后关闭公开注册。其他用户由 `owner` 在「设置」的「成员」里用邮箱和初始密码创建。标识为 `UserID`。
- `Workspace`：人的团队空间，不是 nano-harness 的文件工作目录。标识为 `WorkspaceID`。
- `Membership`：用户与工作区的关系。角色是 `owner`、`member`、`viewer`。`viewer` 只读，不能发起会消耗模型的对话。`owner` 在「成员」里能添加成员、改角色、移除成员。工作区至少保留一个 `owner`。第一个用户注册的最终行为是：同时创建默认工作区，该用户是它的 `owner`。
- `Agent`：一个可发布的智能体配置。有所属工作区和创建者。未发布时只有创建者和该工作区的 `owner` 能看见。第一波没有新建和编辑界面，只有一个种子 Agent：归属默认工作区，创建者是第一个用户，初始未发布。
- `AgentAccess`：发布后，工作区成员对该 Agent 的默认权限，取值为 `view`、`use`、`edit`。默认 `use`。`view` 只能看配置，不能对话。`use` 可以对话，不能改配置。`edit` 可以改配置，不能转让所有权或改可见性。第一波建表并写入默认值 `use`，但不按取值区分行为，见下文「权限门槛」。
- `Conversation`：一次对话。第一波里，即使 Agent 已共享，对话记录也按成员隔离。成员共享的是 Agent 配置，不是彼此的聊天内容和记忆。是否改为同一份记忆，作为后续产品决策单独验收，不在第一波默认打开。对话记录存在 Go 服务的数据库里。OpenAI 兼容协议不保存状态，每次请求由 Go 带上该对话的完整历史。
- `Message`：对话里的一条消息，角色是 `user` 或 `assistant`。助手消息的状态是 `streaming`、`done`、`stopped`、`failed`，界面对应「生成中」「已完成」「已停止」「失败」。用户点停止或断开时，已经收到的半截回复保留，状态记为 `stopped`，下一轮请求照常把它带进历史。
- `Session`：浏览器登录会话，存在服务端，通过 cookie 传递。

注册、工作区和种子 Agent 的落地顺序：PR-2 先做注册关闭和登录。PR-3 使用进程内的种子 Agent 配置，不写入 `agents` 表。PR-4 把「创建默认工作区和种子 Agent」接进注册，并为 PR-2 已经注册的第一个用户做迁移补齐，同时把 PR-3 留下的对话归到种子 Agent 名下。

nano-harness 自己的 `workspace_dir` 是 Agent 运行时的文件目录。文档和代码里把人的团队空间叫 `Workspace`，把内核文件目录叫 `HarnessDir`。

Go 服务按「Agent + 用户」分配并记录 `HarnessDir`。同一个成员和同一个 Agent 的多次对话共用一个目录。不同成员即使用同一个共享 Agent，目录也分开，不会通过文件看到对方的内容。前端不直接接触它。PR-3 只有第一个用户和种子 Agent，按这一对分配目录即可，当时可以还没有成员表。PR-4 把同一规则扩到每个成员，并保证两个用户拿到的目录不同。Agent 配置和 `HarnessDir` 怎样随请求传给 nano-harness，见下文「PR-3 开工前要确认的事」。

## 请求怎么走

登录之后，前端只打 Go 服务的 `/api`。

发一条聊天时：`apps/web` 把消息发给 `apps/server`。Go 服务先按下面的「权限门槛」检查，再把这条消息存库，连同该对话的历史一起转到 nano-harness 的 OpenAI 兼容流式接口，并把 chunk 原样写回浏览器。用户点击停止，或浏览器断开连接时，Go 服务必须取消这次对 nano-harness 的下游请求，而不能只关闭对本端的响应。Go 断开下游只能保证连接断了，内核会不会马上停，取决于 nano-harness 能否感知断开，见「PR-3 开工前要确认的事」。验收时要看到生成真正停下，而不是界面不再更新、内核还在跑。

共享一个 Agent 时：创建者在智能体详情里发布该 `Agent`。其他成员在智能体列表和详情里看到同一条记录，并带有「已共享」。成员各自打开自己的 `Conversation`。发布状态和工作区首页都不使用聊天记录当主画布。

### 权限门槛

第一波转发一条聊天之前，Go 只检查下面四条，全部满足才转发：

1. 已登录。
2. Agent 存在，且请求者是它所属工作区的成员。
3. 请求者在该工作区的角色不是 `viewer`。
4. Agent 已发布，或请求者是它的创建者。

`AgentAccess` 的 `view` / `use` / `edit` 区分不在第一波检查。PR-3 时还没有工作区，门槛只有「已登录」和「种子 Agent 配置存在」，不要求 `agents` 表里已有行。PR-4 补齐四条。

### PR-3 开工前要确认的事

下面三点在 PR-3 写代码之前，对着真实运行的 nano-harness 确认，结论补进本节，再开工。

1. 取消：Go 断开流式请求后，nano-harness 多久停止生成。纯文本生成和工具调用进行中两种情况分别看。如果它只在下一次写 chunk 时才发现断开，工具调用期间还会继续跑，就在它已有的接口里找显式取消的办法，由 Go 在断开时调用。找不到，就把第一波的验收改成「Go 在 2 秒内断开下游，内核在下一个 chunk 边界停下」，并写进实施计划的「仍未证明」。
2. 传参：Agent 的 system prompt、模型、工具开关以及 `HarnessDir`，怎样随 OpenAI 兼容请求传给 nano-harness，例如映射到 `model` 字段、请求体扩展字段或请求头。这层映射只写在 Go 的 `harness` 包里。
3. 流式链路：Go 每写一个 chunk 就 flush，SSE 响应不走压缩中间件。Vite 开发代理按 SSE 配置，不缓冲，浏览器断开能传到 Go。

## 技术选择

- 语言：Go 1.23 或以上。模块路径 `github.com/qiq-mine/spoon-agent`。
- HTTP：标准库 `net/http` 与 `chi`。
- 数据：PostgreSQL 16，驱动 `pgx/v5`，查询用 `sqlc`，迁移用 `golang-migrate`。
- 前端：React 19，Vite，`@lobehub/ui` 的 6.x。具体版本在脚手架 PR 的锁文件里钉死，并写进该 PR 的描述。主框架从 `@lobehub/ui/dashboard` 引入，聊天组件从 `@lobehub/ui/chat` 引入。不引入 antd，包括间接依赖：脚手架 PR 的 CI 在依赖树里出现 `antd` 时失败。
- 本地编排：Docker Compose 启动 Postgres、Go 服务、前端开发服务。nano-harness 放在单独的 compose profile 里，只在本机实机验收时打开。它的镜像或安装来自内部来源，不写进本仓库的发布物。
- CI：本仓库是公开仓库，CI 拉不到内部的 nano-harness，只用假下游。需要数据库的测试在 CI 里用 Postgres service 容器。
- 登录安全：密码用 argon2id 哈希。会话 cookie 设 `HttpOnly`、`SameSite=Lax`，走 HTTPS 时加 `Secure`。所有会改数据的接口校验 `Origin` 头，不是本站来源就拒绝，用来防 CSRF。
- 配置：环境变量。Go 服务通过 `NANO_HARNESS_BASE_URL` 找到内核。不把第三方模型密钥写进前端。
- 性能：失败线以实施计划里的绝对值为准。PR-4 还要做抗噪声的相对回退判断，两条都生效。

选 Go 而不是 Rust，是为了在还要试方向时保持第一刀的速度。选 Go 而不是 TypeScript，是为了让控制面和界面分开。选 Go 而不是 Python，是为了避免再写成另一套 AoWork。这些选择只作用于 `apps/server`。

## 第一波怎样算做成

负责人能在界面上完成下面这条路径，才算第一波做成。测试全绿不够，只交脚手架也不够。

1. 打开应用，主导航只有「对话」「智能体」「工作区」「设置」。工作区首页和智能体详情是非聊天画布。「更多」里能打开一页「第一波未开放」。视觉验收线通过。
2. 第一个用户用邮箱和密码注册并登录。再打开注册页，看到「注册已关闭」。
3. 进入默认工作区。在「设置」的「成员」里添加第二个成员并指定角色，在「通用」里改工作区名称；在「个人资料」里改自己的显示名。这些都发生在各自的非聊天分区里。
4. 在「对话」页用 `ChatList` 和 `ChatInputArea` 向种子 Agent 发消息，看到流式回复。刷新后对话仍在，且只属于当前用户。
5. 在生成过程中点「停止」，回复不再继续产生，界面标成「已停止」，下游内核也停下。半截回复还在，下一条能接上前文。
6. 在智能体详情里把种子 Agent 发布为共享，详情和列表显示「已共享」。第二个成员登录后能看到同一个 Agent 和「已共享」，并能用它开启自己的对话，看不到第一个人的对话。把他改成「只读」后，再发消息被拒绝，提示「当前角色不能发起对话」。

## 第一波之后

下面这些项已经有方向，但不进入第一波的实现计划。

- 按 `AgentAccess` 的 `view` / `use` / `edit` 区分行为，以及更细的工作区角色管理。第一波只做「权限门槛」那四条。
- 新建和编辑 Agent 的界面。第一波只有种子 Agent。
- 开放注册和邀请链接。第一波只有第一个用户能自己注册。
- 把发现、知识库、记忆、用量、审计从「更多」做成功能。做成之后再决定它们是否进入主导航。
- 频道里 @ Agent 派活，并在话题中跟进。这是更接近 LobeHub 的交互，单独做。
- SSO、组织级审计、用量、多团队强隔离、对外多租户。
- 把 HITL 审批卡接到 LobeUI。第一波只保证停止键有效。nano-harness 的 HITL 默认关闭，保持不变，直到单独做这一项。审批卡不用原始 JSON 充当界面。
- 把写回浏览器的流改成本仓库自己的事件格式。第一波原样转发 OpenAI 兼容 chunk，前端和这个格式绑在一起，`stream_events` 里的工具事件也没有传到前端。做 HITL 审批卡之前先做这一项。
- 是否让共享 Agent 使用同一份记忆。

## 已定的取舍

下面这些已经定了，按必须项执行。

- 产品方向：团队共享 Agent 平台。负责人 Qiu McCartney，2026-12-05。
- 注册：只有第一个用户能自己注册，并在最终行为里生成默认工作区和种子 Agent。之后注册关闭，所有者在「成员」里添加其他人。
- Agent 来源：第一波只有种子 Agent，没有新建界面。
- `HarnessDir`：按「Agent + 用户」分配。
- 权限：转发前只检查「权限门槛」四条。第一波建 `AgentAccess` 表并写入默认 `use`，不按取值区分。
- 对话：Go 把 `Message` 存进数据库，状态为 `streaming` / `done` / `stopped` / `failed`。每次请求带上完整历史。
- 主导航：只有「对话」「智能体」「工作区」「设置」。发现、知识库、记忆、用量、审计收在「更多（第一波未开放）」。
- 信息架构：「对话」页可以用 `ChatList` / `ChatInputArea`。工作区首页、智能体详情、发布与共享状态使用非聊天主画布。
- 性能、Postgres、nano-harness 的 compose profile、公开仓库 CI 只用假下游、argon2id、cookie 属性、`Origin` 校验、LobeUI 子路径、依赖树禁止 `antd`、空状态文案：都是第一波必须项。
- 自定义流事件格式：排在第一波之后、HITL 审批卡之前。
- `prototype`：冻结。旧工作台不迁回 `main`。

## 决策依据

- 不把整套 AoWork 接进仓库。复用的是领域模型，不是它的服务。
- 不在 AoWork 上改界面。负责人不打算继续在 antd 后台里做 UI。
- 控制面用 Go 新写，和 LobeUI 前端一起落在本仓库。
- 界面按 LobeHub 的风格用 LobeUI 自己写，不搬 LobeHub 源码。
- 执行内核继续用 nano-harness，通过协议对接。
- 旧工作台的空状态、整页聊天皮和原始 JSON 审批，不再作为 `main` 的界面方向。
