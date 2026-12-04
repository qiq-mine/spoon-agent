import { Markdown } from '@lobehub/ui';
import {
  App as AntdApp, Badge, Button, Collapse, Drawer, Empty, Flex, Input, Layout,
  List, Modal, Popconfirm, Select, Space, Spin, Tabs, Tag, Tree, Typography,
} from 'antd';
import type { DataNode } from 'antd/es/tree';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ARTIFACT_REFRESH_EVENTS, ArtifactInfo, TASK_REFRESH_EVENTS, TaskEvent,
  TaskEventStream, TaskInfo, TERMINAL_EVENTS, artifactContentUrl, cancelTask,
  createTask, getTask, listArtifacts, listTasks, resolveHitl,
} from './api';

const { Sider, Header, Content } = Layout;

const STATUS_BADGE: Record<string, 'default' | 'processing' | 'success' | 'error' | 'warning'> = {
  pending: 'default',
  planning: 'processing',
  running: 'processing',
  waiting_hitl: 'warning',
  verifying: 'processing',
  completed: 'success',
  failed: 'error',
  cancelled: 'default',
};

const STEP_COLOR: Record<string, string> = {
  pending: '#999',
  ready: '#1677ff',
  running: '#1677ff',
  waiting_hitl: '#fa8c16',
  completed: '#52c41a',
  failed: '#ff4d4f',
  skipped: '#bbb',
};

interface ChatItem {
  key: string;
  kind: 'user' | 'assistant' | 'tool' | 'system' | 'hitl' | 'error';
  text: string;
  event?: TaskEvent;
}

function eventsToChat(task: TaskInfo | null, events: TaskEvent[]): ChatItem[] {
  const items: ChatItem[] = [];
  if (task) items.push({ key: 'goal', kind: 'user', text: task.goal });
  let tokenBuf: { key: string; text: string } | null = null;
  const flush = () => {
    if (tokenBuf && tokenBuf.text) {
      items.push({ key: tokenBuf.key, kind: 'assistant', text: tokenBuf.text });
    }
    tokenBuf = null;
  };
  for (const ev of events) {
    switch (ev.event_type) {
      case 'worker.token':
      case 'worker.message': {
        const text = String(ev.payload.text ?? ev.payload.summary ?? '');
        const key = `msg-${ev.step_id ?? 'task'}`;
        if (!tokenBuf || tokenBuf.key !== key) {
          flush();
          tokenBuf = { key, text: '' };
        }
        tokenBuf.text += text;
        break;
      }
      case 'worker.tool_call':
        flush();
        items.push({
          key: `tc-${ev.seq}`, kind: 'tool', event: ev,
          text: `调用工具 \`${String(ev.payload.tool ?? '?')}\``,
        });
        break;
      case 'worker.tool_result':
        flush();
        items.push({
          key: `tr-${ev.seq}`, kind: 'tool', event: ev,
          text: String(ev.payload.output ?? JSON.stringify(ev.payload)).slice(0, 2000),
        });
        break;
      case 'hitl.requested':
        flush();
        items.push({ key: `hitl-${ev.seq}`, kind: 'hitl', event: ev, text: '' });
        break;
      case 'worker.error':
      case 'step.failed':
      case 'task.failed':
        flush();
        items.push({
          key: `err-${ev.seq}`, kind: 'error', event: ev,
          text: String(ev.payload.message ?? ev.payload.error ?? '执行失败'),
        });
        break;
      case 'step.started':
        flush();
        items.push({
          key: `ss-${ev.seq}`, kind: 'system',
          text: `▶ 步骤开始：${String(ev.payload.title ?? '')}（${String(ev.payload.role ?? '')}）`,
        });
        break;
      case 'step.completed':
        items.push({ key: `sc-${ev.seq}`, kind: 'system', text: `✔ 步骤完成：${String(ev.payload.title ?? '')}` });
        break;
      case 'task.completed':
        items.push({ key: `done-${ev.seq}`, kind: 'system', text: '🎉 任务已完成' });
        break;
      case 'task.cancelled':
        items.push({ key: `cancel-${ev.seq}`, kind: 'system', text: '任务已取消' });
        break;
      default:
        break;
    }
  }
  flush();
  return items;
}

function buildPlanTree(task: TaskInfo | null): DataNode[] {
  const steps = task?.plan?.steps ?? [];
  if (!steps.length) return [];
  const childrenOf = new Map<string, string[]>();
  const hasParent = new Set<string>();
  for (const s of steps) {
    for (const dep of s.depends_on) {
      childrenOf.set(dep, [...(childrenOf.get(dep) ?? []), s.id]);
      hasParent.add(s.id);
    }
  }
  const byId = new Map(steps.map((s) => [s.id, s]));
  const toNode = (id: string, seen: Set<string>): DataNode | null => {
    const s = byId.get(id);
    if (!s || seen.has(id)) return null;
    seen.add(id);
    return {
      key: s.id,
      title: (
        <Space size={4}>
          <Badge color={STEP_COLOR[s.status] ?? '#999'} />
          <span>{s.title}</span>
          <Tag>{s.worker_role}</Tag>
          <Tag color="default">{s.status}</Tag>
        </Space>
      ),
      children: (childrenOf.get(id) ?? [])
        .map((c) => toNode(c, seen))
        .filter((n): n is DataNode => n !== null),
    };
  };
  return steps
    .filter((s) => !hasParent.has(s.id))
    .map((s) => toNode(s.id, new Set()))
    .filter((n): n is DataNode => n !== null);
}

export default function Workbench() {
  const { message } = AntdApp.useApp();
  const [tasks, setTasks] = useState<TaskInfo[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [task, setTask] = useState<TaskInfo | null>(null);
  const [events, setEvents] = useState<TaskEvent[]>([]);
  const [artifacts, setArtifacts] = useState<ArtifactInfo[]>([]);
  const [drawerOpen, setDrawerOpen] = useState(true);
  const [goal, setGoal] = useState('');
  const [scenario, setScenario] = useState('general');
  const [submitting, setSubmitting] = useState(false);
  const [preview, setPreview] = useState<{ name: string; content: string } | null>(null);
  const streamRef = useRef<TaskEventStream | null>(null);
  const chatEndRef = useRef<HTMLDivElement>(null);

  const refreshTasks = useCallback(async () => {
    try {
      setTasks(await listTasks());
    } catch {
      /* gateway offline */
    }
  }, []);

  useEffect(() => {
    void refreshTasks();
    const timer = setInterval(() => void refreshTasks(), 5000);
    return () => clearInterval(timer);
  }, [refreshTasks]);

  const loadTask = useCallback(async (taskId: string, afterSeq = 0) => {
    streamRef.current?.close();
    setEvents([]);
    setArtifacts([]);
    setSelectedId(taskId);
    try {
      setTask(await getTask(taskId));
      setArtifacts(await listArtifacts(taskId));
    } catch {
      setTask(null);
    }
    const seenSeqs = new Set<number>();
    streamRef.current = new TaskEventStream(
      taskId,
      (ev) => {
        if (seenSeqs.has(ev.seq)) return;
        seenSeqs.add(ev.seq);
        setEvents((prev) => [...prev, ev]);
        // Artifacts land mid-run, so waiting for a terminal event left the
        // drawer empty for the whole execution.
        if (ARTIFACT_REFRESH_EVENTS.has(ev.event_type)) {
          void listArtifacts(taskId).then(setArtifacts).catch(() => undefined);
        }
        if (TASK_REFRESH_EVENTS.has(ev.event_type) || TERMINAL_EVENTS.has(ev.event_type)) {
          void getTask(taskId).then(setTask).catch(() => undefined);
        }
        if (TERMINAL_EVENTS.has(ev.event_type)) {
          void refreshTasks();
        }
      },
      undefined,
      afterSeq,
    );
  }, [refreshTasks]);

  useEffect(() => () => streamRef.current?.close(), []);
  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [events]);

  const submit = async () => {
    if (!goal.trim()) return;
    setSubmitting(true);
    try {
      const created = await createTask(goal.trim(), scenario);
      setGoal('');
      await refreshTasks();
      await loadTask(created.id);
    } catch (e) {
      message.error(`创建任务失败：${String(e)}`);
    } finally {
      setSubmitting(false);
    }
  };

  const chat = useMemo(() => eventsToChat(task, events), [task, events]);
  const planTree = useMemo(() => buildPlanTree(task), [task]);
  const running = task && ['pending', 'planning', 'running', 'waiting_hitl', 'verifying'].includes(task.status);

  const previewArtifact = async (a: ArtifactInfo) => {
    if (!task) return;
    try {
      const resp = await fetch(artifactContentUrl(task.id, a.id));
      if (!resp.ok) throw new Error(`${resp.status}`);
      setPreview({ name: a.name, content: await resp.text() });
    } catch (e) {
      message.error(`无法预览：${String(e)}`);
    }
  };

  return (
    <Layout style={{ height: '100vh' }}>
      <Sider width={260} theme="light" style={{ borderRight: '1px solid #f0f0f0', overflow: 'auto' }}>
        <Flex vertical gap={8} style={{ padding: 12 }}>
          <Typography.Title level={5} style={{ margin: 0 }}>spoon-agent 任务</Typography.Title>
          <List
            size="small"
            dataSource={tasks}
            locale={{ emptyText: <Empty description="暂无任务" /> }}
            renderItem={(t) => (
              <List.Item
                onClick={() => void loadTask(t.id)}
                style={{
                  cursor: 'pointer', borderRadius: 8, paddingInline: 8,
                  background: t.id === selectedId ? '#e6f4ff' : undefined,
                }}
              >
                <Flex vertical gap={2} style={{ width: '100%' }}>
                  <Typography.Text ellipsis style={{ fontSize: 13 }}>{t.goal}</Typography.Text>
                  <Space size={4}>
                    <Badge status={STATUS_BADGE[t.status] ?? 'default'} />
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>{t.status}</Typography.Text>
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>{t.scenario}</Typography.Text>
                  </Space>
                </Flex>
              </List.Item>
            )}
          />
        </Flex>
      </Sider>

      <Layout>
        <Header style={{ background: '#fff', borderBottom: '1px solid #f0f0f0', paddingInline: 16 }}>
          <Flex align="center" justify="space-between">
            <Space>
              <Typography.Text strong>
                {task ? task.goal : '选择或新建一个任务'}
              </Typography.Text>
              {task && <Badge status={STATUS_BADGE[task.status] ?? 'default'} text={task.status} />}
            </Space>
            <Space>
              <Button onClick={() => setDrawerOpen(true)}>执行树 / 产物</Button>
              {running && task && (
                <Popconfirm title="确认中止该任务？" onConfirm={async () => {
                  await cancelTask(task.id);
                  message.info('已请求取消');
                }}>
                  <Button danger>中止任务</Button>
                </Popconfirm>
              )}
            </Space>
          </Flex>
        </Header>

        <Content style={{ display: 'flex', flexDirection: 'column', background: '#fafafa' }}>
          <div style={{ flex: 1, overflow: 'auto', padding: 16 }}>
            {!task ? (
              <Empty description="从左侧选择任务，或在下方输入目标创建新任务" style={{ marginTop: 80 }} />
            ) : (
              <Flex vertical gap={12}>
                {chat.map((item) => {
                  if (item.kind === 'user') {
                    return (
                      <Flex key={item.key} justify="flex-end">
                        <div style={{ maxWidth: '75%', background: '#1677ff', color: '#fff', padding: '8px 12px', borderRadius: 12 }}>
                          <Markdown>{item.text}</Markdown>
                        </div>
                      </Flex>
                    );
                  }
                  if (item.kind === 'hitl' && item.event) {
                    const ev = item.event;
                    const requestId = String(ev.payload.request_id ?? '');
                    const resolved = events.some(
                      (e) => e.event_type === 'hitl.resolved' && e.payload.request_id === requestId,
                    );
                    return (
                      <div key={item.key} style={{ maxWidth: '80%', background: '#fffbe6', border: '1px solid #ffe58f', borderRadius: 12, padding: 12 }}>
                        <Typography.Text strong>⚠️ 需要人工审批（HITL）</Typography.Text>
                        <pre style={{ background: '#fff', padding: 8, borderRadius: 8, maxHeight: 160, overflow: 'auto' }}>
                          {JSON.stringify({ tool: ev.payload.tool, args: ev.payload.args ?? ev.payload.data }, null, 2)}
                        </pre>
                        {resolved ? (
                          <Tag color="green">已处理</Tag>
                        ) : (
                          <Space>
                            <Button type="primary" size="small" onClick={async () => {
                              await resolveHitl(task.id, requestId, 'approve');
                              message.success('已批准');
                            }}>允许</Button>
                            <Button danger size="small" onClick={async () => {
                              await resolveHitl(task.id, requestId, 'reject');
                              message.info('已拒绝');
                            }}>拒绝</Button>
                          </Space>
                        )}
                      </div>
                    );
                  }
                  if (item.kind === 'tool') {
                    return (
                      <Collapse
                        key={item.key}
                        size="small"
                        style={{ maxWidth: '85%' }}
                        items={[{
                          key: '1',
                          label: <Typography.Text type="secondary" style={{ fontSize: 12 }}>{item.text}</Typography.Text>,
                          children: <pre style={{ margin: 0, maxHeight: 240, overflow: 'auto' }}>{String(item.event?.payload.output ?? JSON.stringify(item.event?.payload ?? {}, null, 2))}</pre>,
                        }]}
                      />
                    );
                  }
                  if (item.kind === 'error') {
                    return (
                      <div key={item.key} style={{ maxWidth: '80%', background: '#fff2f0', border: '1px solid #ffccc7', borderRadius: 12, padding: '8px 12px', color: '#cf1322' }}>
                        {item.text}
                      </div>
                    );
                  }
                  if (item.kind === 'system') {
                    return (
                      <Flex key={item.key} justify="center">
                        <Typography.Text type="secondary" style={{ fontSize: 12 }}>{item.text}</Typography.Text>
                      </Flex>
                    );
                  }
                  return (
                    <div key={item.key} style={{ maxWidth: '80%', background: '#fff', border: '1px solid #f0f0f0', borderRadius: 12, padding: '8px 12px' }}>
                      <Markdown>{item.text}</Markdown>
                    </div>
                  );
                })}
                {running && (
                  <Flex align="center" gap={8}>
                    <Spin size="small" />
                    <Typography.Text type="secondary">任务执行中…</Typography.Text>
                  </Flex>
                )}
                <div ref={chatEndRef} />
              </Flex>
            )}
          </div>

          <div style={{ padding: 12, background: '#fff', borderTop: '1px solid #f0f0f0' }}>
            <Flex gap={8}>
              <Select
                value={scenario}
                onChange={setScenario}
                style={{ width: 160 }}
                options={[
                  { value: 'general', label: '通用' },
                  { value: 'deep_research', label: '深度研究' },
                  { value: 'code_engineering', label: '代码工程' },
                ]}
              />
              <Input.TextArea
                value={goal}
                onChange={(e) => setGoal(e.target.value)}
                placeholder="描述你的目标，Enter 提交，Shift+Enter 换行"
                autoSize={{ minRows: 1, maxRows: 4 }}
                onPressEnter={(e) => {
                  if (!e.shiftKey) {
                    e.preventDefault();
                    void submit();
                  }
                }}
                style={{ flex: 1 }}
              />
              <Button type="primary" loading={submitting} onClick={() => void submit()}>
                提交任务
              </Button>
            </Flex>
          </div>
        </Content>
      </Layout>

      <Drawer
        title="执行详情"
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        width={480}
      >
        <Tabs
          items={[
            {
              key: 'plan',
              label: 'PlanGraph 执行树',
              children: planTree.length
                ? <Tree treeData={planTree} defaultExpandAll selectable={false} />
                : <Empty description="暂无执行计划" />,
            },
            {
              key: 'artifacts',
              label: `Artifacts (${artifacts.length})`,
              children: (
                <List
                  size="small"
                  dataSource={artifacts}
                  locale={{ emptyText: <Empty description="暂无产物" /> }}
                  renderItem={(a) => (
                    <List.Item
                      actions={[
                        <Button key="p" size="small" onClick={() => void previewArtifact(a)}>预览</Button>,
                        <a key="d" href={task ? artifactContentUrl(task.id, a.id) : '#'} download={a.name}>
                          <Button size="small">下载</Button>
                        </a>,
                      ]}
                    >
                      <List.Item.Meta
                        title={<Typography.Text style={{ fontSize: 13 }}>{a.name}</Typography.Text>}
                        description={<Typography.Text type="secondary" style={{ fontSize: 12 }}>{a.mime_type} · {a.path}</Typography.Text>}
                      />
                    </List.Item>
                  )}
                />
              ),
            },
          ]}
        />
      </Drawer>

      <Modal
        title={preview?.name}
        open={preview !== null}
        footer={null}
        width={760}
        onCancel={() => setPreview(null)}
      >
        {preview && (
          <div style={{ maxHeight: '60vh', overflow: 'auto' }}>
            {/\.(md|markdown)$/i.test(preview.name) ? (
              <Markdown>{preview.content}</Markdown>
            ) : (
              <Markdown>{'```\n' + preview.content + '\n```'}</Markdown>
            )}
          </div>
        )}
      </Modal>
    </Layout>
  );
}
