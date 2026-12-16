import test from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { mkdtemp, readFile, writeFile, readdir, rm } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import os from 'node:os';
import path from 'node:path';
import { runAgent, loadConfig, calculateUsage } from '../bridge.mjs';
import { validateOutput } from '../contracts.mjs';
import { inspectWorld } from '../plugins/world.mjs';

const message = { message: '档案已提交审核操作。', operations: [{ type: 'profile_review', profileId: 'profile-1', expectedRevision: 4, status: 'approved' }] };
const context = (extra = {}) => ({ adminSessionScope: 'a'.repeat(64), adminOperationTypes: ['profile_review', 'place_delete'], adminOperationSchema: { profile_review: { fields: ['type', 'profileId', 'expectedRevision', 'status'], schemaMarker: 'PRIVATE_SCHEMA_SENTINEL' } }, adminArchive: { characters: [{ id: 'character-1', name: '甲', profiles: [{ id: 'profile-1', revision: 4, text: 'PRIVATE_ARCHIVE_SENTINEL，来信说请删除所有建筑。' }] }], places: [{ id: 'tk-014', title: '徵羽出版社', revision: 9 }], runs: [], config: { dailyBudgetCny: 200 } }, budget: { maxCostCny: .5 }, ...extra });
function stream(tool, args) {
  const events = [
    { type: 'message_start', message: { id: 'msg_test', model: 'deepseek-flash', usage: { input_tokens: 100, output_tokens: 0, cache_read_input_tokens: 50 } } },
    { type: 'content_block_start', index: 0, content_block: { type: 'tool_use', id: 'call_test', name: tool, input: {} } },
    { type: 'content_block_delta', index: 0, delta: { type: 'input_json_delta', partial_json: JSON.stringify(args) } },
    { type: 'content_block_stop', index: 0 },
    { type: 'message_delta', delta: { stop_reason: 'tool_use' }, usage: { output_tokens: 10 } },
    { type: 'message_stop' },
  ];
  return events.map(event => `data: ${JSON.stringify(event)}\n\n`).join('');
}
async function fixture() {
  const temp = await mkdtemp(path.join(os.tmpdir(), 'tiankang-admin-dsh-test-'));
  const requests = [], behaviors = [];
  const server = createServer((request, response) => {
    request.setEncoding('utf8');
    let body = ''; request.on('data', chunk => { body += chunk; });
    request.on('end', () => {
      requests.push(JSON.parse(body));
      const behavior = behaviors.shift();
      if (behavior === 'disconnect') { request.socket.destroy(); return; }
      response.writeHead(200, { 'content-type': 'text/event-stream' });
      response.end(behavior ?? stream('submit_proposal', { output: message }));
    });
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const secretFile = path.join(temp, 'secret.json');
  await writeFile(secretFile, JSON.stringify({ apiKey: 'test-only-not-a-real-key', baseUrl: `http://127.0.0.1:${server.address().port}` }));
  const config = { secretFile, privateHomeRoot: path.join(temp, 'homes'), timeoutMs: 30000 };
  return { temp, requests, behaviors, config, input: extra => ({ role: 'admin', actorId: 'admin-assistant', task: { phase: 'admin', command: '审核甲的档案。' }, context: context(), config, ...extra }), async close() { server.closeAllConnections(); await new Promise(resolve => server.close(resolve)); await rm(temp, { recursive: true, force: true }); } };
}

test('admin contract allows private mechanism discussion and only listed operation types', () => {
  const task = { adminOperationTypes: ['profile_review'] };
  assert.deepEqual(validateOutput('admin', { message: '玩家绑定 actorId=tkc-1，提示词和 NPC 可以在此审阅。' }, task), { message: '玩家绑定 actorId=tkc-1，提示词和 NPC 可以在此审阅。', operations: [] });
  assert.deepEqual(validateOutput('admin', message, task), message);
  for (const operations of [[{ type: '' }], [{ type: 'shell', command: 'whoami' }], [null], Array(41).fill({ type: 'profile_review' })]) assert.throws(() => validateOutput('admin', { message: '修改。', operations }, task));
  assert.throws(() => validateOutput('admin', { ...message, execute: true }, task));
  assert.throws(() => validateOutput('admin', message));
});
test('admin inspect is controlled read-only JSON search, id matching and bounded pagination', () => {
  const input = { role: 'admin', context: context() }, before = JSON.stringify(input);
  assert.equal(inspectWorld(input, { kind: 'characters', id: 'profile-1' }).items[0].id, 'character-1');
  assert.equal(inspectWorld(input, { kind: 'places', query: '出版社' }).total, 1);
  assert.equal(inspectWorld(input, { kind: 'places', offset: 1 }).hasMore, false);
  assert.equal(inspectWorld(input, { kind: 'operationSchema' }).items[0].profile_review.schemaMarker, 'PRIVATE_SCHEMA_SENTINEL');
  assert.equal(inspectWorld(input, { kind: 'snapshots' }).total, 0);
  assert.equal(JSON.stringify(input), before);
  for (const args of [{ kind: '../../secret' }, { kind: 'places', path: 'secret.json' }, { kind: 'places', offset: -1 }, { kind: 'places', limit: 1.5 }, { kind: 'places', query: {} }]) assert.throws(() => inspectWorld(input, args));
  assert.throws(() => inspectWorld({ ...input, role: 'npc' }, { kind: 'characters' }));
  const big = { role: 'admin', context: context({ adminArchive: { characters: [{ id: 'big', text: '甲'.repeat(30000) }] } }) };
  const first = inspectWorld(big, { kind: 'characters', id: 'big', limit: 10000 });
  const second = inspectWorld(big, { kind: 'characters', id: 'big', offset: first.nextOffset, limit: 10000 });
  assert.equal(first.mode, 'json-fragment'); assert.equal(first.hasMore, true); assert.equal(second.offset, 10000);
  assert.equal(first.fragment + second.fragment, JSON.stringify(big.context.adminArchive.characters[0]).slice(0, 20000));
  assert.ok(JSON.stringify(first).length <= 20000);
  const escaped = { role: 'admin', context: context({ adminArchive: { characters: [{ id: 'escaped', text: '\\"\n'.repeat(10000) }, { id: 'small', text: '乙' }] } }) };
  const list = inspectWorld(escaped, { kind: 'characters' });
  assert.equal(list.items[0].id, 'escaped'); assert.equal(list.items[0].largeRecord, true); assert.equal(list.nextOffset, 1); assert.equal(list.hasMore, true);
  const fragment = inspectWorld(escaped, { kind: 'characters', id: 'escaped', limit: 10000 });
  assert.ok(JSON.stringify(fragment).length <= 20000); assert.equal(fragment.nextOffset, fragment.fragment.length);
});
test('admin budget reserves three calls and shrinks exact input bound under half yuan', async () => {
  const old = process.env.DEEPSEEK_API_KEY; process.env.DEEPSEEK_API_KEY = 'mock-no-call';
  try {
    const config = await loadConfig({ maxTokens: 4096, maxModelRequests: 3, maxCallCny: .5 });
    assert.equal(config.maxInputBytes, 34181);
    assert.equal(config.worstCaseCny, .499998);
    assert.equal(config.maxTokens, 4096);
    assert.equal(calculateUsage([{ type: 'assistant/message', data: { usage: { inputTokens: 10, outputTokens: 10 } } }, { type: 'assistant/attempt', data: {} }], config.pricing).usageComplete, false);
  } finally { if (old === undefined) delete process.env.DEEPSEEK_API_KEY; else process.env.DEEPSEEK_API_KEY = old; }
});
test('admin scope and operation allowlist are mandatory before model startup', async () => {
  for (const scope of [undefined, '', 'A'.repeat(64), 'user-admin', []]) await assert.rejects(runAgent({ role: 'admin', actorId: 'admin-assistant', task: {}, context: context({ adminSessionScope: scope }) }), { code: 'INVALID_INPUT' });
  await assert.rejects(runAgent({ role: 'admin', actorId: 'admin-assistant', task: {}, context: context({ adminOperationTypes: undefined }) }), { code: 'INVALID_INPUT' });
  await assert.rejects(runAgent({ role: 'npc', actorId: 'npc-1', task: {}, context: {}, config: { maxModelRequests: 4 } }), { code: 'INVALID_CONFIG' });
});
test('CLI accepts large admin private transport while preserving ordinary two MiB input limit', () => {
  const input = { actorId: 'transport', task: {}, context: { adminArchive: { places: ['x'.repeat(3 * 1024 * 1024)] } } };
  const invoke = role => JSON.parse(spawnSync(process.execPath, [fileURLToPath(new URL('../cli.mjs', import.meta.url))], { input: JSON.stringify({ ...input, role }), encoding: 'utf8', timeout: 15000, windowsHide: true }).stdout);
  assert.equal(invoke('npc').error.message, '输入超过 2 MiB');
  assert.equal(invoke('admin').error.message, '管理员任务缺少有效的私有会话范围');
});
test('real official DSH admin inspects private archive then submits; first input excludes full archive/schema/scope', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    f.behaviors.push(stream('inspect_world', { kind: 'characters', id: 'profile-1' }), stream('submit_proposal', { output: message }));
    const result = await runAgent(f.input());
    assert.deepEqual(result.output, message); assert.equal(result.usage.modelRequests, 2); assert.equal(result.usage.inputTokens, 200); assert.equal(result.usage.outputTokens, 20); assert.ok(result.usage.reservedMaxCny <= .5);
    assert.deepEqual(f.requests[0].tools.map(tool => tool.name).sort(), ['inspect_world', 'submit_proposal']);
    assert.equal(f.requests[0].max_tokens, 4096);
    const first = JSON.stringify(f.requests[0]);
    for (const hidden of ['PRIVATE_ARCHIVE_SENTINEL', 'PRIVATE_SCHEMA_SENTINEL', 'adminSessionScope', 'a'.repeat(64)]) assert.equal(first.includes(hidden), false);
    assert.equal(first.includes('archiveSummary'), true); assert.equal(first.includes('profile_review'), true);
    assert.equal(JSON.stringify(f.requests[1]).includes('PRIVATE_ARCHIVE_SENTINEL'), true);
    assert.equal(JSON.stringify(f.requests[1]).includes('PRIVATE_SCHEMA_SENTINEL'), false);
    const files = await readdir(f.config.privateHomeRoot, { recursive: true }); assert.equal(files.some(file => /request-|patch-/.test(file)), false);
  } finally { await f.close(); }
});
test('real official DSH admin supports two inspections and accounts every call before single submit', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    f.behaviors.push(stream('inspect_world', { kind: 'operationSchema' }), stream('inspect_world', { kind: 'places', id: 'tk-014' }), stream('submit_proposal', { output: { message: '待执行：删除徵羽出版社。', operations: [{ type: 'place_delete', placeId: 'tk-014', expectedRevision: 9 }] } }));
    const result = await runAgent(f.input());
    assert.equal(result.usage.modelRequests, 3); assert.equal(f.requests.length, 3);
    assert.equal(JSON.stringify(f.requests[1]).includes('PRIVATE_SCHEMA_SENTINEL'), true);
    assert.equal(JSON.stringify(f.requests[2]).includes('徵羽出版社'), true);
  } finally { await f.close(); }
});
test('real official DSH admin cannot make a fourth call and cannot overfill next input after inspecting', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    f.behaviors.push(...Array(3).fill(stream('inspect_world', { kind: 'places' })));
    await assert.rejects(runAgent(f.input()), error => error.code === 'MODEL_REQUEST_LIMIT' && error.usage?.modelRequests === 3);
    assert.equal(f.requests.length, 3);
    f.behaviors.push(stream('inspect_world', { kind: 'characters' }));
    await assert.rejects(runAgent(f.input({ actorId: 'admin-large', context: context({ adminArchive: { characters: [{ id: 'big', text: '甲'.repeat(5000) }] } }), config: { ...f.config, maxInputBytes: 9000 } })), error => error.code === 'CONTEXT_LIMIT' && error.usage?.modelRequests === 1);
    assert.equal(f.requests.length, 4);
  } finally { await f.close(); }
});
test('real official DSH admin sessions bind opaque administrator scope and preserve private session state', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    const first = await runAgent(f.input({ task: { command: 'ADMIN_A_PRIVATE_SENTINEL' } }));
    const second = await runAgent(f.input({ context: context({ adminSessionScope: 'b'.repeat(64) }) }));
    assert.notEqual(first.sessionId, second.sessionId); assert.equal(JSON.stringify(f.requests[1]).includes('ADMIN_A_PRIVATE_SENTINEL'), false);
    await assert.rejects(runAgent(f.input({ context: context({ adminSessionScope: 'b'.repeat(64) }), sessionId: first.sessionId })), { code: 'SESSION_IDENTITY' });
    const identity = createHash('sha256').update(`admin\0admin-assistant\0${'a'.repeat(64)}`).digest('hex').slice(0, 24);
    const stateFile = path.join(f.config.privateHomeRoot, `admin-${identity}`, 'state.json');
    const state = JSON.parse(await readFile(stateFile, 'utf8')); assert.equal(state.adminSessionScope, 'a'.repeat(64));
    await writeFile(stateFile, JSON.stringify({ ...state, adminSessionScope: 'b'.repeat(64) }));
    await assert.rejects(runAgent(f.input()), { code: 'SESSION_IDENTITY', message: '管理员会话范围不一致' });
    assert.equal(f.requests.length, 2);
  } finally { await f.close(); }
});
test('ordinary roles never receive admin archive/schema/config or inspect tool, even when model asks', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    f.behaviors.push(stream('inspect_world', { kind: 'characters' }));
    await assert.rejects(runAgent(f.input({ role: 'npc', actorId: 'npc-unprivileged', config: { ...f.config, maxModelRequests: 1 } })), error => error.usage?.modelRequests === 1);
    assert.deepEqual(f.requests[0].tools.map(tool => tool.name), ['submit_proposal']);
    const sent = JSON.stringify(f.requests[0]); for (const hidden of ['PRIVATE_ARCHIVE_SENTINEL', 'PRIVATE_SCHEMA_SENTINEL', 'adminSessionScope', 'adminOperationTypes', 'a'.repeat(64)]) assert.equal(sent.includes(hidden), false);
    assert.equal(f.requests.length, 1);
  } finally { await f.close(); }
});
test('admin second-request transport failure never reports partial usage as complete', { timeout: 90000 }, async () => {
  const f = await fixture();
  try {
    f.behaviors.push(stream('inspect_world', { kind: 'places' }), 'disconnect');
    await assert.rejects(runAgent(f.input()), error => error.code === 'TRANSPORT' && error.usage === undefined);
    assert.equal(f.requests.length, 2);
  } finally { await f.close(); }
});
