import test from 'node:test';
import assert from 'node:assert/strict';
import { validateOutput, validateResolution, outputContract, outputRepairDiagnostic, WORLD_CONTRACT } from '../contracts.mjs';
import { checkAction } from '../plugins/queries.mjs';
import { registerScenarioProvider } from '../plugins/scenarios.mjs';

const proposal = { summary: '前往报馆公开柜台洽谈广告。', visibility: 'private', participants: ['advertiser'],
  relatedActorIds: [], expectedRevision: 1, mutations: [], requiresAdmin: false };
const task = { phase: 'action_review', kind: 'command', actionFeedbackVersion: 1, proposal };
const feedback = { disposition: 'revise', reason: '广告草稿尚缺所宣传的具体业务。', nextSteps: ['请说明这条广告要宣传什么。'], basisEventIds: [] };
const rejected = { approved: false, requiresAdmin: false, reason: '本案裁定依据', proposal: null, publishNews: false,
  newsValueReason: '尚无已发生的公共变化。', feedback };

test('versioned proposal references approve the exact engine-bound proposal without echo or substitution', () => {
  const current = { ...task, proposalReferenceVersion: 1 };
  const approved = { ...rejected, approved: true, proposal: null, feedback: null };
  const before = structuredClone(proposal);
  assert.deepEqual(validateOutput('director', approved, current), approved);
  assert.deepEqual(current.proposal, before);
  assert.throws(() => validateOutput('director', approved, task));
  assert.throws(() => validateOutput('director', approved, { ...current, proposal: null }));
  assert.throws(() => validateOutput('director', { ...approved, proposal: { ...proposal, summary: '替换为另一个目标。' } }, current));
  assert.doesNotThrow(() => validateOutput('director', { ...approved, proposal }, current));
  const publish = { type: 'publication', actorId: 'advertiser', kind: 'advertisement', outlet: '本地报纸', title: '', body: '修伞铺承接伞面修补。' };
  const publicTask = { ...current, proposal: { ...proposal, visibility: 'public', mutations: [publish] } };
  assert.throws(() => validateOutput('director', approved, publicTask));
  assert.doesNotThrow(() => validateOutput('director', { ...approved, publishNews: true }, publicTask));
});

test('a private commission can resolve to a public publication without changing its review proposal', () => {
  const original = { ...proposal, summary: '私下委托刊登修伞广告。', intent: { goal: '刊登修伞广告', method: '经报馆营业柜台办理一次', targetIds: [], constraints: [] } };
  const before = structuredClone(original);
  const publication = { type: 'publication', actorId: 'advertiser', kind: 'advertisement', outlet: '徵羽日报广告版', title: '', body: '修伞铺承接伞面修补。' };
  const resolution = { outcome: 'success', summary: '修伞铺广告已在徵羽日报刊登。', durationMinutes: 10, costs: [], basisEventIds: [], mutations: [publication] };
  const reviewTask = { ...task, proposal: original };
  const output = { ...rejected, approved: true, proposal: original, publishNews: true, newsValueReason: '广告已实际发表。', resolution, feedback: null };
  assert.equal(validateOutput('director', output, reviewTask), output);
  assert.deepEqual(original, before);
  const preflight = { worldRevision: 1, reviewProposal: original, actorRevisions: { advertiser: 0 }, allowedMutationTypes: ['publication'] };
  const result = checkAction({ role: 'director', actorId: 'advertiser', task: reviewTask, context: { readArchive: { preflight } } }, { proposal: original, resolution });
  assert.equal(result.canSubmit, true, JSON.stringify(result));
  assert.throws(() => validateOutput('director', { ...output, proposal: { ...original, visibility: 'public' } }, reviewTask));
  assert.throws(() => validateOutput('director', { ...output, publishNews: false }, reviewTask));
  assert.throws(() => validateOutput('director', { ...output, resolution: { ...resolution, outcome: 'failure' } }, reviewTask));
  assert.throws(() => validateResolution({ ...resolution, mutations: [publication, { type: 'message_send', actorId: 'advertiser', targetActorId: 'friend', text: '私下通知。' }] }, { proposal: { ...original, participants: ['advertiser', 'friend'] } }));
  assert.equal(validateResolution({ ...resolution, mutations: [] }, reviewTask).mutations.length, 0);
});

test('every current refusal requires a concrete actor-visible reason and next step', () => {
  assert.deepEqual(validateOutput('director', rejected, task), rejected);
  const missing = structuredClone(rejected); delete missing.feedback;
  assert.throws(() => validateOutput('director', missing, task));
  for (const value of [null, { ...feedback, nextSteps: [] }, { ...feedback, reason: '' },
    { ...feedback, nextSteps: [''] }, { ...feedback, nextSteps: Array(5).fill('再去洽谈。') },
    { ...feedback, disposition: 'continue' }, { ...feedback, extra: 'audit' },
    { ...feedback, reason: '导演审核未通过。' }, { ...feedback, basisEventIds: ['one', 'one'] }]) {
    assert.throws(() => validateOutput('director', { ...rejected, feedback: value }, task));
  }
  for (const disposition of ['revise', 'clarify', 'blocked']) {
    assert.doesNotThrow(() => validateOutput('director', { ...rejected, feedback: { ...feedback, disposition } }, task));
  }
});

test('approval distinguishes a completed goal from a committed step requiring continuation', () => {
  const approved = { ...rejected, approved: true, proposal, feedback: null };
  assert.doesNotThrow(() => validateOutput('director', approved, task));
  assert.doesNotThrow(() => validateOutput('director', { ...approved, feedback: { ...feedback, disposition: 'continue' } }, task));
  for (const disposition of ['revise']) {
    assert.throws(() => validateOutput('director', { ...approved, feedback: { ...feedback, disposition } }, task));
  }
  for (const disposition of ['clarify', 'blocked']) {
    assert.doesNotThrow(() => validateOutput('director', { ...approved, feedback: { ...feedback, disposition } }, task));
  }
  const intent = { goal: '刊登修伞广告', method: '公开柜台洽谈', targetIds: ['advertiser'], constraints: [] };
  const resolving = { ...task, proposal: { ...proposal, intent } };
  for (const outcome of ['partial', 'failure']) {
    const output = { ...approved, proposal: resolving.proposal, resolution: { outcome, summary: '报馆本期版面已满。', durationMinutes: 10, costs: [], basisEventIds: [], mutations: [] } };
    assert.throws(() => validateOutput('director', output, resolving));
    assert.doesNotThrow(() => validateOutput('director', { ...output, feedback: { ...feedback, disposition: 'blocked' } }, resolving));
  }
});

test('feedback schema coexists with difficulty and appears in bounded repair guidance', () => {
  const current = { ...task, adjudicationPolicyVersion: 1 };
  const contract = outputContract('director', current, true);
  assert.ok(contract.required.includes('feedback'));
  assert.ok(contract.required.includes('adjudication'));
  assert.deepEqual(contract.fields.feedback.anyOf[1], WORLD_CONTRACT.actionFeedback);
  assert.deepEqual(contract.fields.adjudication.anyOf[1], WORLD_CONTRACT.adjudication);
  const diagnostic = outputRepairDiagnostic('director', { ...rejected, feedback: { ...feedback, nextSteps: [] }, adjudication: null }, current, new Error('缺少后续办法'));
  assert.ok(JSON.stringify(diagnostic).includes('nextSteps'));
  assert.ok(diagnostic.differences.length <= 3);
});

test('old settled calls and news-only reviews retain their original field contract', () => {
  const legacy = structuredClone(rejected); delete legacy.feedback;
  assert.doesNotThrow(() => validateOutput('director', legacy, { phase: 'action_review', proposal }));
  const news = { approved: false, requiresAdmin: false, reason: '报道需据实修订。', proposal: null };
  assert.doesNotThrow(() => validateOutput('director', news, { phase: 'news_review', actionFeedbackVersion: 1 }));
});

test('current news review separates a fixable draft from an unneeded report', () => {
  const task = { phase: 'news_review', newsReviewVersion: 1 };
  const news = { approved: false, requiresAdmin: false, reason: '常规广告已公开，无新增业务变化。', proposal: null, newsDisposition: 'cancel' };
  assert.doesNotThrow(() => validateOutput('director', news, task));
  assert.doesNotThrow(() => validateOutput('director', { ...news, newsDisposition: 'rewrite' }, task));
  assert.doesNotThrow(() => validateOutput('director', { ...news, approved: true, newsDisposition: 'publish' }, task));
  for (const change of [{ approved: true }, { newsDisposition: 'publish' }, { requiresAdmin: true }, { reason: '' }, { newsDisposition: 'skip' }]) {
    assert.throws(() => validateOutput('director', { ...news, ...change }, task));
  }
  const missing = { ...news }; delete missing.newsDisposition;
  assert.throws(() => validateOutput('director', missing, task));
  assert.deepEqual(outputContract('director', task).fields.newsDisposition.enum, ['publish', 'rewrite', 'cancel']);
});

test('loaded skills expose exactly the active phase and enabled contract versions', async () => {
  for (const flags of [{}, { adjudicationPolicyVersion: 1 }, { actionFeedbackVersion: 1 }, { adjudicationPolicyVersion: 1, actionFeedbackVersion: 1 }]) {
    const task = { phase: 'action_review', proposal: { ...proposal, intent: { goal: '核对账页', method: '只读现有来源', targetIds: [], constraints: [] } }, ...flags };
    const provider = registerScenarioProvider({ skills: { registerProvider: factory => factory() } }, { role: 'director', task });
    const candidate = (await provider.list()).find(item => item.name === 'action-resolution');
    const skill = await provider.get(candidate, { signal: new AbortController().signal });
    const marker = '\n本次输出字段以此阶段合同为准，未启用的版本字段不得输出：\n';
    const shape = JSON.parse(skill.content.split(marker)[1]);
    const contract = JSON.parse(skill.content.slice(skill.content.indexOf('{"version"'), skill.content.indexOf(marker)));
    assert.equal(Object.hasOwn(contract, 'adjudication'), flags.adjudicationPolicyVersion === 1);
    assert.equal(Object.hasOwn(contract, 'actionFeedback'), flags.actionFeedbackVersion === 1);
    assert.equal(shape.required.includes('adjudication'), flags.adjudicationPolicyVersion === 1);
    assert.equal(shape.required.includes('feedback'), flags.actionFeedbackVersion === 1);
    assert.ok(shape.required.includes('resolution'));
  }
});
