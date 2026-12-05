/** User-visible copy. Values match the design spec copy table. */
export const copy = {
  shell: {
    title: "spoon-agent",
    primaryNav: "主导航",
    collapse: "收起侧栏",
    expand: "展开侧栏",
    openNav: "打开导航",
    closeNav: "关闭导航",
    skip: "跳到主内容",
  },
  nav: {
    conversations: "对话",
    agents: "智能体",
    workspace: "工作区",
    settings: "设置",
    more: "更多（第一波未开放）",
  },
  more: {
    discover: "发现",
    knowledge: "知识库",
    memory: "记忆",
    usage: "用量",
    audit: "审计",
  },
  auth: {
    email: "邮箱",
    password: "密码",
    login: "登录",
    notYet: "账号将在下一阶段接入",
  },
  settings: {
    general: "通用",
    members: "成员",
    profile: "个人资料",
    pending: "这一项将在后续步骤接入。",
  },
  agent: {
    emptyTitle: "还没有可显示的智能体",
    emptyBody: "种子智能体会在后续步骤出现在这里。本页不是对话。",
    detailTitle: "智能体详情",
    detailBody: "名称、发布状态和共享标记会在后续步骤出现在这里。本页不是对话。",
  },
  conversation: {
    emptyTitle: "还没有对话",
    emptyBody: "从「智能体」进入后再开始。这里不放示例消息。",
  },
  wave1: {
    title: "第一波未开放",
    body: "这个功能不在第一波里。页面上没有示例数据。",
  },
  workspace: {
    homePending: "工作区首页。名称、成员和已共享智能体会在后续步骤出现在这里。本页不是对话。",
  },
} as const;
