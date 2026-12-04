// spoon-agent API + SSE client with after_seq resume on disconnect.

export type TaskStatus =
  | 'pending' | 'planning' | 'running' | 'waiting_hitl'
  | 'verifying' | 'completed' | 'failed' | 'cancelled';

export interface StepInfo {
  id: string;
  title: string;
  goal: string;
  worker_role: string;
  depends_on: string[];
  status: string;
  result_summary: string;
  error?: string | null;
}

export interface TaskInfo {
  id: string;
  goal: string;
  scenario: string;
  status: TaskStatus;
  workspace_dir?: string | null;
  created_at: string;
  plan?: { task_id: string; version: number; steps: StepInfo[] } | null;
}

export interface TaskEvent {
  id: string;
  seq: number;
  task_id: string;
  step_id?: string | null;
  event_type: string;
  payload: Record<string, unknown>;
  timestamp: string;
}

export interface ArtifactInfo {
  id: string;
  task_id: string;
  step_id?: string | null;
  name: string;
  path: string;
  mime_type: string;
  summary: string;
  created_at: string;
}

const BASE = '/api';

async function http<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${BASE}${url}`, {
    headers: { 'Content-Type': 'application/json' },
    ...init,
  });
  if (!resp.ok) throw new Error(`${resp.status} ${await resp.text()}`);
  return resp.json() as Promise<T>;
}

export const createTask = (goal: string, scenario: string) =>
  http<TaskInfo>('/tasks', { method: 'POST', body: JSON.stringify({ goal, scenario }) });

export const listTasks = () => http<TaskInfo[]>('/tasks');

export const getTask = (id: string) => http<TaskInfo>(`/tasks/${id}`);

export const cancelTask = (id: string) =>
  http<{ status: string }>(`/tasks/${id}/cancel`, { method: 'POST' });

export const resolveHitl = (taskId: string, requestId: string, action: 'approve' | 'reject' | 'edit', editedArgs?: Record<string, unknown>) =>
  http<{ status: string }>(`/tasks/${taskId}/hitl`, {
    method: 'POST',
    body: JSON.stringify({ request_id: requestId, action, edited_args: editedArgs ?? null }),
  });

export const listArtifacts = (taskId: string) =>
  http<ArtifactInfo[]>(`/tasks/${taskId}/artifacts`);

export const artifactContentUrl = (taskId: string, artifactId: string) =>
  `${BASE}/tasks/${taskId}/artifacts/${artifactId}/content`;

// The gateway sends every event as a *named* SSE event (`event: <type>`), which
// the browser delivers only to a listener registered under that exact name; a
// type missing here is dropped silently. tests/unit/test_web_event_contract.py
// keeps this list equal to the set the backend publishes.
const KNOWN_EVENT_TYPES = [
  'task.created', 'task.planning', 'task.started', 'task.verifying', 'task.replanning',
  'task.followup',
  'task.completed', 'task.failed', 'task.cancelled', 'task.cancel_requested',
  'step.started', 'step.completed', 'step.failed', 'step.cancelled',
  'step.retrying', 'step.timeout', 'step.result',
  'artifact.created',
  'worker.token', 'worker.message', 'worker.reasoning', 'worker.tool_call',
  'worker.tool_result', 'worker.usage', 'worker.custom', 'worker.error',
  'hitl.requested', 'hitl.resolved',
];

export const TERMINAL_EVENTS = new Set(['task.completed', 'task.failed', 'task.cancelled']);

/** Events that move the task snapshot or the plan tree, so the task is re-fetched. */
export const TASK_REFRESH_EVENTS = new Set([
  'step.started', 'step.completed', 'step.failed', 'step.cancelled',
  'task.replanning', 'task.verifying',
]);

/** Events after which the artifact list is stale; terminal events included. */
export const ARTIFACT_REFRESH_EVENTS = new Set(['artifact.created', ...TERMINAL_EVENTS]);

/** EventSource wrapper that resumes with after_seq on disconnect. */
export class TaskEventStream {
  private es: EventSource | null = null;
  private lastSeq: number;
  private closed = false;
  private retryTimer: number | null = null;

  constructor(
    private taskId: string,
    private onEvent: (event: TaskEvent) => void,
    private onClosed?: () => void,
    afterSeq = 0,
  ) {
    this.lastSeq = afterSeq;
    this.connect();
  }

  private connect() {
    if (this.closed) return;
    this.es = new EventSource(
      `${BASE}/tasks/${this.taskId}/events?after_seq=${this.lastSeq}`,
    );
    for (const type of KNOWN_EVENT_TYPES) {
      this.es.addEventListener(type, (e: MessageEvent) => {
        const event = JSON.parse(e.data) as TaskEvent;
        this.lastSeq = Math.max(this.lastSeq, event.seq);
        this.onEvent(event);
        if (TERMINAL_EVENTS.has(event.event_type)) this.close();
      });
    }
    this.es.onerror = () => {
      this.es?.close();
      if (this.closed) return;
      this.retryTimer = window.setTimeout(() => this.connect(), 1000);
    };
  }

  close() {
    this.closed = true;
    if (this.retryTimer) window.clearTimeout(this.retryTimer);
    this.es?.close();
    this.onClosed?.();
  }
}
