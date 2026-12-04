import assert from 'node:assert/strict';
import test from 'node:test';

import type { TaskEvent } from '../src/api.ts';
import { eventsToChat } from '../src/chat.ts';

function ev(
  seq: number,
  eventType: string,
  payload: Record<string, unknown> = {},
  stepId: string | null = 's1',
): TaskEvent {
  return {
    id: `e${seq}`,
    seq,
    task_id: 't1',
    step_id: stepId,
    event_type: eventType,
    payload,
    timestamp: '2026-01-01T00:00:00+00:00',
  };
}

const kinds = (items: { kind: string }[]) => items.map((i) => i.kind);
const texts = (items: { text: string }[]) => items.map((i) => i.text);

test('assistant prose is rendered before the marker that ends its step', () => {
  const items = eventsToChat(null, [
    ev(1, 'step.started', { title: 'write', role: 'writer' }),
    ev(2, 'worker.token', { text: 'Hel' }),
    ev(3, 'worker.token', { text: 'lo' }),
    ev(4, 'step.completed', { title: 'write' }),
  ]);

  assert.deepEqual(kinds(items), ['system', 'assistant', 'system']);
  assert.deepEqual(texts(items), ['▶ 步骤开始：write（writer）', 'Hello', '✔ 步骤完成：write']);
});

test('the next step does not drag the previous body below its own marker', () => {
  const items = eventsToChat(null, [
    ev(1, 'step.started', { title: 'one' }, 's1'),
    ev(2, 'worker.token', { text: 'first' }, 's1'),
    ev(3, 'step.completed', { title: 'one' }, 's1'),
    ev(4, 'step.started', { title: 'two' }, 's2'),
    ev(5, 'worker.message', { summary: 'second' }, 's2'),
    ev(6, 'step.completed', { title: 'two' }, 's2'),
  ]);

  assert.deepEqual(texts(items), [
    '▶ 步骤开始：one（）', 'first', '✔ 步骤完成：one',
    '▶ 步骤开始：two（）', 'second', '✔ 步骤完成：two',
  ]);
});

test('a tool call in mid-sentence splits the prose but keeps the order', () => {
  const items = eventsToChat(null, [
    ev(1, 'worker.token', { text: 'before ' }),
    ev(2, 'worker.tool_call', { tool: 'shell' }),
    ev(3, 'worker.token', { text: 'after' }),
  ]);

  assert.deepEqual(kinds(items), ['assistant', 'tool', 'assistant']);
  assert.deepEqual(texts(items), ['before ', '调用工具 `shell`', 'after']);
});

test('events nobody renders do not fragment the buffered prose', () => {
  const items = eventsToChat(null, [
    ev(1, 'worker.token', { text: 'a' }),
    ev(2, 'worker.usage', { tokens: 12 }),
    ev(3, 'artifact.created', { name: 'report.md' }),
    ev(4, 'worker.reasoning', { text: 'thinking' }),
    ev(5, 'worker.token', { text: 'b' }),
  ]);

  assert.deepEqual(kinds(items), ['assistant']);
  assert.equal(items[0].text, 'ab');
});

test('split bubbles get distinct keys so React can tell them apart', () => {
  const items = eventsToChat({ goal: 'ship it' }, [
    ev(1, 'worker.token', { text: 'a' }),
    ev(2, 'step.failed', { error: 'boom' }),
    ev(3, 'worker.token', { text: 'b' }),
    ev(4, 'task.failed', { error: 'boom' }),
  ]);

  assert.equal(new Set(items.map((i) => i.key)).size, items.length);
  assert.deepEqual(kinds(items), ['user', 'assistant', 'error', 'assistant', 'error']);
});

test('the trailing buffer is flushed when the stream ends', () => {
  const items = eventsToChat(null, [ev(1, 'worker.token', { text: 'tail' })]);
  assert.deepEqual(texts(items), ['tail']);
});
