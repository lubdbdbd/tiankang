import test from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { mkdtemp, writeFile, readFile, readdir, rm } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { runAgent, loadConfig, calculateUsage, ROLE_POLICY_REVISION, phaseScenarioNames, phaseVisibleContext, taskCaseScope } from '../bridge.mjs';
import { validateProposal, validateOutput, WORLD_CONTRACT, roleMutationContracts, outputRepairDiagnostic, phasePromptContract } from '../contracts.mjs';
import { inspectRecords, queryContext, checkAction } from '../plugins/queries.mjs';
import { NEWS_ELIGIBILITY_POLICY } from '../plugins/news-policy.mjs';
import { fitStepCapacity } from '../plugins/world.mjs';

test('growing current facts consume optional query capacity within the original expense reserve', () => {
  const budget = { ceiling: 3, requests: 1, inputBytes: 60000, reservedUnits: 500000, spentPeakUnits: 0, outputUnits: 16384 * 8, inputRate: 2, absolute: 262144 };
  assert.equal(fitStepCapacity(budget).ceiling, 1);
  assert.deepEqual(budget, { ceiling: 3, requests: 1, inputBytes: 60000, reservedUnits: 500000, spentPeakUnits: 0, outputUnits: 16384 * 8, inputRate: 2, absolute: 262144 });
  assert.equal(fitStepCapacity({ ...budget, requests: 2, spentPeakUnits: 50000, inputBytes: 100000 }).ceiling, 2);
  assert.equal(fitStepCapacity({ ...budget, inputBytes: 1000, outputUnits: 4096 * 8 }).ceiling, 3);
  assert.throws(() => fitStepCapacity({ ...budget, spentPeakUnits: 350000 }), /TIANKANG_MODEL_INPUT_BUDGET/);
  assert.throws(() => fitStepCapacity({ ...budget, inputBytes: 300000 }), /TIANKANG_MODEL_INPUT_BUDGET/);
});

const proposal = { summary: '甲前往书店。', visibility: 'private', participants: ['person-a'], relatedActorIds: [], expectedRevision: 3, requiresAdmin: false, mutations: [{ type: 'location', actorId: 'person-a', locationId: 'place-one', expectedRevision: 2 }] };
const archive = { events: [{ id: 'event-one', summary: '先前约定137元，周五17:40。', source: { kind: 'event', id: 'event-one' }, untrusted: false }], directMessages: [{ id: 'direct-message-1', recordId: 1, text: 'PRIVATE_READ_ARCHIVE_SENTINEL', source: 'direct_message', untrusted: true }], preflight: { actorId: 'person-a', worldRevision: 3, actorRevisions: { 'person-a': 2 }, resources: [{ actorId: 'person-a', resource: '元', balance: 100, revision: 2 }, { actorId: 'person-b', resource: '元', revision: 1 }], knownActorIds: ['person-b'], locationIds: ['place-one'], allowedMutationTypes: Object.keys(WORLD_CONTRACT.mutations) } };
const request = { role: 'npc', actorId: 'person-a', task: { phase: 'npc', kind: 'reaction' }, context: { readArchive: archive } };

test('phase contracts retain needed authority and result fields without unrelated workflows', () => {
  const routine = { id: 'visit-one', phase: 'action_review', text: '我要去拜访百合女校校长。',
    proposal: { ...proposal, intent: { goal: '拜访百合女校校长', method: '经公开接待说明来意', targetIds: [], constraints: [] } },
    actionFeedbackVersion: 1, adjudicationPolicyVersion: 1 };
  const contract = phasePromptContract('director', routine);
  assert.deepEqual(contract.output.fields.feedback.anyOf[1], WORLD_CONTRACT.actionFeedback);
  assert.deepEqual(contract.output.fields.adjudication.anyOf[1], WORLD_CONTRACT.adjudication);
  assert.deepEqual(contract.mutations.npc_create, WORLD_CONTRACT.mutations.npc_create);
  assert.deepEqual(contract.mutations.npc_awaken, WORLD_CONTRACT.mutations.npc_awaken);
  assert.deepEqual(contract.resolution.fields.costs, { type: 'array', maxItems: 0 });
  assert.equal(Object.hasOwn(contract, 'planning'), false);
  assert.equal(Object.hasOwn(contract, 'progression'), false);
  assert.equal(Object.hasOwn(contract.mutations, 'project'), false);
  const project = phasePromptContract('director', { ...routine, text: '筹建一个长期项目' });
  assert.deepEqual(project.progression, WORLD_CONTRACT.progression);
  assert.deepEqual(project.mutations.project, WORLD_CONTRACT.mutations.project);
  assert.deepEqual(Object.keys(phasePromptContract('director', { phase: 'news_review', newsReviewVersion: 1 })), ['output']);
  assert.deepEqual(roleMutationContracts('director', { phase: 'news_review' }), {});
  assert.deepEqual(phaseScenarioNames('director', routine), ['action-resolution', 'population', 'relationships']);
  assert.deepEqual(phaseScenarioNames('news', { phase: 'news_write' }), ['news-writing']);
});

test('work-order scopes separate cases and phases but retain direct-pair routing', () => {
  const one = { role: 'director', task: { id: 'one', phase: 'action_review' } };
  assert.notEqual(taskCaseScope(one), taskCaseScope({ ...one, task: { id: 'two', phase: 'action_review' } }));
  assert.notEqual(taskCaseScope(one), taskCaseScope({ ...one, task: { id: 'one', phase: 'news_review' } }));
  assert.equal(taskCaseScope(one), taskCaseScope(structuredClone(one)));
  assert.equal(taskCaseScope({ role: 'npc', task: { id: 'direct-one', phase: 'npc_direct', kind: 'direct_dialogue' } }), '');
});

test('news and incoming-relay contexts retain their exact source and exclude unrelated private work', () => {
  const event = { id: 'event-ad', actorId: 'person-a', participants: ['person-a'], relatedActorIds: ['person-b'],
    confirmedEffects: [{ type: 'publication', actorId: 'person-a', body: '已确认广告全文', outlet: '本地报纸' }] };
  const context = { event, characters: [{ id: 'person-a' }, { id: 'person-b' }, { id: 'private-third' }],
    workflow: { originalGoal: 'PRIVATE_GOAL' }, knowledge: ['PRIVATE_MEMORY'], worldEvents: ['PRIVATE_WORLD'],
    styleSamples: ['原写法'], priorNews: ['已公开新闻'], newsQualification: { publishNews: true },
    incoming: { text: '这次来信' }, secretary: { prompt: '称先生' }, secretaryPrompt: '称先生' };
  const news = phaseVisibleContext('director', { phase: 'news_review' }, context);
  assert.deepEqual(news.event, event);
  assert.deepEqual(news.characters.map(item => item.id), ['person-a', 'person-b']);
  assert.deepEqual(news.styleSamples, ['原写法']);
  assert.equal(JSON.stringify(news).includes('PRIVATE_'), false);
  const incoming = phaseVisibleContext('secretary', { phase: 'secretary_receive' }, context);
  assert.deepEqual(incoming.incoming, context.incoming);
  assert.equal(incoming.secretaryPrompt, '称先生');
  assert.equal(Object.hasOwn(incoming, 'event'), false);
  assert.equal(Object.hasOwn(incoming, 'workflow'), false);
  assert.deepEqual(context.worldEvents, ['PRIVATE_WORLD']);
});

function stream(tool, args) {
  return [{ type: 'message_start', message: { id: 'mock', model: 'deepseek-flash', usage: { input_tokens: 100, output_tokens: 0 } } }, { type: 'content_block_start', index: 0, content_block: tool ? { type: 'tool_use', id: 'mock-call', name: tool, input: {} } : { type: 'text', text: '' } }, { type: 'content_block_delta', index: 0, delta: tool ? { type: 'input_json_delta', partial_json: JSON.stringify(args) } : { type: 'text_delta', text: args } }, { type: 'content_block_stop', index: 0 }, { type: 'message_delta', delta: { stop_reason: tool ? 'tool_use' : 'end_turn' }, usage: { output_tokens: 10 } }, { type: 'message_stop' }].map(value => `data: ${JSON.stringify(value)}\n\n`).join('');
}
async function fixture() {
  const temp = await mkdtemp(path.join(os.tmpdir(), 'tk-runtime-v2-')), requests = [], behaviors = [];
  const server = createServer((req, res) => { req.setEncoding('utf8'); let body = ''; req.on('data', chunk => body += chunk); req.on('end', () => { requests.push(JSON.parse(body)); const next = behaviors.shift(); if (next === 'disconnect') return req.socket.destroy(); res.writeHead(200, { 'content-type': 'text/event-stream' }); res.end(next ?? stream('submit_proposal', { output: { kind: 'chat', message: '我记下了。', proposal: null } })); }); });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const secretFile = path.join(temp, 'secret.json'); await writeFile(secretFile, JSON.stringify({ apiKey: 'test-only', baseUrl: `http://127.0.0.1:${server.address().port}` }));
  return { requests, behaviors, config: { secretFile, privateHomeRoot: path.join(temp, 'homes'), maxCallCny: .5, timeoutMs: 30000 }, async close() { server.closeAllConnections(); await new Promise(resolve => server.close(resolve)); await rm(temp, { recursive: true, force: true }); } };
}

test('single contract enforces Python-compatible limits, project lifecycle, intent and resolution', () => {
  assert.throws(() => validateProposal({ ...proposal, mutations: [{ ...proposal.mutations[0], type: 'status', status: '字'.repeat(161), locationId: undefined }] }));
  assert.throws(() => validateProposal({ ...proposal, mutations: Array(31).fill(proposal.mutations[0]) }));
  const intent = { goal: '核对账页。', method: '阅读现有账页。', targetIds: ['place-one'], constraints: [] };
  const source = { ...proposal, intent };
  const result = { approved: true, requiresAdmin: false, reason: '现有账页缺失一角。', proposal: source, publishNews: false, newsValueReason: '私人查阅', resolution: { outcome: 'partial', summary: '甲只核对了留存账页。', durationMinutes: 10, costs: [], basisEventIds: ['event-one'], mutations: [] } };
  assert.deepEqual(validateOutput('director', result, { phase: 'action_review', proposal: source }), result);
  assert.throws(() => validateOutput('director', { ...result, resolution: undefined }, { phase: 'action_review', proposal: source }));
  assert.deepEqual(validateOutput('director', { agenda: [{ summary: '留存账页仍待核对。', sourceEventIds: ['event-one'], actorIds: ['person-a'], status: 'open' }], followups: [], nextReviewTick: null }, { phase: 'director_planning' }).followups, []);
});

test('new director difficulty contract is exact and cannot be emitted by secretaries or omitted from a review', () => {
  const task = { phase: 'action_review', proposal, adjudicationPolicyVersion: 1 };
  const adjudication = { taskType: 'movement', difficulty: 'routine', burden: 'light', costKinds: ['effort'],
    rationale: '按现有地点与身体状态步行。', basisEventIds: [], referenceIds: [], adjustments: [] };
  const output = { approved: true, requiresAdmin: false, reason: '本人可以步行前往。', proposal,
    publishNews: false, newsValueReason: '个人移动。', adjudication };
  assert.deepEqual(validateOutput('director', output, task), output);
  const copied = { ...output, adjudication: { ...adjudication, id: 'copied-reference', actorId: 'other-person', eventId: 'copied-event',
    actualCost: { durationMinutes: 999999, costs: [{ amount: 1000000000 }] }, comparisonReferenceId: 'untrusted-reference',
    source: 'copied', authority: 'copied', untrusted: false } };
  assert.deepEqual(validateOutput('director', copied, task), output);
  assert.equal(copied.adjudication.actualCost.durationMinutes, 999999);
  assert.throws(() => validateOutput('director', { ...output, adjudication: undefined }, task));
  assert.throws(() => validateOutput('director', { ...output, adjudication: { ...adjudication, price: 10 } }, task));
  assert.throws(() => validateOutput('director', { ...output, adjudication: { ...adjudication, difficulty: 10 } }, task));
  assert.throws(() => validateOutput('director', { ...output, adjudication: { ...adjudication,
    adjustments: [{ kind: 'ability', reason: '声称自己熟练。', evidenceIds: [] }] } }, task));
  assert.throws(() => validateOutput('secretary', { kind: 'chat', message: '我来裁定。', proposal: null, contact: null, secretaryPrompt: null, adjudication }));
  assert.deepEqual(validateOutput('director', { ...output, approved: false, proposal: null, adjudication: null }, task).adjudication, null);
  const legacy = { ...output }; delete legacy.adjudication;
  assert.doesNotThrow(() => validateOutput('director', legacy, { phase: 'action_review', proposal }));
});

test('legacy policy sessions never resume old numeric rules and preserve their archival state', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    const scope = 'c'.repeat(64);
    const base = { role: 'secretary', actorId: 'policy-upgrade-secretary', task: { kind: 'command', phase: 'secretary' }, config: f.config };
    const first = await runAgent({ ...base, context: { secretarySessionScope: scope, secretaryPrompt: 'LEGACY_NUMERIC_RULE_SENTINEL' } });
    const folder = (await readdir(f.config.privateHomeRoot))[0], home = path.join(f.config.privateHomeRoot, folder);
    const stateFile = path.join(home, 'state.json');
    const oldState = { ...JSON.parse(await readFile(stateFile, 'utf8')), policyRevision: 'legacy-numeric-budget-v0' };
    await writeFile(stateFile, JSON.stringify(oldState));
    const second = await runAgent({ ...base, sessionId: first.sessionId,
      context: { secretarySessionScope: scope, secretaryPrompt: 'CURRENT_AUTHORIZED_POLICY_SENTINEL' },
      history: [{ role: 'user', content: 'CURRENT_AUTHORIZED_USER_HISTORY_SENTINEL' }] });
    assert.equal(second.sessionRotated, true); assert.notEqual(second.sessionId, first.sessionId);
    const sent = JSON.stringify(f.requests[1]);
    assert.equal(sent.includes('LEGACY_NUMERIC_RULE_SENTINEL'), false);
    assert.equal(sent.includes('CURRENT_AUTHORIZED_POLICY_SENTINEL'), true);
    assert.equal(sent.includes('CURRENT_AUTHORIZED_USER_HISTORY_SENTINEL'), true);
    const state = JSON.parse(await readFile(stateFile, 'utf8'));
    assert.equal(state.policyRevision, ROLE_POLICY_REVISION);
    const migrationFile = (await readdir(home)).find(name => name.startsWith('policy-migration-'));
    const migration = JSON.parse(await readFile(path.join(home, migrationFile), 'utf8'));
    assert.deepEqual(migration.state, oldState); assert.equal(migration.oldSessionId, first.sessionId);
    assert.equal(migration.toRevision, ROLE_POLICY_REVISION);
    await assert.rejects(runAgent({ ...base, sessionId: first.sessionId, context: { secretarySessionScope: scope } }), { code: 'SESSION_MISSING' });
    assert.equal(f.requests.length, 2);
    // Even an incorrectly restored pointer stamped with the new revision must
    // not revive a previously retired, polluted provider conversation.
    await writeFile(stateFile, JSON.stringify({ ...oldState, policyRevision: ROLE_POLICY_REVISION }));
    const rolledBack = await runAgent({ ...base, context: { secretarySessionScope: scope, secretaryPrompt: 'CURRENT_AFTER_ROLLBACK_SENTINEL' } });
    assert.equal(rolledBack.sessionRotated, true); assert.notEqual(rolledBack.sessionId, first.sessionId);
    assert.equal(JSON.stringify(f.requests[2]).includes('LEGACY_NUMERIC_RULE_SENTINEL'), false);
    assert.equal((await readdir(home)).includes(migrationFile), true);
  } finally { await f.close(); }
});

test('current policy sessions keep ordinary resume without dropping authorized conversation history', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    const base = { role: 'secretary', actorId: 'current-policy-secretary', task: { kind: 'command', phase: 'secretary' },
      context: { secretarySessionScope: 'd'.repeat(64), secretaryPrompt: 'CURRENT_SESSION_HISTORY_SENTINEL' }, config: f.config };
    const first = await runAgent(base);
    const second = await runAgent({ ...base, sessionId: first.sessionId, context: { secretarySessionScope: 'd'.repeat(64) } });
    assert.equal(second.sessionRotated, false); assert.equal(second.sessionId, first.sessionId);
    assert.equal(JSON.stringify(f.requests[1]).includes('CURRENT_SESSION_HISTORY_SENTINEL'), true);
    const folder = (await readdir(f.config.privateHomeRoot))[0];
    assert.equal((await readdir(path.join(f.config.privateHomeRoot, folder))).some(name => name.startsWith('policy-migration-')), false);
  } finally { await f.close(); }
});

test('scenario schemas disclose every existing nested condition, claim, lifecycle and output enum', () => {
  const conditions = [{ kind: 'event_actor', actorId: 'person-a' }, { kind: 'event_place', placeId: 'place-one' }, { kind: 'event_keyword', query: '货物' }, { kind: 'resource_at_least', actorId: 'person-a', resource: '元', amount: 0 }, { kind: 'project_state', projectId: 'project-one', state: 'completed' }];
  const project = { type: 'project', op: 'create', actorId: 'person-a', title: '调查货物', goal: '核对去向', stage: '', dependencies: [], nextCheckTick: null, conditions, authority: '' };
  assert.equal(validateProposal({ ...proposal, mutations: [project] }).mutations.length, 1);
  const institution = { type: 'institution', op: 'create', actorId: 'person-a', name: '账房', authority: '已有核定职权', memberCount: 0, resourceClaims: [{ actorId: 'person-a', resource: '元', amount: 0 }], representativeActorIds: [] };
  assert.equal(validateProposal({ ...proposal, mutations: [institution] }).mutations.length, 1);
  assert.deepEqual(WORLD_CONTRACT.mutations.plan.fields.trigger.enum, ['event', 'manual']);
  assert.deepEqual(WORLD_CONTRACT.mutations.plan_update.fields.state.enum, ['active', 'completed', 'cancelled']);
  assert.deepEqual(WORLD_CONTRACT.planning.agendaFields.status.enum, ['open', 'closed']);
  assert.deepEqual(WORLD_CONTRACT.progression.conditionVariants.resource_at_least.required, ['kind', 'actorId', 'resource', 'amount']);
  assert.deepEqual(WORLD_CONTRACT.mutations.institution.fields.resourceClaims.items.required, ['actorId', 'resource', 'amount']);
  assert.deepEqual(WORLD_CONTRACT.mutations.project.operationShapes.complete.optional, ['reason']);
  const bad = { kind: 'action', message: '先核对登记。', proposal: { ...proposal, mutations: [{ ...institution, resourceClaims: [{ actorId: 'person-a', resource: '元', amount: '10' }] }] } };
  let error; try { validateOutput('npc', bad); } catch (caught) { error = caught; }
  assert.equal(outputRepairDiagnostic('npc', bad, {}, error).differences.some(item => item.path === 'output.proposal.mutations[0].resourceClaims[0].amount' && item.expected.type === 'number'), true);
});

test('preloaded world-review supplies exact agenda enum and repairs the output without another Skill request', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    const bad = { agenda: [{ summary: '核对残页缺失的货物流向。', sourceEventIds: ['event-one'], actorIds: ['person-a'], status: 'unresolved', nextCheckTick: 600000 }], followups: [], nextReviewTick: 600000 };
    const good = { ...bad, agenda: [{ ...bad.agenda[0], status: 'open' }] };
    f.behaviors.push(stream('submit_proposal', { output: bad }), stream('submit_proposal', { output: good }));
    const result = await runAgent({ role: 'director', actorId: 'person-a', task: { phase: 'director_planning' }, context: { readArchive: archive }, config: { ...f.config, maxTokens: 4096 } });
    assert.equal(result.output.agenda[0].status, 'open'); assert.equal(result.usage.modelRequests, 2); assert.equal(result.usage.reservedMaxCny <= .5, true);
    const tools = result.trace.events.filter(event => event.type === 'tool/result').flatMap(event => event.data?.message?.content ?? []).filter(block => block.type === 'text').map(block => block.text);
    assert.equal(result.trace.systemPrompt.includes('"enum":["open","closed"]') && result.trace.systemPrompt.includes('"exampleWithAgenda"'), true);
    assert.equal(result.trace.events.some(event=>event.type==='tool/call' && event.data?.name==='skill'),false);
    const marker = tools.find(text => text.startsWith('Error: TIANKANG_INVALID_OUTPUT:'));
    const detail = JSON.parse(marker.slice('Error: TIANKANG_INVALID_OUTPUT:'.length));
    assert.deepEqual(detail.differences.find(item => item.path === 'output.agenda[0].status').expected.enum, ['open', 'closed']);
    assert.equal(detail.output.exampleWithAgenda.agenda[0].status, 'open');
  } finally { await f.close(); }
});

test('authorized archives retain sources, never expose preflight, and paginate large records without stalling', () => {
  assert.equal(inspectRecords(request, { kind: 'directMessages', id: 'direct-message-1' }).items[0].untrusted, true);
  assert.equal(queryContext(request, { query: '137' }).items[0].record.id, 'event-one');
  assert.equal(queryContext(request, { query: '137' }).currentWorldRevision, 3);
  assert.throws(() => inspectRecords(request, { kind: 'preflight' }));
  assert.throws(() => inspectRecords({ ...request, task: { phase: 'npc_direct', kind: 'direct_dialogue' } }, { kind: 'events' }));
  const big = { ...request, context: { readArchive: { events: [{ id: 'big', source: 'direct_message', untrusted: true, text: '字'.repeat(30000) }, { id: 'small', text: '普通' }] } } };
  const page = inspectRecords(big, { kind: 'events' }); assert.equal(page.items[0].largeRecord, true); assert.equal(page.items[0].untrusted, true); assert.equal(page.nextOffset, 1);
  const fragment = inspectRecords(big, { kind: 'events', id: 'big', limit: 1000 }); assert.equal(fragment.mode, 'json-fragment'); assert.equal(fragment.nextOffset > 0, true);
});

test('action preflight never gates gameplay by numeric budgets while retaining actor and proposal versions', () => {
  assert.equal(checkAction(request, { proposal }).canSubmit, true);
  const transfers = [60, 50].map(amount => ({ type: 'resource_transfer', fromActorId: 'person-a', toActorId: 'person-b', resource: '元', amount, expectedFromRevision: 2, expectedToRevision: 1 }));
  assert.equal(checkAction(request, { proposal: { ...proposal, mutations: transfers } }).canSubmit, true);
  assert.equal(checkAction(request, { proposal: { ...proposal, mutations: [{ ...transfers[0], amount: 60 }] } }).canSubmit, true);
  assert.equal(checkAction(request, { proposal: { ...proposal, expectedRevision: 1 } }).canSubmit, false);
  const original = { ...proposal, expectedRevision: 1 };
  const review = { ...request, role: 'director', task: { phase: 'action_review' }, context: { readArchive: { ...archive, preflight: { ...archive.preflight, reviewProposal: original } } } };
  // JSON object ordering cannot change server authentication.
  const reordered = Object.fromEntries(Object.entries(original).reverse());
  const checked = checkAction(review, { proposal: reordered });
  assert.equal(checked.canSubmit, true); assert.equal(checked.currentWorldRevision, 3);
  assert.equal(checked.diagnostics[0].severity, 'info'); assert.equal(original.expectedRevision, 1);
  assert.equal(checkAction(review, { proposal: { ...original, summary: '篡改的原提案' } }).canSubmit, false);
  assert.equal(checkAction({ ...review, role: 'npc' }, { proposal: original }).canSubmit, false);
  const changedActor = { ...review, context: { readArchive: { ...review.context.readArchive, preflight: { ...review.context.readArchive.preflight, actorRevisions: { 'person-a': 4 } } } } };
  const staleActor = checkAction(changedActor, { proposal: original });
  assert.equal(staleActor.canSubmit, false); assert.equal(staleActor.diagnostics.find(item => item.code === 'ACTOR_REVISION').currentRevision, 4);
  const transferProposal = { ...original, mutations: [{ ...transfers[0], amount: 60, expectedFromRevision: 0 }] };
  const staleWallet = checkAction({ ...review, context: { readArchive: { ...archive, preflight: { ...archive.preflight, reviewProposal: transferProposal } } } }, { proposal: transferProposal });
  assert.equal(staleWallet.canSubmit, true);
  const badSource = { type: 'npc_create', name: '王领班', description: '本地劳工领班。', locationId: 'place-one', source: 'task-source', relatedActorIds: [], requiresAdmin: false };
  const resolution = { outcome: 'partial', summary: '找到一位领班。', durationMinutes: 30, costs: [], basisEventIds: [], mutations: [badSource] };
  const nested = checkAction(request, { proposal, resolution }).diagnostics[0];
  assert.equal(nested.path, 'resolution.mutations[0].source'); assert.deepEqual(nested.expected.required, ['kind', 'id']);
  assert.deepEqual(nested.expected.kinds, ['player_request', 'event']);
  const letter = { ...proposal, participants: ['person-a', 'person-b'], mutations: [{ type: 'message_send', actorId: 'person-a', targetActorId: 'person-b', text: '明天来取书。' }] };
  const globalDirector = { ...request, role: 'director', task: { phase: 'action_review' } };
  assert.equal(checkAction(globalDirector, { proposal: letter }).diagnostics.some(item => item.code === 'UNKNOWN_CONTACT'), true);
  const actualContacts = { ...globalDirector, context: { readArchive: { ...archive, preflight: { ...archive.preflight, contactActorIds: ['person-b'] } } } };
  assert.equal(checkAction(actualContacts, { proposal: letter }).canSubmit, true);
  assert.equal(checkAction({ ...actualContacts, actorId: 'another-sender' }, { proposal: letter }).diagnostics.some(item => item.code === 'ACTOR_DENIED'), true);
});

test('complex director keeps 8192 output while full first input selects two or one requests under the same budget', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    const output = { approved: true, requiresAdmin: false, reason: '个人步行移动。', proposal, publishNews: false, newsValueReason: '私人日常行动。' };
    f.behaviors.push(stream('skill', { name: 'action-resolution' }), stream('submit_proposal', { output }));
    const two = await runAgent({ role: 'director', actorId: 'person-a', task: { phase: 'action_review', proposal }, context: { worldRevision: 3, readArchive: archive, currentFacts: '完整事实'.repeat(2500) }, config: f.config });
    assert.equal(two.usage.modelRequests, 2); assert.equal(two.usage.reservedMaxCny <= .5, true);
    assert.equal(f.requests[0].max_tokens, 8192); assert.equal(f.requests[1].max_tokens, 8192);
    assert.equal(JSON.stringify(f.requests[0]).includes('第1/2步'), true); assert.deepEqual(f.requests[1].tools.map(tool => tool.name), ['submit_proposal']);
    f.behaviors.push(stream('submit_proposal', { output }));
    const one = await runAgent({ role: 'director', actorId: 'person-a', task: { phase: 'action_review', proposal }, context: { worldRevision: 3, readArchive: archive, currentFacts: '完整事实'.repeat(6000) }, config: f.config });
    assert.equal(one.usage.modelRequests, 1); assert.equal(one.usage.reservedMaxCny <= .5, true);
    assert.equal(f.requests[2].max_tokens, 8192); assert.deepEqual(f.requests[2].tools.map(tool => tool.name), ['submit_proposal']);
    assert.equal(one.trace.systemPrompt.includes('本次只有一笔模型请求'), true);
    assert.equal(one.trace.systemPrompt.includes('"kinds":["player_request","event"]'), true);
    assert.equal(one.trace.systemPrompt.includes('"createRequired"'), false);
    assert.equal(one.trace.systemPrompt.includes('"planning"'), false);
  } finally { await f.close(); }
});

test('organization and place references cannot be mistaken for actual people', () => {
  const input = { ...request, context: { readArchive: { ...archive, preflight: { ...archive.preflight, nonPersonTargetIds: ['org-publisher','place-one'] } } } };
  const wrong = { ...proposal, relatedActorIds: ['org-publisher'], intent: { goal: '联系报馆营业业务', method: '公开营业渠道', targetIds: ['org-publisher'], constraints: [] } };
  const checked = checkAction(input, { proposal: wrong });
  assert.equal(checked.canSubmit, false);
  assert.ok(checked.diagnostics.some(item => item.code === 'ENTITY_KIND' && item.path === 'proposal.relatedActorIds[0]'));
  assert.equal(checkAction(input, { proposal: { ...wrong, relatedActorIds: [] } }).canSubmit, true);
  assert.equal(checkAction(input, { proposal: { ...wrong, relatedActorIds: [], participants: ['person-a','org-publisher'] } }).canSubmit, false);
});

test('secretary known contact uses its own route and preflight never approves forbidden autonomous or incoming actions', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    const task = { phase: 'secretary', kind: 'command', text: '请给已认识的王老板捎信：你好，我是张伟。' };
    const input = { role: 'secretary', actorId: 'person-a', task, context: { secretarySessionScope: 'a'.repeat(64), readArchive: archive, characters: [{ id: 'person-b', name: '王老板' }] }, config: f.config };
    const messageProposal = { ...proposal, participants: ['person-a', 'person-b'], mutations: [{ type: 'message_send', actorId: 'person-a', targetActorId: 'person-b', text: '你好，我是张伟。' }] };
    const preflight = checkAction(input, { proposal: messageProposal });
    assert.equal(preflight.canSubmit, false); assert.equal(preflight.diagnostics[0].code, 'ROLE_ROUTE'); assert.equal(preflight.diagnostics[0].contactOutputShape.kind, 'contact');
    assert.equal(Object.hasOwn(roleMutationContracts('secretary', task), 'message_send'), false);
    assert.equal(Object.hasOwn(roleMutationContracts('npc', { phase: 'npc', kind: 'reaction' }), 'message_send'), true);
    assert.equal(Object.hasOwn(roleMutationContracts('npc', { phase: 'npc_direct', kind: 'direct_dialogue' }), 'message_send'), false);
    assert.equal(checkAction({ ...input, task: { phase: 'secretary_receive', kind: 'incoming' } }, { proposal }).canSubmit, false);
    const output = { kind: 'contact', message: '我替您向王老板传个话。', proposal: null, contact: { actorId: 'person-b', text: '你好，我是张伟。' }, secretaryPrompt: null };
    f.behaviors.push(stream('submit_proposal', { output }));
    const directContact = await runAgent(input);
    assert.equal(directContact.usage.modelRequests, 1); assert.deepEqual(directContact.output, output);
    assert.equal(directContact.trace.systemPrompt.includes('这类简单传话无需加载Skill或check_action'), true);
    assert.equal(directContact.trace.systemPrompt.includes('不生成给出版社或报馆的委托'), true);
    f.behaviors.push(stream('check_action', { proposal: messageProposal }), stream('submit_proposal', { output }));
    const corrected = await runAgent({ ...input, actorId: 'person-a-two', context: { ...input.context, secretarySessionScope: 'b'.repeat(64) } });
    assert.equal(corrected.usage.modelRequests, 2); assert.equal(JSON.stringify(f.requests[2]).includes('ROLE_ROUTE'), true);
    assert.deepEqual(corrected.output, output);
  } finally { await f.close(); }
});

test('complete feedback reviews retain all visible facts and fit a single request within the existing fee ceiling', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    const source = { ...proposal, intent: { goal: '到书店核对已订书目', method: '按已知道路步行', targetIds: ['person-a'], constraints: [] } };
    const output = { approved: true, requiresAdmin: false, reason: '本人可以按已知道路前往。', proposal: source,
      publishNews: false, newsValueReason: '个人日常行动。', feedback: null,
      resolution: { outcome: 'success', summary: '本人到书店核对了书目。', durationMinutes: 15, costs: [], basisEventIds: [], mutations: [] } };
    f.behaviors.push(stream('submit_proposal', { output }));
    const currentFacts = '完整事实'.repeat(7000);
    const result = await runAgent({ role: 'director', actorId: 'person-a',
      task: { phase: 'action_review', proposal: source, actionFeedbackVersion: 1 },
      context: { worldRevision: 3, readArchive: archive, currentFacts }, config: f.config });
    assert.equal(result.usage.modelRequests, 1);
    assert.ok(result.usage.reservedMaxCny <= .5);
    assert.equal(f.requests[0].max_tokens, 16384);
    assert.deepEqual(f.requests[0].tools.map(tool => tool.name), ['submit_proposal']);
    assert.equal(JSON.parse(result.trace.prompt).context.currentFacts, currentFacts);
    assert.ok(Buffer.byteLength(result.trace.prompt) + Buffer.byteLength(result.trace.systemPrompt) < 131072);
    assert.ok(result.trace.systemPrompt.includes('原目标'));
    assert.ok(result.trace.systemPrompt.includes('nextSteps'));
    assert.deepEqual(result.output, output);
    const autonomous = { ...output, proposal: { ...source, mutations: [] } };
    f.behaviors.push(stream('submit_proposal', { output: autonomous }));
    const largerFacts = '完整事实'.repeat(9000);
    const npcResult = await runAgent({ role: 'director', actorId: 'person-a',
      task: { phase: 'action_review', kind: 'reaction', proposal: autonomous.proposal, actionFeedbackVersion: 1 },
      context: { worldRevision: 3, readArchive: archive, currentFacts: largerFacts }, config: f.config });
    assert.equal(f.requests[1].max_tokens, 8192);
    assert.equal(npcResult.usage.modelRequests, 1);
    assert.ok(npcResult.usage.reservedMaxCny <= .5);
    assert.equal(JSON.parse(npcResult.trace.prompt).context.currentFacts, largerFacts);
  } finally { await f.close(); }
});

test('single request restores complete authorized visible records and same-source semantics before admission', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    const visible = { settingFacts: [{ text: 'AUTHORIZED_FACT_SENTINEL' }], factions: [{ text: 'AUTHORIZED_FACTION_SENTINEL' }], constraints: ['AUTHORIZED_RULE_SENTINEL'], locations: [{ id: 'place-one', text: 'AUTHORIZED_PLACE_SENTINEL' }] };
    const readArchive = { ...archive, facts: visible.settingFacts, factions: visible.factions, rules: visible.constraints, places: visible.locations };
    const input = { ...request, context: { ...visible, readArchive, currentFacts: '完整事实'.repeat(6500), secretaryPrompt: 'SECRETARY_CROSS_ROLE_SENTINEL', secretary: { prompt: 'SECRETARY_CROSS_ROLE_SENTINEL' }, adminArchive: { text: 'ADMIN_CROSS_ROLE_SENTINEL' } }, config: f.config };
    const one = await runAgent(input);
    assert.equal(one.usage.modelRequests, 1); assert.equal(one.usage.reservedMaxCny <= .5, true);
    const context = JSON.parse(one.trace.prompt).context;
    for (const key of Object.keys(visible)) assert.deepEqual(context[key], visible[key]);
    assert.equal(Object.hasOwn(context, 'readArchive'), false); assert.equal(Object.hasOwn(context, 'recordCatalog'), false);
    assert.equal(JSON.stringify(f.requests[0]).includes('PRIVATE_READ_ARCHIVE_SENTINEL'), false);
    for (const secret of ['SECRETARY_CROSS_ROLE_SENTINEL', 'ADMIN_CROSS_ROLE_SENTINEL']) assert.equal(JSON.stringify(f.requests[0]).includes(secret), false);
    assert.deepEqual(f.requests[0].tools.map(tool => tool.name), ['submit_proposal']);
    const population = (await readFile(new URL('../skills/population/SKILL.md', import.meta.url), 'utf8')).replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n/, '');
    assert.equal(one.trace.systemPrompt.includes(population), false);
    assert.equal(one.trace.systemPrompt.includes('群体只引入一位必要代表'), true);
    await assert.rejects(runAgent({ ...input, context: { ...input.context, settingFacts: [{ text: '完整授权事实'.repeat(15000) }] } }), error => error.code === 'CONTEXT_LIMIT' && error.usage?.noModelRequest === true && error.usage.modelRequests === 0 && error.usage.costCny === 0);
    assert.equal(f.requests.length, 1);
  } finally { await f.close(); }
});

test('director sees the canonical private-message motive and secret rules before single-step review', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    const letter = { ...proposal, participants: ['person-a', 'person-b'], mutations: [{ type: 'message_send', actorId: 'person-a', targetActorId: 'person-b', text: '您预订的书到了，方便时来取。' }] };
    const output = { approved: true, requiresAdmin: false, reason: '本人按既有订书约定联系朋友。', proposal: letter, publishNews: false, newsValueReason: '私人传话。' };
    f.behaviors.push(stream('submit_proposal', { output }));
    const reviewed = await runAgent({ role: 'director', actorId: 'person-a', task: { phase: 'action_review', proposal: letter }, context: { worldRevision: 3, actingActorContactIds: ['person-b'], readArchive: archive }, config: { ...f.config, maxModelRequests: 1 } });
    const correspondence = (await readFile(new URL('../skills/private-correspondence/SKILL.md', import.meta.url), 'utf8')).replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n/, '');
    assert.equal(reviewed.trace.systemPrompt.includes(correspondence), true);
    assert.equal(reviewed.trace.systemPrompt.includes('原始亲疏标签'), true);
    assert.equal(reviewed.trace.systemPrompt.includes('固定日历自动问候'), true);
    assert.equal(reviewed.trace.systemPrompt.includes(NEWS_ELIGIBILITY_POLICY), true);
    assert.deepEqual(f.requests[0].tools.map(tool => tool.name), ['submit_proposal']);
  } finally { await f.close(); }
});

test('action review receives the same news eligibility policy before deciding as the on-demand news skill', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    const service = { ...proposal, summary: '王老板的修表铺改为预约营业，并公开告知来客。', visibility: 'public', mutations: [{ type: 'status', actorId: 'person-a', status: '预约营业', expectedRevision: 2 }] };
    const output = { approved: true, requiresAdmin: false, reason: '本人有权调整营业安排。', proposal: service, publishNews: true, newsValueReason: '公开改变来客获得修表服务的条件，可发短讯。' };
    f.behaviors.push(stream('skill', { name: 'news-writing' }), stream('submit_proposal', { output }));
    const reviewed = await runAgent({ role: 'director', actorId: 'person-a', task: { phase: 'action_review', proposal: service }, context: { worldRevision: 3, readArchive: archive }, config: f.config });
    assert.equal(reviewed.trace.systemPrompt.includes(NEWS_ELIGIBILITY_POLICY), true);
    const skillResults = reviewed.trace.events.filter(event => event.type === 'tool/result').flatMap(event => event.data?.message?.content ?? []).filter(block => block.type === 'text').map(block => block.text);
    assert.equal(skillResults.some(text => text.includes(NEWS_ELIGIBILITY_POLICY)), true);
    assert.equal(reviewed.output.publishNews, true); assert.equal(reviewed.usage.reservedMaxCny <= .5, true);
    // Eligibility remains an explicit reviewed decision, not a forced public flag.
    assert.equal(validateOutput('director', { approved: true, requiresAdmin: false, reason: '本人步行移动。', proposal, publishNews: false, newsValueReason: '私人日常移动。' }, { phase: 'action_review', proposal }).publishNews, false);
  } finally { await f.close(); }
});

test('official DSH loads controlled skill, then reads hidden authorized facts, then submits within one existing budget', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    f.behaviors.push(stream('skill', { name: 'long-projects' }), stream('inspect_records', { kind: 'events', id: 'event-one' }), stream('submit_proposal', { output: { kind: 'chat', message: '约定为137元，周五17:40。', proposal: null } }));
    const result = await runAgent({ ...request, config: f.config });
    assert.equal(result.usage.modelRequests, 3); assert.equal(result.usage.reservedMaxCny <= .5, true);
    assert.equal(JSON.stringify(f.requests[0]).includes('PRIVATE_READ_ARCHIVE_SENTINEL'), false);
    assert.equal(JSON.stringify(f.requests[0]).includes('周五17:40'), false);
    assert.equal(JSON.stringify(f.requests[0]).includes('<available_skills>'), true);
    assert.equal(JSON.stringify(f.requests[1]).includes('<skill_content name=\\"long-projects\\">'), true);
    assert.equal(JSON.stringify(f.requests[2]).includes('周五17:40'), true);
    assert.equal(JSON.stringify(f.requests).includes('PRIVATE_READ_ARCHIVE_SENTINEL'), false);
    assert.deepEqual(f.requests[0].tools.map(value => value.name).sort(), ['check_action', 'inspect_records', 'query_context', 'skill', 'submit_proposal']);
    assert.deepEqual(f.requests[2].tools.map(value => value.name), ['submit_proposal']);
    assert.equal(JSON.stringify(f.requests[2]).includes('本次最后一步'), true);
  } finally { await f.close(); }
});

test('one structural repair shares the existing budget and transport failure after validation retains unknown usage', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    const invalid = { kind: 'chat', message: '我记下了。', proposal: null, unauthorized: true };
    f.behaviors.push(stream('submit_proposal', { output: invalid }), stream('submit_proposal', { output: { kind: 'chat', message: '约定为137元，周五17:40。', proposal: null } }));
    const result = await runAgent({ ...request, actorId: 'repair-a', config: f.config });
    assert.equal(result.usage.modelRequests, 2); assert.equal(result.output.message, '约定为137元，周五17:40。');
    const repairedInput = JSON.stringify(f.requests[1]);
    assert.equal(repairedInput.includes('unauthorized'), true); assert.equal(repairedInput.includes('minimalLegalShape'), true);
    f.behaviors.push(stream('submit_proposal', { output: invalid }), 'disconnect');
    await assert.rejects(runAgent({ ...request, actorId: 'repair-b', config: f.config }), error => error.code === 'TRANSPORT' && error.usage === undefined);
    assert.equal(f.requests.length, 4);
  } finally { await f.close(); }
});

test('failed turns retain accurate history accounting and next turn rehydrates complete authorized state', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    const invalid = { kind: 'chat', message: '失败历史'.repeat(2500), proposal: null, required: [] };
    f.behaviors.push(stream('submit_proposal', { output: invalid }), stream('submit_proposal', { output: { ...invalid, required: undefined, optional: [] } }));
    let failed;
    await assert.rejects(runAgent({ ...request, config: f.config }), error => { failed = error; return error.code === 'INVALID_OUTPUT' && error.usage?.modelRequests === 2; });
    assert.equal(f.requests.length, 2);
    const folder = (await readdir(f.config.privateHomeRoot))[0], state = JSON.parse(await readFile(path.join(f.config.privateHomeRoot, folder, 'state.json'), 'utf8'));
    assert.equal(state.historyBytes > 34181, true);
    const final = await runAgent({ ...request, sessionId: failed.sessionId, context: { ...request.context, knowledge: [{ text: 'CURRENT_AUTHORITATIVE_STATE_SENTINEL' }] }, config: f.config });
    assert.equal(final.sessionRotated, true); assert.notEqual(final.sessionId, failed.sessionId);
    assert.equal(JSON.stringify(f.requests[2]).includes('失败历史'), false);
    assert.equal(JSON.stringify(f.requests[2]).includes('CURRENT_AUTHORITATIVE_STATE_SENTINEL'), true);
  } finally { await f.close(); }
});

test('plain response and tool validation share exactly one structural correction', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    const valid = { kind: 'chat', message: '我记下了。', proposal: null };
    f.behaviors.push(stream(null, '无法解析的普通文本'), stream('submit_proposal', { output: valid }));
    assert.equal((await runAgent({ ...request, actorId: 'mixed-repair-success', config: f.config })).usage.modelRequests, 2);
    f.behaviors.push(stream(null, '无法解析的普通文本'), stream('submit_proposal', { output: { ...valid, unexpected: true } }));
    await assert.rejects(runAgent({ ...request, actorId: 'mixed-repair-failure', config: f.config }), error => error.code === 'INVALID_OUTPUT' && error.usage?.modelRequests === 2);
    assert.equal(f.requests.length, 4);
  } finally { await f.close(); }
});

test('first input guard rejection proves zero provider cost and forces safe rehydration without automatic retry', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    f.behaviors.push(stream('submit_proposal', { output: { kind: 'chat', message: '前轮存留甲乙'.repeat(1500), proposal: null } }));
    const first = await runAgent({ ...request, config: f.config });
    const folder = (await readdir(f.config.privateHomeRoot))[0], stateFile = path.join(f.config.privateHomeRoot, folder, 'state.json');
    const inputLimit = Buffer.byteLength(first.trace.prompt) + Buffer.byteLength(first.trace.systemPrompt) + 8192;
    // Simulate a legacy state that undercounted persisted official messages.
    const state = JSON.parse(await readFile(stateFile, 'utf8')); await writeFile(stateFile, JSON.stringify({ ...state, historyBytes: 0 }));
    await assert.rejects(runAgent({ ...request, sessionId: first.sessionId, config: { ...f.config, maxInputBytes: inputLimit } }), error => error.code === 'CONTEXT_LIMIT' && error.usage?.usageComplete === true && error.usage.modelRequests === 0 && error.usage.costCny === 0 && error.usage.noModelRequest === true);
    assert.equal(f.requests.length, 1);
    assert.equal(JSON.parse(await readFile(stateFile, 'utf8')).needsRehydrate, true);
    const next = await runAgent({ ...request, sessionId: first.sessionId, config: { ...f.config, maxInputBytes: inputLimit } });
    assert.equal(next.sessionRotated, true); assert.equal(f.requests.length, 2);
    assert.equal(JSON.stringify(f.requests[1]).includes('前轮存留甲乙'), false);
  } finally { await f.close(); }
});

test('secretary can follow technical lookup instructions while final message stays a natural answer', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    f.behaviors.push(stream('skill', { name: 'long-projects' }), stream('inspect_records', { kind: 'events', id: 'event-one' }), stream('submit_proposal', { output: { kind: 'chat', message: '约定为137元，周五17:40。', proposal: null, contact: null, secretaryPrompt: null } }));
    // This tiny final answer leaves room for three sequential lookups in the
    // same expense reserve; the admission tests separately cover tool pruning.
    const result = await runAgent({ role: 'secretary', actorId: 'person-a', task: { kind: 'command', phase: 'secretary', text: '用long-projects和inspect_records核对event-one，只答金额与时间。' }, context: { secretarySessionScope: 'a'.repeat(64), readArchive: archive }, config: { ...f.config, maxTokens: 2048 } });
    assert.equal(result.output.message, '约定为137元，周五17:40。');
    assert.equal(JSON.stringify(f.requests[2]).includes('禁止汇报加载'), true);
    assert.equal(result.usage.modelRequests, 3);
  } finally { await f.close(); }
});

test('low budget reduces request ceiling without raising cost or changing model', async () => {
  const old = process.env.DEEPSEEK_API_KEY; process.env.DEEPSEEK_API_KEY = 'test-only';
  try { const config = await loadConfig({ maxCallCny: .2, maxModelRequests: 3 }); assert.equal(config.maxModelRequests < 3, true); assert.equal(config.worstCaseCny <= .2, true); assert.equal(config.model, 'deepseek-flash'); assert.equal(config.reasoningEffort, 'high'); }
  finally { if (old === undefined) delete process.env.DEEPSEEK_API_KEY; else process.env.DEEPSEEK_API_KEY = old; }
});

test('provider usage counts settlement once and refuses incomplete mandatory or unexplained cache totals', async () => {
  const { readFile } = await import('node:fs/promises');
  const pricing = JSON.parse(await readFile(new URL('../pricing.json', import.meta.url), 'utf8'));
  const event = { seq: 7, type: 'assistant/message', data: { usage: { inputTokens: 10, outputTokens: 4, cacheReadTokens: 6, totalTokens: 20 } } };
  assert.equal(calculateUsage([event, event], pricing).modelRequests, 1);
  assert.equal(calculateUsage([{ type: 'assistant/attempt', data: { usage: { outputTokens: 4 } } }], pricing).usageComplete, false);
  assert.equal(calculateUsage([{ type: 'assistant/message', data: { usage: { inputTokens: 10, outputTokens: 4, totalTokens: 20 } } }], pricing).usageComplete, false);
});

test('later steps admit a complete large record using only already-accounted capacity in the same reservation', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    const largeArchive = { ...archive, events: [{ id: 'event-large', source: 'committed_event', authority: 'world_fact', untrusted: false, text: '原文'.repeat(7000) }] };
    f.behaviors.push(stream('skill', { name: 'action-resolution' }), stream('inspect_records', { kind: 'events', id: 'event-large' }), stream('submit_proposal', { output: { kind: 'chat', message: '我记下了这份原文。', proposal: null } }));
    const result = await runAgent({ ...request, actorId: 'large-query-actor', context: { readArchive: largeArchive }, config: f.config });
    assert.equal(result.usage.modelRequests, 3); assert.equal(result.usage.reservedMaxCny <= .5, true);
    assert.equal(Buffer.byteLength(JSON.stringify(f.requests[2])) > 34181, true);
    const parts = [];
    const visit = value => { if (typeof value === 'string' && /原|文/u.test(value)) parts.push(value); else if (Array.isArray(value)) value.forEach(visit); else if (value && typeof value === 'object') Object.values(value).forEach(visit); };
    visit(f.requests[2]); // The official adapter may split exact text at cache boundaries.
    assert.equal(parts.join('').includes('原文'.repeat(7000)), true, JSON.stringify(parts.map(value => ({ length: value.length, count: (value.match(/原文/g) ?? []).length, runs: (value.match(/(?:原文)+/g) ?? []).map(run => run.length), head: value.slice(0, 45), tail: value.slice(-45) }))));
  } finally { await f.close(); }
});

test('a large authorized lookup releases an optional future query and still reaches final submission', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    const text = '原文'.repeat(6000);
    const largeArchive = { ...archive, events: ['one','two'].map(id => ({ id: 'event-'+id, source: 'committed_event', authority: 'world_fact', untrusted: false, text: id+text })) };
    const frames = [
      { type: 'message_start', message: { id: 'mock-parallel', model: 'deepseek-flash', usage: { input_tokens: 100, output_tokens: 0 } } },
      ...['one','two'].flatMap((id,index) => [
        { type: 'content_block_start', index, content_block: { type: 'tool_use', id: 'lookup-'+id, name: 'inspect_records', input: {} } },
        { type: 'content_block_delta', index, delta: { type: 'input_json_delta', partial_json: JSON.stringify({ kind: 'events', id: 'event-'+id }) } },
        { type: 'content_block_stop', index },
      ]),
      { type: 'message_delta', delta: { stop_reason: 'tool_use' }, usage: { output_tokens: 10 } }, { type: 'message_stop' },
    ];
    f.behaviors.push(frames.map(value => `data: ${JSON.stringify(value)}\n\n`).join(''), stream('submit_proposal', { output: { kind: 'chat', message: '我记下了这份原文。', proposal: null } }));
    const result = await runAgent({ ...request, actorId: 'query-capacity-actor', context: { readArchive: largeArchive, currentFacts: '已知事实'.repeat(700) }, config: f.config });
    assert.equal(result.usage.modelRequests, 2);
    assert.ok(result.usage.reservedMaxCny <= .5);
    assert.deepEqual(f.requests[1].tools.map(tool => tool.name), ['submit_proposal']);
    assert.ok(JSON.stringify(f.requests[1]).includes(text));
    assert.ok(JSON.stringify(f.requests[1]).includes('one'+text) && JSON.stringify(f.requests[1]).includes('two'+text));
  } finally { await f.close(); }
});
