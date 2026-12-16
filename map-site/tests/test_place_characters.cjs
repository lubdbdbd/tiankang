#!/usr/bin/env node
'use strict';
const assert = require('node:assert/strict');
const {relatedToPlace, createStore, createPanel} = require('../public/place-characters.js');

const written = {id: 'character-001', name: '甲', profileCount: 2, placeIds: ['tk-001', 'tk-002']};
const custom = {id: 'custom-1', name: '<img src=x onerror=alert(1)>', profileCount: 1, placeIds: ['tk-001']};
const unwritten = {id: 'character-002', name: '乙', profileCount: 0, placeIds: ['tk-001']};
const elsewhere = {id: 'character-003', name: '丙', profileCount: 1, placeIds: ['tk-003']};
const catalogue = [written, custom, unwritten, elsewhere];
const deferred = () => { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return {promise, resolve, reject}; };
const response = (characters = catalogue) => ({ok: true, json: async () => ({characters})});
let checks = 0;
async function test(name, work) { await work(); checks++; console.log('PASS ' + name); }

class Element {
  constructor(tag) { this.tagName = tag; this.children = []; this.attributes = new Map(); this.hidden = false; this.textContent = ''; }
  setAttribute(key, value) { this.attributes.set(key, value); }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
}
const document = {createElement: tag => new Element(tag)};
const links = section => section.children.filter(child => child.tagName === 'a');

(async () => {
  await test('only written characters appear at their linked places, including custom and multi-place characters', () => {
    assert.deepEqual(relatedToPlace(catalogue, 'tk-001'), [written, custom]);
    assert.deepEqual(relatedToPlace(catalogue, 'tk-002'), [written]);
    assert.deepEqual(relatedToPlace(catalogue, 'tk-004'), []);
    assert.deepEqual(relatedToPlace([{...written, placeIds: null}, {...written, name: null}], 'tk-001'), []);
  });
  await test('concurrent place selections share one authenticated request and cached catalogue', async () => {
    const network = deferred(), requests = [];
    const store = createStore({fetcher: (...args) => { requests.push(args); return network.promise; }});
    const first = store.get('tk-001'), second = store.get('tk-002');
    assert.equal(requests.length, 1);
    assert.equal(requests[0][0], '/api/characters');
    assert.equal(requests[0][1].credentials, 'same-origin');
    assert.equal(requests[0][1].cache, 'no-store');
    network.resolve(response());
    assert.deepEqual(await first, [written, custom]);
    assert.deepEqual(await second, [written]);
    assert.deepEqual(await store.get('tk-003'), [elsewhere]);
    assert.equal(requests.length, 1);
  });
  await test('expired metadata is fetched again so deleted profiles disappear', async () => {
    let time = 0, calls = 0;
    const store = createStore({now: () => time, ttl: 30, fetcher: async () => response(++calls === 1 ? catalogue : [unwritten])});
    assert.equal((await store.get('tk-001')).length, 2);
    time = 31;
    assert.deepEqual(await store.get('tk-001'), []);
    assert.equal(calls, 2);
  });
  await test('an update during an inflight fetch triggers one fresh fetch shared by all waiting places', async () => {
    const network = deferred(); let calls = 0;
    const store = createStore({fetcher: () => ++calls === 1 ? network.promise : Promise.resolve(response([elsewhere]))});
    const old = store.get('tk-001');
    store.invalidate();
    const fresh = store.get('tk-003');
    network.resolve(response());
    assert.deepEqual(await old, []);
    assert.deepEqual(await fresh, [elsewhere]);
    assert.equal(calls, 2);
  });
  await test('HTTP failures and malformed responses are retriable without caching an empty result', async () => {
    let calls = 0;
    const store = createStore({fetcher: async () => {
      if (++calls === 1) return {ok: false, status: 503};
      if (calls === 2) return {ok: true, json: async () => ({characters: null})};
      return response();
    }});
    await assert.rejects(store.get('tk-001'), error => error.status === 503);
    await assert.rejects(store.get('tk-001'), /角色读取失败/);
    assert.equal((await store.get('tk-001')).length, 2);
    assert.equal(calls, 3);
  });
  await test('a stale failed request cannot discard an update queued while it was pending', async () => {
    const network = deferred(); let calls = 0;
    const store = createStore({fetcher: () => ++calls === 1 ? network.promise : Promise.resolve(response())});
    const old = store.get('tk-001');
    store.invalidate();
    network.reject(new Error('offline'));
    assert.equal((await old).length, 2);
    assert.equal(calls, 2);
  });
  await test('related links use text nodes and direct keyboard-accessible character detail URLs', async () => {
    const panel = createPanel({document, store: {get: async () => [written, custom]}}), container = new Element('div');
    await panel.open('tk-001', container);
    const section = container.children[0];
    assert.equal(section.hidden, false);
    assert.equal(section.attributes.get('aria-busy'), 'false');
    assert.equal(section.children[0].textContent, '相关角色');
    assert.deepEqual(links(section).map(link => link.href), ['/characters.html#character-001', '/characters.html#custom-1']);
    assert.equal(links(section)[1].textContent, custom.name);
    assert.equal(links(section)[1].children.length, 0);
    assert.equal(links(section)[0].attributes.get('aria-label'), '查看角色：甲');
  });
  await test('empty related sections are hidden', async () => {
    const panel = createPanel({document, store: {get: async () => []}}), container = new Element('div');
    await panel.open('tk-004', container);
    assert.equal(container.children[0].hidden, true);
  });
  await test('rapid selection cannot replace the new place panel with a slow earlier response', async () => {
    const first = deferred(), second = deferred(), container = new Element('div');
    const panel = createPanel({document, store: {get: id => id === 'tk-001' ? first.promise : second.promise}});
    const old = panel.open('tk-001', container), latest = panel.open('tk-003', container);
    second.resolve([elsewhere]); await latest;
    const latestSection = container.children[1];
    first.resolve([written]); await old;
    assert.deepEqual(links(latestSection).map(link => link.textContent), ['丙']);
    assert.equal(links(container.children[0]).length, 0);
  });
  await test('closing details prevents later completion or authentication redirects', async () => {
    const network = deferred(), container = new Element('div'); let redirects = 0;
    const panel = createPanel({document, store: {get: () => network.promise}, onUnauthorized: () => redirects++});
    const pending = panel.open('tk-001', container);
    panel.close();
    network.reject(Object.assign(new Error('expired'), {status: 401}));
    await pending;
    assert.equal(redirects, 0);
    assert.equal(links(container.children[0]).length, 0);
  });
  await test('visible authentication expiry invokes the existing login flow', async () => {
    const container = new Element('div'); let redirects = 0;
    const panel = createPanel({document, store: {get: async () => { throw Object.assign(new Error('expired'), {status: 401}); }}, onUnauthorized: () => redirects++});
    await panel.open('tk-001', container);
    assert.equal(redirects, 1);
    assert.equal(container.children[0].hidden, true);
  });
  await test('inline retry restores failed data and forced refresh removes deleted character links', async () => {
    const container = new Element('div'); let calls = 0, invalidations = 0;
    const panel = createPanel({document, store: {
      invalidate: () => invalidations++,
      get: async () => { if (++calls === 1) throw new Error('offline'); return calls === 2 ? [written] : []; },
    }});
    await panel.open('tk-001', container);
    const section = container.children[0], retry = section.children.find(child => child.tagName === 'button');
    assert.equal(retry.textContent, '重新读取');
    assert.equal(section.attributes.get('aria-busy'), 'false');
    await retry.onclick();
    assert.equal(links(section).length, 1);
    await panel.refresh();
    assert.equal(invalidations, 1);
    assert.equal(section.hidden, true);
    assert.equal(links(section).length, 0);
  });
  await test('multiple live updates during a place load render the latest shared fetch exactly once', async () => {
    const first = deferred(), second = deferred(), container = new Element('div'); let calls = 0;
    const store = createStore({fetcher: () => ++calls === 1 ? first.promise : second.promise});
    const panel = createPanel({document, store});
    const initial = panel.open('tk-001', container), updated = panel.refresh(), newest = panel.refresh();
    first.resolve(response());
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(calls, 2);
    second.resolve(response([{...written, name: '更新后的角色'}]));
    await Promise.all([initial, updated, newest]);
    const section = container.children[0];
    assert.deepEqual(links(section).map(link => link.textContent), ['更新后的角色']);
    assert.equal(section.attributes.get('aria-busy'), 'false');
    assert.equal(calls, 2);
  });
  console.log(`Related character checks passed: ${checks} cases.`);
})().catch(error => { console.error(error); process.exitCode = 1; });
