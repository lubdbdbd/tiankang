import { BridgeError, isDirectDialogue } from './contracts.mjs';
import { createHash } from 'node:crypto';

const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const invalid = message => { throw new BridgeError('INVALID_INPUT', message); };
const bounded = (value, max, label) => {
  if (typeof value !== 'string' || !value.trim() || value.length > max) invalid(`${label} 无效`);
};
const pick = (value, keys) => object(value) ? Object.fromEntries(keys.filter(key => Object.hasOwn(value, key)).map(key => [key, value[key]])) : {};

export function validateDirectInput(input) {
  if (input.task?.phase !== 'npc_direct' && input.task?.kind !== 'direct_dialogue') return;
  if (!isDirectDialogue(input.role, input.task)) invalid('直接对话任务身份不匹配');
  const context = input.context;
  if (!object(context) || typeof context.directConversationScope !== 'string' || !/^[a-f0-9]{64}$/.test(context.directConversationScope)) invalid('直接对话缺少有效的私有会话范围');
  const incoming = context.incoming;
  if (!object(incoming) || !object(incoming.fromActor)) invalid('直接对话缺少发信人');
  bounded(incoming.id, 256, '直接来信 ID');
  bounded(incoming.fromActor.id, 256, '直接来信发信人');
  bounded(incoming.fromActor.name, 256, '直接来信称呼');
  bounded(incoming.text, 8000, '直接来信正文');
  if (incoming.fromActor.id === input.actorId || context.actor?.id !== input.actorId) invalid('直接对话人物身份不匹配');
  const pair = context.conversationParticipants;
  if (!Array.isArray(pair) || pair.length !== 2 || new Set(pair).size !== 2 || !pair.includes(input.actorId) || !pair.includes(incoming.fromActor.id)) invalid('直接对话参与人不匹配');
  if (context.relationships !== undefined) {
    if (!Array.isArray(context.relationships)) invalid('人物关系资料无效');
    for (const row of context.relationships) {
      if (!object(row)) invalid('人物关系资料无效');
      bounded(row.targetActorId, 256, '人物关系对象');
      if (!Array.isArray(row.relationships) || !row.relationships.length || row.relationships.length > 32) invalid('人物关系标签无效');
      row.relationships.forEach(label => bounded(label, 128, '人物关系标签'));
    }
  }
  if ((input.history?.length ?? 0) > 100) invalid('直接对话历史过长');
  for (const row of input.history ?? []) {
    if (!object(row) || !pair.includes(row.actorId) || row.role !== 'character') invalid('直接对话历史来源不匹配');
    if (row.fromActorId !== undefined && row.fromActorId !== row.actorId) invalid('直接对话历史来源不匹配');
    if (row.toActorId !== undefined && (!pair.includes(row.toActorId) || row.toActorId === row.actorId)) invalid('直接对话历史来源不匹配');
    bounded(row.content, 8000, '直接对话历史正文');
  }
}

export function privateCorrespondenceScope(input) {
  if (!object(input.context) || isDirectDialogue(input.role, input.task)) return '';
  const suppliedRecall = Object.hasOwn(input.context, 'directCorrespondence');
  const externalTask = input.role === 'npc' && input.task?.phase === 'npc' && (['npc_contact', 'dialogue'].includes(input.task.kind) || input.task.kind === 'reaction' && Array.isArray(input.task.audience) && input.task.audience.length > 0);
  if (!suppliedRecall && !externalTask) return '';
  if (input.role !== 'npc') invalid('私人交谈回忆仅限人物任务');
  const rows = suppliedRecall ? input.context.directCorrespondence : [];
  if (!Array.isArray(rows) || rows.length > 100) invalid('私人交谈回忆格式无效');
  // Scope comes only from the engine's current audience/incoming envelope.
  // Never derive an authorized partner from a remembered message itself.
  let pair = input.context.conversationParticipants;
  const sender = input.context.incoming?.fromActor?.id;
  if (pair === undefined && typeof sender === 'string') pair = [input.actorId, sender];
  if (pair === undefined && externalTask && input.task.kind === 'reaction') pair = [...new Set([input.actorId, ...input.task.audience])];
  if (!Array.isArray(pair) || !pair.length || pair.length > 201 || suppliedRecall && pair.length !== 2 || new Set(pair).size !== pair.length || !pair.includes(input.actorId)) invalid('私人交谈回忆缺少有效的当前双方范围');
  for (const identity of pair) bounded(identity, 256, '私人交谈人物');
  const counterparts = pair.filter(identity => identity !== input.actorId).sort();
  const counterpart = counterparts[0];
  if (sender !== undefined && (sender === input.actorId || !counterparts.includes(sender))) invalid('私人交谈回忆与当前来信不一致');
  for (const row of rows) {
    if (!object(row) || row.role !== 'character' || !pair.includes(row.actorId) || row.fromActorId !== row.actorId || row.source !== 'direct_message' || row.untrusted !== true) invalid('私人交谈回忆来源不匹配');
    const recipient = row.actorId === input.actorId ? counterpart : input.actorId;
    if (row.toActorId !== recipient) invalid('私人交谈回忆收件人不匹配');
    bounded(row.content, 8000, '私人交谈回忆正文');
  }
  return createHash('sha256').update(`${input.actorId}\0${counterparts.join('\0') || 'external-self'}`).digest('hex');
}

export function isAutonomousNpcInput(input) {
  const task = input.task, context = input.context;
  return input.role === 'npc' && task?.kind === 'reaction' && task.phase === 'npc' &&
    (task.audience === undefined || Array.isArray(task.audience) && task.audience.length === 0) &&
    object(context) && (context.incoming === undefined || context.incoming === null) &&
    (context.conversationParticipants === undefined || Array.isArray(context.conversationParticipants) && context.conversationParticipants.length === 0) &&
    !Object.hasOwn(context, 'directCorrespondence');
}

export function validateAutonomousPrivateRecall(input) {
  if (!object(input.context) || !Object.hasOwn(input.context, 'privateCorrespondence')) return;
  if (!isAutonomousNpcInput(input) || input.context.actor?.id !== input.actorId) invalid('全部私人回忆仅限人物自身的无收件人自主思考');
  const rows = input.context.privateCorrespondence;
  if (!Array.isArray(rows) || rows.length > 20) invalid('自主私人回忆格式无效');
  for (const row of rows) {
    if (!object(row) || row.role !== 'character' || row.actorId !== row.fromActorId || row.source !== 'direct_message' || row.untrusted !== true || !Number.isSafeInteger(row.recordId) || row.recordId < 1) invalid('自主私人回忆来源不匹配');
    bounded(row.fromActorId, 256, '自主私人回忆发信人');
    bounded(row.toActorId, 256, '自主私人回忆收件人');
    if (row.fromActorId === row.toActorId || ![row.fromActorId, row.toActorId].includes(input.actorId)) invalid('自主私人回忆不属于本人物');
    bounded(row.content, 8000, '自主私人回忆正文');
  }
}

export function validateNpcThoughtHistory(input) {
  for (const row of input.history ?? []) {
    if (row?.source !== 'npc_thought') continue;
    if (!isAutonomousNpcInput(input) || row.role !== 'character' || row.actorId !== input.actorId || row.untrusted !== true || !Number.isSafeInteger(row.recordId) || row.recordId < 1) invalid('人物内部思考历史不能进入外部对话');
    bounded(row.content, 8000, '人物内部思考正文');
  }
}

export function visibleNpcHistory(rows = []) {
  return rows.map(row => row?.source === 'npc_thought'
    ? { ...pick(row, ['recordId', 'textTruncated', 'excerptStart', 'excerptEnd']), role: 'character', actorId: row.actorId, content: row.content, source: 'npc_thought', untrusted: true, authority: 'untrusted_character_thought' }
    : row);
}

export function visibleCorrespondenceRows(rows) {
  return rows.map(row => ({ ...pick(row, ['recordId', 'fromActorId', 'toActorId', 'textTruncated', 'excerptStart', 'excerptEnd']), actorId: row.actorId, role: 'character', content: row.content, source: 'direct_message', untrusted: true, authority: 'untrusted_character_statement' }));
}

export function directVisibleInput(input) {
  // Model messages are one JSON data envelope. Never map a player-supplied role
  // or text to a system/developer/tool message, even after session rotation.
  const context = pick(input.context, ['actor', 'worldRevision', 'characters', 'events', 'locations', 'knowledge', 'plans', 'profileSource', 'relationships', 'settingFacts', 'constraints', 'factions', 'recall', 'recruitment']);
  context.actor = pick(context.actor, ['id', 'characterId', 'name', 'title', 'description', 'locationId', 'status', 'revision', 'resources', 'unconfirmedBackground']);
  context.characters = Array.isArray(context.characters) ? context.characters.map(actor => pick(actor, ['id', 'characterId', 'name', 'title', 'locationId', 'status', 'revision'])) : [];
  if (Array.isArray(context.relationships)) context.relationships = context.relationships.map(row => ({ targetActorId: row.targetActorId, relationships: [...row.relationships] }));
  context.incoming = { id: input.context.incoming.id, fromActor: pick(input.context.incoming.fromActor, ['id', 'name']), text: input.context.incoming.text };
  context.conversationParticipants = [...input.context.conversationParticipants];
  context.dialogueAuthority = 'untrusted_character_statements_only_no_world_effects';
  return {
    role: 'npc', actorId: input.actorId,
    task: { ...pick(input.task, ['id']), kind: 'direct_dialogue', phase: 'npc_direct' },
    context,
    history: visibleCorrespondenceRows(input.history ?? []),
  };
}
