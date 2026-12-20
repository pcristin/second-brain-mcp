import test from 'node:test';
import assert from 'node:assert/strict';
import { createNativeDraftPreview, nativeDraftEnabled } from './openclaw-native-drafts.mjs';

const allowed = { switchEnabled: '1', chatType: 'direct', laneName: 'answer', streamMode: 'partial' };
const page = { plainText: 'orchard', sourceTextMode: 'html', htmlText: '<b>orchard</b>' };

function preview(raw, options = {}) {
  let id = 40;
  return createNativeDraftPreview({
    enabled: true, api: { raw }, chatId: '123', threadParams: { message_thread_id: 7 },
    newId: () => ++id, ...options,
  });
}

test('only opt-in direct answer previews with partial streaming are eligible', () => {
  assert.equal(nativeDraftEnabled(allowed), true);
  for (const change of [{ switchEnabled: '0' }, { chatType: 'group' },
    { laneName: 'reasoning' }, { streamMode: 'off' }]) {
    assert.equal(nativeDraftEnabled({ ...allowed, ...change }), false);
  }
});

test('updates preserve the generation ID, thread and HTML projection', async () => {
  const sent = [];
  const stream = preview({ sendMessageDraft: msg => { sent.push(msg); return true; } });
  for (const gen of [1, 1, 2]) assert.equal(await stream.send(page, gen), true);
  assert.deepEqual(sent.map(m => m.draft_id), [41, 41, 42]);
  assert.deepEqual(sent[0], { chat_id: 123, message_thread_id: 7, draft_id: 41,
    text: '<b>orchard</b>', parse_mode: 'HTML' });
  assert.equal(stream.hasPreview(2), true);
  assert.equal(stream.hasPreview(1), false);
});

test('rich messages use the rich API or a bounded plain projection', async () => {
  const sent = [];
  const rich = { ...page, richMessage: { blocks: [] } };
  const send = msg => { sent.push(msg); return true; };
  await preview({ sendRichMessageDraft: send }).send(rich, 1);
  await preview({ sendMessageDraft: send }).send(rich, 1);
  assert.deepEqual(sent[0].rich_message, rich.richMessage);
  assert.equal(sent[1].text, 'orchard');
  assert.equal(sent[1].parse_mode, undefined);
  assert.equal(await preview({ sendMessageDraft: send }).send({ plainText: 'a'.repeat(4097) }, 1), false);
  assert.equal(sent.length, 2);
});

test('failures disable further calls and warnings omit message contents', async () => {
  for (const result of [false, undefined, new Error('private detail')]) {
    let attempts = 0;
    const warnings = [];
    const stream = preview({ sendMessageDraft: () => {
      attempts++;
      if (result instanceof Error) throw result;
      return result;
    } }, { warn: msg => warnings.push(msg) });
    assert.equal(await stream.send(page, 1), false);
    assert.equal(await stream.send(page, 2), false);
    assert.equal(attempts, 1);
    assert.equal(warnings.length, 1);
    assert.doesNotMatch(warnings[0], /private detail|orchard/);
    assert.equal(stream.hasPreview(1), false);
  }
});

test('disabled previews and invalid recipients never reach the client', async () => {
  let attempts = 0;
  for (const options of [{ enabled: false }, { chatId: '-1' }, { chatId: 'invalid' }]) {
    const stream = preview({ sendMessageDraft: () => ++attempts }, options);
    assert.equal(await stream.send(page, 1), false);
  }
  assert.equal(attempts, 0);
});
