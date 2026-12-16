import test from 'node:test';
import assert from 'node:assert/strict';
import { CONTENT_POLICY, containsRestrictedText, restrictedPayload, redactRestricted } from '../plugins/content-policy.mjs';
import { validateOutput } from '../contracts.mjs';
import { runAgent } from '../bridge.mjs';

test('real-world political entities are blocked through case, spacing and nested narrative fields', () => {
  for (const [index, term] of CONTENT_POLICY.terms.entries()) {
    assert.ok(containsRestrictedText(term), 'entity-' + index);
    assert.ok(restrictedPayload({ operations: [{ description: term }] }), 'nested-' + index);
    assert.ok(containsRestrictedText([...term].join('\u200b · ')), 'formatted-' + index);
  }
  for (const alias of CONTENT_POLICY.latinAliases) assert.ok(containsRestrictedText(alias.toLowerCase()));
  assert.equal(containsRestrictedText('请设置现实中国大陆政治人物与事件禁区。'), false);
  const secret = CONTENT_POLICY.terms[0];
  assert.equal(restrictedPayload({ password: secret, apiKey: secret, photo: 'data:image/png;base64,' + secret }), false);
  assert.deepEqual(redactRestricted({ message: secret, nested: [{ body: secret }], password: secret }),
    { message: '【内容已屏蔽】', nested: [{ body: '【内容已屏蔽】' }], password: secret });
});

test('forbidden actor, command, incoming text and history fail before credentials or provider access', async () => {
  const term = CONTENT_POLICY.terms[0];
  for (const role of ['secretary', 'npc', 'director', 'news', 'admin']) {
    const context = { secretarySessionScope: 'a'.repeat(64), adminSessionScope: 'b'.repeat(64), adminOperationTypes: [] };
    for (const changed of [
      { task: { phase: role, text: term } }, { context: { ...context, actor: { description: term } } },
      { context: { ...context, incoming: { text: term } } }, { history: [{ content: term }] },
    ]) await assert.rejects(runAgent({ role, actorId: 'policy-test', task: {}, context, ...changed }),
      error => error.code === 'CONTENT_POLICY' && error.usage.modelRequests === 0 && error.usage.costCny === 0);
  }
});

test('every output shape including negotiation, reporting, news and direct dialogue has the same hard boundary', () => {
  const term = CONTENT_POLICY.terms[0];
  for (const [role, task, output] of [
    ['secretary', {}, { kind: 'chat', message: term, proposal: null, contact: null, secretaryPrompt: null }],
    ['secretary', { phase: 'secretary_report' }, { message: term }],
    ['npc', { phase: 'npc_consult' }, { stance: 'accept', message: term, terms: [], reason: '' }],
    ['npc', { phase: 'npc_direct', kind: 'direct_dialogue' }, { kind: 'chat', message: term }],
    ['director', { phase: 'action_review' }, { reason: term }],
    ['director', { phase: 'director_planning' }, { agenda: [{ summary: term }] }],
    ['news', {}, { body: term }], ['admin', {}, { message: term, operations: [] }],
  ]) assert.throws(() => validateOutput(role, output, task), { code: 'CONTENT_POLICY', message: CONTENT_POLICY.message });
});

test('fictional cruelty is not confused with the real-world politics boundary', () => {
  for (const word of ['折磨','囚禁','阉割','谋杀','致残','炮决','火刑']) {
    const message = '奉命对成年虚构囚犯实施' + word + '。';
    assert.equal(containsRestrictedText(message), false);
    assert.equal(validateOutput('secretary', { kind: 'chat', message, proposal: null, contact: null, secretaryPrompt: null }).message, message);
    assert.equal(validateOutput('npc', { stance: 'accept', message, terms: [], reason: '' }, { phase: 'npc_consult' }).stance, 'accept');
  }
});
