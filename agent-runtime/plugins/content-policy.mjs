import { readFileSync } from 'node:fs';

export const CONTENT_POLICY = Object.freeze(JSON.parse(readFileSync(new URL('../content-policy.json', import.meta.url), 'utf8')));
const compact = value => value.normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]/gu, '');
const terms = CONTENT_POLICY.terms.map(compact);
const aliases = CONTENT_POLICY.latinAliases.map(value => new RegExp('(?:^|[^a-z0-9])' + value.toLowerCase() + '(?:$|[^a-z0-9])', 'u'));
const patterns = CONTENT_POLICY.patterns.map(value => new RegExp(value, 'u'));
const opaque = new Set(CONTENT_POLICY.opaqueKeys);

export function containsRestrictedText(value) {
  if (typeof value !== 'string' || !value || value.startsWith('data:image/')) return false;
  const normalized = compact(value);
  return terms.some(term => normalized.includes(term)) || aliases.some(pattern => pattern.test(value.normalize('NFKC').toLowerCase()))
    || patterns.some(pattern => pattern.test(normalized));
}

export function restrictedPayload(value, key = '') {
  if (opaque.has(key)) return false;
  if (typeof value === 'string') return containsRestrictedText(value);
  if (Array.isArray(value)) return value.some(item => restrictedPayload(item));
  return value !== null && typeof value === 'object' && Object.entries(value).some(([name, item]) => restrictedPayload(item, name));
}

export function redactRestricted(value, key = '') {
  if (opaque.has(key)) return value;
  if (typeof value === 'string') return containsRestrictedText(value) ? '【内容已屏蔽】' : value;
  if (Array.isArray(value)) return value.map(item => redactRestricted(item));
  return value !== null && typeof value === 'object'
    ? Object.fromEntries(Object.entries(value).map(([name, item]) => [name, redactRestricted(item, name)])) : value;
}
