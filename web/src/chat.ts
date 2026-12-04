// Turns the raw SSE event log into chat bubbles.
//
// Assistant prose arrives as a stream of `worker.token` events and is buffered,
// while every other bubble marks something that has already happened. The buffer
// is therefore flushed *before* a marker is appended — otherwise the marker sits
// above the prose it belongs to, and the next step's `step.started` pushes the
// previous body even further down (issue #9).

import type { TaskEvent } from './api.ts';

export interface ChatItem {
  key: string;
  kind: 'user' | 'assistant' | 'tool' | 'system' | 'hitl' | 'error';
  text: string;
  event?: TaskEvent;
}

const TEXT_EVENTS = new Set(['worker.token', 'worker.message']);

/** The bubble for one event, or null when the event has no chat representation. */
export function toChatItem(ev: TaskEvent): ChatItem | null {
  switch (ev.event_type) {
    case 'worker.tool_call':
      return {
        key: `tc-${ev.seq}`, kind: 'tool', event: ev,
        text: `调用工具 \`${String(ev.payload.tool ?? '?')}\``,
      };
    case 'worker.tool_result':
      return {
        key: `tr-${ev.seq}`, kind: 'tool', event: ev,
        text: String(ev.payload.output ?? JSON.stringify(ev.payload)).slice(0, 2000),
      };
    case 'hitl.requested':
      return { key: `hitl-${ev.seq}`, kind: 'hitl', event: ev, text: '' };
    case 'worker.error':
    case 'step.failed':
    case 'task.failed':
      return {
        key: `err-${ev.seq}`, kind: 'error', event: ev,
        text: String(ev.payload.message ?? ev.payload.error ?? '执行失败'),
      };
    case 'step.started':
      return {
        key: `ss-${ev.seq}`, kind: 'system',
        text: `▶ 步骤开始：${String(ev.payload.title ?? '')}（${String(ev.payload.role ?? '')}）`,
      };
    case 'step.completed':
      return {
        key: `sc-${ev.seq}`, kind: 'system',
        text: `✔ 步骤完成：${String(ev.payload.title ?? '')}`,
      };
    case 'task.completed':
      return { key: `done-${ev.seq}`, kind: 'system', text: '🎉 任务已完成' };
    case 'task.cancelled':
      return { key: `cancel-${ev.seq}`, kind: 'system', text: '任务已取消' };
    default:
      return null;
  }
}

export function eventsToChat(task: { goal: string } | null, events: TaskEvent[]): ChatItem[] {
  const items: ChatItem[] = [];
  if (task) items.push({ key: 'goal', kind: 'user', text: task.goal });

  // Keyed by the first token's seq: an interleaved marker splits one step's
  // prose into several bubbles, and they must not share a React key.
  let tokenBuf: { stepId: string; sinceSeq: number; text: string } | null = null;
  const flush = () => {
    if (tokenBuf && tokenBuf.text) {
      items.push({
        key: `msg-${tokenBuf.stepId}-${tokenBuf.sinceSeq}`,
        kind: 'assistant',
        text: tokenBuf.text,
      });
    }
    tokenBuf = null;
  };

  for (const ev of events) {
    if (TEXT_EVENTS.has(ev.event_type)) {
      const stepId = ev.step_id ?? 'task';
      if (!tokenBuf || tokenBuf.stepId !== stepId) {
        flush();
        tokenBuf = { stepId, sinceSeq: ev.seq, text: '' };
      }
      tokenBuf.text += String(ev.payload.text ?? ev.payload.summary ?? '');
      continue;
    }
    const item = toChatItem(ev);
    if (item) {
      flush();
      items.push(item);
    }
  }
  flush();
  return items;
}
