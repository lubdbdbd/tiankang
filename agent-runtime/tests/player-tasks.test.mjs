import test from 'node:test';
import assert from 'node:assert/strict';
import { validateOutput, validateProposal, outputContract, WORLD_CONTRACT } from '../contracts.mjs';
import { NEWS_ELIGIBILITY_POLICY } from '../plugins/news-policy.mjs';

const publication = { type: 'publication', actorId: 'advertiser', kind: 'advertisement', outlet: '徵羽日报广告版', title: '', body: '甲家修伞铺，承接伞面修补与伞骨更换。' };
const proposal = { summary: '修伞铺广告已刊登。', visibility: 'public', participants: ['advertiser'], relatedActorIds: [], expectedRevision: 0, mutations: [publication], requiresAdmin: false };
const secretary = { phase: 'secretary', kind: 'command', actorId: 'advertiser', playerTaskVersion: 1 };
const action = { kind: 'action', message: '按现有业务拟好广告，接着办理刊登。', proposal, contact: null, secretaryPrompt: null,
  workItem: { id: null, title: '刊登修伞铺广告', needsInput: false } };

test('secretary uses an exact goal identity without turning chat or preferences into work', () => {
  assert.doesNotThrow(() => validateOutput('secretary', action, secretary));
  assert.doesNotThrow(() => validateOutput('secretary', { ...action, kind: 'chat', proposal: null, workItem: null }, secretary));
  const missing = { ...action }; delete missing.workItem;
  assert.throws(() => validateOutput('secretary', missing, secretary));
  for (const workItem of [null, {}, { ...action.workItem, title: '' }, { ...action.workItem, needsInput: true }, { ...action.workItem, id: '' }, { ...action.workItem, extra: 'new run' }]) {
    assert.throws(() => validateOutput('secretary', { ...action, workItem }, secretary));
  }
  assert.throws(() => validateOutput('secretary', { ...action, kind: 'configure', proposal: null, secretaryPrompt: '简短回答。' }, secretary));
  assert.deepEqual(outputContract('secretary', secretary).fields.workItem.anyOf[1], WORLD_CONTRACT.playerTask);
  const legacy = { ...action }; delete legacy.workItem;
  assert.doesNotThrow(() => validateOutput('secretary', legacy, { ...secretary, playerTaskVersion: undefined }));
});

test('published advertising has a typed public fact and cannot lose its news dispatch', () => {
  assert.doesNotThrow(() => validateProposal(proposal));
  for (const changed of [{ visibility: 'private' }, { mutations: [{ ...publication, kind: 'draft' }] }, { mutations: [{ ...publication, body: '' }] }]) {
    assert.throws(() => validateProposal({ ...proposal, ...changed }));
  }
  assert.throws(() => validateProposal({ ...proposal, mutations: Array.from({ length: 3 }, () => ({ ...publication, body: '字'.repeat(4000) })) }));
  const task = { phase: 'action_review', proposal };
  const output = { approved: true, requiresAdmin: false, reason: '已按常规版面刊登一次。', proposal, publishNews: true, newsValueReason: '将实际发表的广告送达读者。' };
  assert.doesNotThrow(() => validateOutput('director', output, task));
  assert.throws(() => validateOutput('director', { ...output, publishNews: false }, task));
  assert.ok(NEWS_ELIGIBILITY_POLICY.includes('完整原文必须送达'));
});

test('news review may correct a published ad but cannot cancel its delivery or omit its copy', () => {
  const event = { id: 'published', visibility: 'public', participants: ['advertiser'], confirmedEffects: [publication] };
  const task = { phase: 'news_review', newsReviewVersion: 1, event };
  const review = { approved: false, requiresAdmin: false, reason: '按已确认广告原文修稿。', proposal: null, newsDisposition: 'rewrite' };
  assert.doesNotThrow(() => validateOutput('director', review, task));
  assert.throws(() => validateOutput('director', { ...review, newsDisposition: 'cancel' }, task));
  const draft = { title: '', body: '徵羽日报广告版：' + publication.body, eventId: event.id, visibility: event.visibility, participants: event.participants };
  assert.doesNotThrow(() => validateOutput('news', draft, { event }));
  assert.throws(() => validateOutput('news', { ...draft, body: '一家小铺刊登了广告。' }, { event }));
});
