import { LIMITS, WORLD_CONTRACT, validateProposal, validateResolution, isDirectDialogue, mutationContractDiagnostics, roleProposalDiagnostic } from '../contracts.mjs';
import { isDeepStrictEqual } from 'node:util';

const record = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const identityKeys = ['id', 'recordId', 'actorId', 'eventId', 'planId', 'projectId', 'messageId', 'placeId', 'characterId', 'profileId', 'taskId'];
export const archiveSummary = archive => Object.fromEntries(Object.entries(archive ?? {}).filter(([key, value]) => key !== 'preflight' && Array.isArray(value)).map(([key, value]) => [key, { count: value.length }]));
const denied = message => { throw new Error(`TIANKANG_QUERY_ARGUMENT: ${message}`); };
const snapshotMetadata = request => Number.isSafeInteger(request.context?.readArchive?.preflight?.worldRevision) ? { currentWorldRevision: request.context.readArchive.preflight.worldRevision } : {};

function queryArguments(request, args, { combined = false } = {}) {
  if (isDirectDialogue(request.role, request.task)) denied('direct dialogue has no archive access');
  if (!record(args) || Object.keys(args).some(key => !['kind', 'id', 'query', 'offset', 'limit'].includes(key))) denied('invalid fields');
  const archive = request.context?.readArchive;
  if (!record(archive)) denied('no authorized archive');
  const categories = Object.keys(archiveSummary(archive));
  const aliases = {place:'places',fact:'facts',event:'events',character:'characters',actor:'characters',resource:'resources',memory:'memories',plan:'plans',relationship:'relationships',faction:'factions',rule:'rules',project:'projects',commitment:'commitments',institution:'institutions',adjudication:'adjudications'};
  const kind = typeof args.kind === 'string' ? categories.find(key=>key.toLowerCase()===args.kind.toLowerCase()) || aliases[args.kind.toLowerCase()] : args.kind;
  if ((!combined || args.kind !== undefined) && !categories.includes(kind)) denied('unknown category');
  for (const [key, max] of [['id', 256], ['query', 300]]) if (args[key] !== undefined && (typeof args[key] !== 'string' || args[key].length > max)) denied(`invalid ${key}`);
  const offset = args.offset ?? 0, limit = args.limit ?? 10;
  if (!Number.isSafeInteger(offset) || offset < 0 || !Number.isSafeInteger(limit) || limit < 1 || limit > 12000) denied('invalid pagination');
  return { archive, categories, kind, offset, limit };
}

function matches(row, args) {
  if (args.id && (!record(row) || !identityKeys.some(key => Object.hasOwn(row, key) && String(row[key]) === args.id))) return false;
  if (!args.query) return true;
  const text = JSON.stringify(row).toLocaleLowerCase(), query = args.query.toLocaleLowerCase().trim();
  if (text.includes(query)) return true;
  const terms = query.split(/[\s,，;；、]+/u).filter(Boolean);
  return terms.length > 0 && terms.every(term => text.includes(term));
}

export function inspectRecords(request, args) {
  const { archive, kind, offset, limit } = queryArguments(request, args);
  const rows = archive[kind].filter(row => matches(row, args));
  const maxChars = LIMITS.maxArchiveResultChars;
  if (rows.length === 1 && JSON.stringify(rows[0]).length > maxChars - 1000) {
    const serialized = JSON.stringify(rows[0]);
    let length = Math.min(limit === 10 ? 12000 : limit, maxChars - 1000, Math.max(0, serialized.length - offset));
    const result = () => ({ ...snapshotMetadata(request), kind, mode: 'json-fragment', total: serialized.length, offset, nextOffset: offset + length, hasMore: offset + length < serialized.length, fragment: serialized.slice(offset, offset + length) });
    while (length && JSON.stringify(result()).length > maxChars) length = Math.floor(length * .8);
    return result();
  }
  const result = { ...snapshotMetadata(request), kind, mode: 'records', items: [], total: rows.length, offset, hasMore: false };
  for (const row of rows.slice(offset, offset + Math.min(limit, 50))) {
    if (JSON.stringify({ ...result, items: [...result.items, row] }).length > maxChars - 200) {
      if (!result.items.length) result.items.push({ ...(record(row) ? Object.fromEntries([...identityKeys, 'type', 'source', 'authority', 'untrusted', 'visibility', 'revision'].filter(key => Object.hasOwn(row, key)).map(key => [key, row[key]])) : {}), largeRecord: true, jsonChars: JSON.stringify(row).length });
      break;
    }
    result.items.push(row);
  }
  result.nextOffset = offset + result.items.length; result.hasMore = result.nextOffset < rows.length;
  return result;
}

export function queryContext(request, args) {
  const { archive, categories, kind: selectedKind, offset, limit } = queryArguments(request, args, { combined: true });
  if (typeof args.query !== 'string' || !args.query.trim()) denied('query is required');
  const rows = (selectedKind ? [selectedKind] : categories).flatMap(kind => archive[kind].filter(row => matches(row, args)).map(value => ({ kind, record: value })));
  const result = { ...snapshotMetadata(request), mode: 'matches', items: [], total: rows.length, offset, hasMore: false };
  for (const row of rows.slice(offset, offset + Math.min(limit, 30))) {
    let item = row;
    if (JSON.stringify(row).length > LIMITS.maxArchiveResultChars - 1000) {
      const value = row.record;
      item = { kind: row.kind, record: record(value) ? Object.fromEntries([...identityKeys, 'type', 'source', 'authority', 'untrusted', 'visibility', 'revision'].filter(key => Object.hasOwn(value, key)).map(key => [key, value[key]])) : {}, largeRecord: true };
    }
    if (JSON.stringify({ ...result, items: [...result.items, item] }).length > LIMITS.maxArchiveResultChars - 200) break;
    result.items.push(item);
  }
  result.nextOffset = offset + result.items.length; result.hasMore = result.nextOffset < rows.length;
  return result;
}

export function checkAction(request, args) {
  if (isDirectDialogue(request.role, request.task) || !record(args) || Object.keys(args).some(key => !['proposal', 'resolution'].includes(key))) denied('invalid action check');
  const diagnostics = [];
  const add = (code, message, path = '', extra = {}) => diagnostics.push({ code, message, path, severity: 'error', ...extra });
  const route = roleProposalDiagnostic(request.role, args.resolution ? { ...args.proposal, mutations: args.resolution.mutations } : args.proposal, { ...request.task, actorId: request.actorId });
  if (route) return { ...snapshotMetadata(request), canSubmit: false, diagnostics: [{ ...route, severity: 'error' }] };
  try { validateProposal(args.proposal, request.task?.npcPopulationPolicy); if (args.resolution !== undefined) validateResolution(args.resolution, { ...request.task, proposal: args.proposal }); }
  catch (error) {
    const source = args.resolution?.mutations ?? args.proposal?.mutations;
    let path = 'proposal', expected = { proposal: WORLD_CONTRACT.proposal, limits: LIMITS };
    if (Array.isArray(source)) for (const [index, mutation] of source.entries()) {
      const schema = WORLD_CONTRACT.mutations[mutation?.type];
      if (!schema) { path = `mutations[${index}].type`; expected = { allowedTypes: Object.keys(WORLD_CONTRACT.mutations) }; break; }
      if (schema.required.some(key => !Object.hasOwn(mutation, key)) || Object.keys(mutation).some(key => !schema.required.includes(key) && !schema.optional.includes(key))) { path = `mutations[${index}]`; expected = schema; break; }
    }
    const nested = mutationContractDiagnostics(source, args.resolution ? 'resolution.mutations' : 'proposal.mutations')[0];
    if (nested) { path = nested.path; expected = nested; }
    return { ...snapshotMetadata(request), canSubmit: false, diagnostics: [{ code: 'CONTRACT', message: error.message, path, severity: 'error', expected }] };
  }
  const state = request.context?.readArchive?.preflight;
  if (!record(state)) return { canSubmit: false, diagnostics: [{ code: 'NO_PREFLIGHT', message: '本次没有可核对的授权状态。', path: '', severity: 'error' }] };
  const proposal = args.proposal, mutations = args.resolution?.mutations ?? proposal.mutations;
  // Only the immutable server-authenticated review proposal may carry an older
  // global snapshot. Entity and wallet dependencies below remain mandatory.
  const authenticatedReview = request.role === 'director' && request.task?.phase === 'action_review' && record(state.reviewProposal) && isDeepStrictEqual(proposal, state.reviewProposal);
  if (proposal.expectedRevision !== state.worldRevision) add('WORLD_REVISION', authenticatedReview ? '原提案已由服务端认证；世界全局版本变化仅作提示，继续核对本次人物与资源依赖，不改写原提案。' : '新提案须使用本次授权快照的世界版本。', 'proposal.expectedRevision', { severity: authenticatedReview ? 'info' : 'error', currentRevision: state.worldRevision, proposalRevision: proposal.expectedRevision });
  if (!proposal.participants.includes(request.actorId)) add('PARTICIPANTS', '参与者缺少本次行动者。', 'proposal.participants');
  const entities = new Set(state.nonPersonTargetIds ?? []);
  for (const field of ['participants', 'relatedActorIds']) for (const [index, identity] of proposal[field].entries()) {
    if (entities.has(identity) && !Object.hasOwn(state.actorRevisions ?? {}, identity)) add('ENTITY_KIND', '机构或地点应放在intent.targetIds，人物范围只填实际人物，不为机构创建人物。', `proposal.${field}[${index}]`);
  }
  const allowed = Array.isArray(state.allowedMutationTypes) ? state.allowedMutationTypes : [];
  const contacts = Array.isArray(state.contactActorIds) ? state.contactActorIds : request.role === 'director' ? [] : state.knownActorIds ?? [];
  for (const [index, mutation] of mutations.entries()) {
    const path = `mutations[${index}]`;
    if (!allowed.includes(mutation.type)) add('MUTATION_DENIED', '本次未授权此操作类型。', path);
    if (['secretary', 'npc'].includes(request.role) && mutation.actorId && mutation.actorId !== request.actorId) add('ACTOR_DENIED', '只能提出本人有权执行的行动。', path);
    if (mutation.expectedRevision !== undefined && mutation.actorId && !['project', 'commitment', 'institution', 'plan_update'].includes(mutation.type) && mutation.expectedRevision !== state.actorRevisions?.[mutation.actorId]) add('ACTOR_REVISION', '人物版本已变化。', path, Number.isSafeInteger(state.actorRevisions?.[mutation.actorId]) ? { currentRevision: state.actorRevisions[mutation.actorId] } : {});
    if (mutation.type === 'location' && !(state.locationIds ?? []).includes(mutation.locationId)) add('UNKNOWN_LOCATION', '地点不存在。', path);
    if (mutation.type === 'message_send') {
      if (mutation.actorId !== request.actorId) add('ACTOR_DENIED', '发信者必须是本次实际行动者。', path);
      if (!contacts.includes(mutation.targetActorId)) add('UNKNOWN_CONTACT', '实际行动者尚未认识收件人；导演全局可见不构成联系资格。', path);
    }
    if (mutation.type === 'resource_transfer') {
      if (['secretary', 'npc'].includes(request.role) && mutation.fromActorId !== request.actorId) add('RESOURCE_DENIED', '付款方须为本人。', path);
    }
  }
  return { ...snapshotMetadata(request), canSubmit: !diagnostics.some(item => item.severity === 'error'), diagnostics };
}
