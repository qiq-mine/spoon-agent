import assert from 'node:assert/strict';
import test from 'node:test';

import { codeFence, codeLanguage, previewKind } from '../src/preview.ts';

test('markdown is rendered, source is fenced, bytes are refused', () => {
  assert.equal(previewKind('report.md', 'text/markdown'), 'markdown');
  assert.equal(previewKind('NOTES', 'text/markdown'), 'markdown');
  assert.equal(previewKind('main.py', 'application/octet-stream'), 'code');
  assert.equal(previewKind('data.json', 'application/json'), 'code');
  assert.equal(previewKind('run.sh', 'text/x-shellscript'), 'code');
  assert.equal(previewKind('notes', 'text/plain'), 'code');
  assert.equal(previewKind('shot.png', 'image/png'), 'binary');
  assert.equal(previewKind('model.onnx', 'application/octet-stream'), 'binary');
  assert.equal(previewKind('weird', 'application/octet-stream'), 'binary');
  assert.equal(previewKind('archive.tar.gz', 'application/gzip'), 'binary');
});

test('a binary mime type wins over a text-looking name', () => {
  assert.equal(previewKind('notes.txt', 'image/png'), 'binary');
  assert.equal(previewKind('clip', 'video/mp4'), 'binary');
});

test('the fence language follows the file extension', () => {
  assert.equal(codeLanguage('report.py'), 'python');
  assert.equal(codeLanguage('App.tsx'), 'tsx');
  assert.equal(codeLanguage('/ws/out/result.json'), 'json');
  assert.equal(codeLanguage('Dockerfile'), 'dockerfile');
  assert.equal(codeLanguage('blob.zzz'), '');
});

test('a fence survives backticks inside the content', () => {
  const source = ['# Title', '```python', 'print("hi")', '```', 'trailing prose'].join('\n');
  const fenced = codeFence(source, 'markdown');
  const fenceLength = /^(`+)/.exec(fenced)?.[1].length ?? 0;

  assert.ok(fenceLength >= 4, `fence must beat the content's own run, got ${fenceLength}`);
  assert.ok(fenced.endsWith('\n' + '`'.repeat(fenceLength)));
  // Everything between the two fences is the untouched file.
  const body = fenced.slice(fenced.indexOf('\n') + 1, fenced.lastIndexOf('\n'));
  assert.equal(body, source);
});

test('longer backtick runs get an even longer fence', () => {
  for (const run of ['', '`', '```', '``````', '`'.repeat(20)]) {
    const fenced = codeFence(run);
    const fenceLength = /^(`+)/.exec(fenced)?.[1].length ?? 0;
    assert.ok(fenceLength >= 3);
    assert.ok(fenceLength > run.length, `${run.length} backticks need more than ${fenceLength}`);
  }
});

test('a plain file keeps a three backtick fence and its language', () => {
  assert.equal(codeFence('x = 1', 'python'), '```python\nx = 1\n```');
});
