#!/usr/bin/env node
'use strict';

// Deterministic component regression tests. No browser, network, packages, or
// real data writes: execute the actual TileMap class with a small fake DOM.
// Run from map-site: node tests/test_frontend_components.cjs
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const crypto = require('node:crypto');

const root = path.resolve(__dirname, '..');
const appSource = fs.readFileSync(path.join(root, 'public', 'app.js'), 'utf8');
const manifest = JSON.parse(fs.readFileSync(path.join(root, 'data', 'map.json'), 'utf8'));
const classStart = appSource.indexOf('class TileMap {');
const classEnd = appSource.indexOf('\nlet db, map', classStart);
assert.ok(classStart >= 0 && classEnd > classStart, 'TileMap class boundaries must be present');
const classSource = appSource.slice(classStart, classEnd);

class FakeClassList {
  constructor(owner) { this.owner = owner; }
  names() { return new Set(this.owner.className.split(/\s+/).filter(Boolean)); }
  contains(name) { return this.names().has(name); }
  add(...names) { const set = this.names(); names.forEach(name => set.add(name)); this.owner.className = [...set].join(' '); }
  remove(...names) { const set = this.names(); names.forEach(name => set.delete(name)); this.owner.className = [...set].join(' '); }
  toggle(name, force) { const value = force === undefined ? !this.contains(name) : Boolean(force); this[value ? 'add' : 'remove'](name); return value; }
}

class FakeElement {
  constructor(tag = 'div') {
    this.tagName = tag.toUpperCase(); this.className = ''; this.classList = new FakeClassList(this);
    this.listeners = new Map(); this.children = []; this.dataset = {}; this.style = {};
    this.hidden = false; this.clientWidth = 0; this.clientHeight = 0; this.rect = {left: 0, top: 0};
    this.capturedPointers = []; this.textContent = ''; this.parentElement = null;
  }
  addEventListener(name, fn, options) { const list = this.listeners.get(name) || []; list.push({fn, options}); this.listeners.set(name, list); }
  removeEventListener(name, fn) { this.listeners.set(name,(this.listeners.get(name)||[]).filter(item=>item.fn!==fn)); }
  dispatch(name, fields = {}) {
    const event = {target: this, defaultPrevented: false, propagationStopped: false,
      preventDefault() { this.defaultPrevented = true; }, stopPropagation() { this.propagationStopped = true; }, ...fields};
    for (const {fn} of this.listeners.get(name) || []) fn(event);
    return event;
  }
  closest(selector) {
    return selector.split(',').some(part => {
      part=part.trim();
      if(part.startsWith('.'))return this.classList.contains(part.slice(1));
      const data=part.match(/^\[data-([\w-]+)(?:="([^"]+)")?\]$/);
      if(data){const key=data[1].replace(/-([a-z])/g,(_,letter)=>letter.toUpperCase());return data[2]===undefined?key in this.dataset:this.dataset[key]===data[2];}
      return false;
    })
      ? this : this.parentElement?.closest(selector) || null;
  }
  contains(element) { return element===this||this.children.some(child=>child.contains(element)); }
  append(...elements) { for (const element of elements) { element.parentElement = this; this.children.push(element); } }
  replaceChildren(...elements) { this.children = []; this.append(...elements); }
  getBoundingClientRect() { return {...this.rect, width: this.clientWidth, height: this.clientHeight, right: this.rect.left + this.clientWidth, bottom: this.rect.top + this.clientHeight}; }
  showModal() { this.open = true; }
  close() { this.open = false; }
  setPointerCapture(id) { this.capturedPointers.push(id); }
  setAttribute(name, value) { this[name] = String(value); }
}

function environment({width = 1618, height = 992, dpr = 2, entries = []} = {}) {
  const nodes = new Map();
  for (const id of ['viewport', 'map', 'hotspots', 'detail', 'tooltip', 'zoom-label', 'tile-status', 'loading', 'zoom-in', 'zoom-out', 'reset', 'actual']) nodes.set(id, new FakeElement(id === 'map' ? 'canvas' : 'div'));
  const host = nodes.get('viewport'); host.clientWidth = width; host.clientHeight = height; host.rect = {left: 12, top: 40};
  const canvas = nodes.get('map'); canvas.parentElement = host;
  const bitmap={clears:0,painted:false};
  for(const dimension of ['width','height']){
    let value=0;
    Object.defineProperty(canvas,dimension,{get:()=>value,set:next=>{value=next;bitmap.clears++;bitmap.painted=false;}});
  }
  const drawing = {draws: 0, setTransform() {}, fillRect() {}, drawImage() { this.draws++;bitmap.painted=true; }};
  canvas.getContext = () => drawing;
  nodes.get('detail').className = 'detail'; nodes.get('detail').hidden = true; nodes.get('detail').clientWidth = width; nodes.get('detail').rect.left = host.rect.left;
  nodes.get('tooltip').className = 'tooltip'; nodes.get('tooltip').hidden = true;
  const raf = [], pending = [], imageStats = {loads: 0, clears: 0, clearErrors: 0, repeatedErrors: 0};
  let tick = 0, map, minimumActive = Infinity;
  class FakeImage {
    constructor() { this.complete = false; this.naturalWidth = 0; this.onload = null; this.onerror = null; this._src = ''; }
    set src(value) {
      this._src = value;
      if (value === '') {
        imageStats.clears++; this.complete = false; this.naturalWidth = 0;
        // Some Image shims/platforms report abort as an error. Deliberately
        // allow synchronous errors on src='' to test callback cleanup.
        if (this.onerror) { imageStats.clearErrors++; this.onerror({type: 'error', target: this}); }
      } else { imageStats.loads++; pending.push({image: this, src: value}); }
    }
    get src() { return this._src; }
  }
  const calls = {tooltip: [], hideTooltip: 0, selected: []};
  const context = vm.createContext({
    drawMapLayers() {},
    Image: FakeImage, ResizeObserver: class { constructor(fn) { this.fn = fn; } observe() {} },
    document: {querySelector: selector => nodes.get(selector.replace(/^#/, '')) || null, createElement: tag => new FakeElement(tag)},
    $: selector => nodes.get(selector.replace(/^#/, '')) || null,
    devicePixelRatio: dpr, performance: {now: () => ++tick}, requestAnimationFrame: fn => { raf.push(fn); return raf.length; },
    selected: null, db: {revision: 1},
    hideTooltip: () => { calls.hideTooltip++; nodes.get('tooltip').hidden = true; },
    showTooltip: (...args) => calls.tooltip.push(args), selectEntry: (...args) => calls.selected.push(args),
  });
  vm.runInContext(classSource + '\nglobalThis.TileMapUnderTest = TileMap;', context, {filename: 'public/app.js:TileMap'});
  map = new context.TileMapUnderTest(manifest, entries); context.map = map;
  function activeCheck() { minimumActive = Math.min(minimumActive, map.activeLoads); assert.ok(map.activeLoads >= 0 && map.activeLoads <= 6, `activeLoads outside [0,6]: ${map.activeLoads}`); }
  function frame() { const fn = raf.shift(); if (!fn) return false; fn(++tick); activeCheck(); return true; }
  function frames(limit = 1000) { let count = 0; while (raf.length) { assert.ok(count++ < limit, 'animation frames did not settle'); frame(); } return count; }
  function completeNext({filter = () => true, repeatedError = true} = {}) {
    const index = pending.findIndex(filter); if (index < 0) return false;
    const [{image}] = pending.splice(index, 1); const success = image.onload, error = image.onerror;
    image.complete = true; image.naturalWidth = 512;
    if (success) success({type: 'load', target: image}); activeCheck();
    // Preserve a previously queued error callback so the real settled guard,
    // not just setting onerror=null, must prevent a second completion.
    if (repeatedError && error) { imageStats.repeatedErrors++; error({type: 'error', target: image}); activeCheck(); }
    return true;
  }
  function settle(limit = 10000) {
    let steps = 0;
    while (raf.length || pending.length) { assert.ok(steps++ < limit, 'image/frame queues did not settle'); frames(); completeNext(); }
    assert.equal(map.activeLoads, 0); return steps;
  }
  function view(value) { map.fitted = false; map.set({...value}, false); }
  function pointer(name, id, x, y, target = canvas) { return host.dispatch(name, {pointerId: id, pointerType: 'touch', clientX: host.rect.left + x, clientY: host.rect.top + y, target}); }
  function button(id) {
    // Use the real button assignment from init(), without invoking init or
    // replacing the implementation under test with an imitation.
    const marker = `$('#${id}').onclick=`; const start = appSource.indexOf(marker);
    assert.ok(start >= 0, `real #${id} binding not found`);
    const end = appSource.indexOf(';', start);
    vm.runInContext(appSource.slice(start, end + 1), context, {filename: `public/app.js:button-${id}`});
    assert.equal(typeof nodes.get(id).onclick, 'function'); nodes.get(id).onclick();
  }
  return {map, host, canvas, nodes, raf, pending, calls, imageStats, bitmap, drawing, frame, frames, completeNext, settle, view, pointer, button, get minimumActive() { return minimumActive; }};
}

const close = (actual, expected, message, tolerance = 1e-9) => assert.ok(Math.abs(actual - expected) <= tolerance, `${message}: expected ${expected}, got ${actual}`);
function diagnostics(env) { const m = env.map; return {level: m.level, visible: m.visibleTiles, ready: m.readyTiles, cache: m.cache.size, cacheBudget: m.maxCache, requests: m.stats.tileRequests, maxActive: m.stats.maxActive, minimumActive: env.minimumActive}; }
function assertStable(env) {
  const m = env.map; assert.equal(m.readyTiles, m.visibleTiles, 'all currently visible tiles must become ready');
  assert.ok(m.cache.size <= 128); assert.ok(m.cache.size <= m.maxCache); assert.ok(m.stats.maxActive <= 6);
  assert.equal(m.stats.tileErrors, 0, 'late callbacks must not introduce tile failures');
  const requests = m.stats.tileRequests;
  for (let i = 0; i < 12; i++) { m.schedule(); env.settle(); assert.equal(m.readyTiles, m.visibleTiles); assert.equal(m.stats.tileRequests, requests, 'stationary map must stop requesting tiles'); }
  return diagnostics(env);
}

const results = [];
function test(name, run) { try { results.push({name, status: 'passed', evidence: run()}); } catch (error) { results.push({name, status: 'failed', error: error.stack || String(error)}); } }

function galleryEnvironment() {
  const doc=new FakeElement('document'),detail=new FakeElement(),body=new FakeElement('body');
  detail.querySelectorAll=()=>detail.children.filter(child=>child.dataset.action==='gallery');
  const helperStart=appSource.indexOf('function bindGalleryPointerGuard('),helperEnd=appSource.indexOf('\nfunction renderDetail()',helperStart);
  assert.ok(helperStart>=0&&helperEnd>helperStart,'actual gallery gesture helper must be present');
  const bindingStart=appSource.indexOf('  const galleryGuard=bindGalleryPointerGuard(d);',helperEnd),bindingEnd=appSource.indexOf('\n}',bindingStart);
  assert.ok(bindingStart>helperEnd&&bindingEnd>bindingStart,'actual detail click and keyboard bindings must be present');
  const context=vm.createContext({document:{
    addEventListener:doc.addEventListener.bind(doc),removeEventListener:doc.removeEventListener.bind(doc),createElement:tag=>new FakeElement(tag),body,
  },d:detail,b:{name:'Fixture',anchors:[]},esc:value=>String(value),map:{focus(){}},closeDetail(){},selectEntry(){}});
  vm.runInContext(appSource.slice(helperStart,helperEnd),context,{filename:'public/app.js:gallery-guard'});
  function render() {
    const image=new FakeElement('img');image.dataset.action='gallery';image.src='/fixture.png';image.alt='Fixture photo';
    detail.replaceChildren(image);image.click=()=>click(image,{detail:0,pointerType:'',pointerId:undefined});
    vm.runInContext('{'+appSource.slice(bindingStart,bindingEnd)+'\n}',context,{filename:'public/app.js:detail-event-bindings'});
    return image;
  }
  function pointer(type,target,id=1,x=170,y=590,pointerType='touch') { return doc.dispatch(type,{target,pointerId:id,pointerType,button:0,clientX:x,clientY:y}); }
  function click(target,fields={}) {const e={target,detail:1,pointerType:'touch',pointerId:1,clientX:170,clientY:590,defaultPrevented:false,propagationStopped:false,preventDefault(){this.defaultPrevented=true;},stopPropagation(){this.propagationStopped=true;},...fields};detail.onclick(e);return e;}
  function key(image,key) {const event={target:image,key,defaultPrevented:false,preventDefault(){this.defaultPrevented=true;}};detail.onkeydown(event);return event;}
  return {doc,detail,body,render,pointer,click,key,overlays:()=>body.children.filter(child=>child.className==='place-image-window').length};
}

test('a newly opened detail image rejects the map tap compatibility click at the same coordinates',()=>{
  const env=galleryEnvironment(),canvas=new FakeElement('canvas');
  // Open the first detail after pointerup, just as TileMap's actual end
  // handler does. The newly mounted image occupies exactly the tap point.
  env.pointer('pointerdown',canvas);env.pointer('pointerup',canvas);
  const image=env.render(),stray=env.click(image);
  assert.equal(stray.defaultPrevented,true);assert.equal(stray.propagationStopped,true);assert.equal(env.overlays(),0);
  env.pointer('pointerdown',image,2);env.pointer('pointerup',image,2);
  assert.equal(env.click(image,{pointerId:2}).defaultPrevented,false);assert.equal(env.overlays(),1,'the very next independent tap must work without waiting');
  assert.equal(env.click(image,{pointerId:2}).defaultPrevented,true,'one completed gesture cannot authorize an extra click');
  return {sameCoordinates:[170,590],strayClickBlocked:true,nextIndependentTapAllowed:true,duplicateClickBlocked:true};
});

test('an embedded location window removes gallery handlers when its map is disposed',()=>{
  const env=galleryEnvironment();env.render();
  assert.equal([...env.doc.listeners.values()].reduce((n,items)=>n+items.length,0),4);
  env.detail.galleryPointerGuard.dispose();
  assert.equal([...env.doc.listeners.values()].reduce((n,items)=>n+items.length,0),0);
  return {removedCaptureHandlers:4};
});

test('directory selection and rerender cannot authorize a click on a new photo',()=>{
  const env=galleryEnvironment(),row=new FakeElement('button');let image=env.render();
  env.pointer('pointerdown',row);env.pointer('pointerup',row);image=env.render();
  assert.equal(env.click(image).defaultPrevented,true);assert.equal(env.overlays(),0);
  // Replacing an image while a finger is already down also invalidates it.
  env.pointer('pointerdown',image,2);image=env.render();env.pointer('pointerup',image,2);
  assert.equal(env.click(image,{pointerId:2}).defaultPrevented,true);assert.equal(env.overlays(),0);
  env.pointer('pointerdown',image,3);env.pointer('pointerup',image,3);env.click(image,{pointerId:3});assert.equal(env.overlays(),1);
  return {directoryTrailingClickBlocked:true,replacedImageBlocked:true,nextPhotoTapAllowed:true};
});

test('gallery gestures reject scroll, pinch, cancellation, and the wrong pointer sequence',()=>{
  const env=galleryEnvironment(),image=env.render();
  env.pointer('pointerdown',image);env.pointer('pointermove',image,1,170,640);env.pointer('pointerup',image,1,170,640);
  assert.equal(env.click(image,{clientY:640}).defaultPrevented,true,'scrolling an image must not open it');
  env.pointer('pointerdown',image,2);env.pointer('pointerdown',image,3,210,590);env.pointer('pointerup',image,3,210,590);env.pointer('pointerup',image,2);
  assert.equal(env.click(image,{pointerId:2}).defaultPrevented,true,'pinch must not become an image click');
  env.pointer('pointerdown',image,4);env.pointer('pointercancel',image,4);env.pointer('pointerup',image,4);
  assert.equal(env.click(image,{pointerId:4}).defaultPrevented,true,'cancelled pointer must not open gallery');
  env.pointer('pointerdown',image,5);env.pointer('pointerup',image,5);
  assert.equal(env.click(image,{pointerId:6}).defaultPrevented,true,'another pointer cannot consume this gesture');
  assert.equal(env.overlays(),0);
  env.pointer('pointerdown',image,7);env.pointer('pointerup',image,7);env.click(image,{pointerId:7});assert.equal(env.overlays(),1);
  return {scrollBlocked:true,pinchBlocked:true,cancelBlocked:true,wrongPointerBlocked:true,nextTapAllowed:true};
});

test('gallery images remain keyboard accessible and permit an ordinary desktop click',()=>{
  const env=galleryEnvironment(),image=env.render();
  assert.equal(image.tabIndex,0);assert.equal(image.role,'button');assert.equal(image.ariaLabel,'Fixture photo');
  assert.equal(env.key(image,'Enter').defaultPrevented,true);assert.equal(env.overlays(),1);
  assert.equal(env.key(image,' ').defaultPrevented,true);assert.equal(env.overlays(),2);
  assert.equal(env.key(image,'ArrowDown').defaultPrevented,false);assert.equal(env.overlays(),2);
  env.pointer('pointerdown',image,1,170,590,'mouse');env.pointer('pointerup',image,1,170,590,'mouse');
  assert.equal(env.click(image,{pointerType:'mouse'}).defaultPrevented,false);assert.equal(env.overlays(),3);
  return {tabFocusable:true,enterOpens:true,spaceOpens:true,unrelatedKeyIgnored:true,desktopClickAllowed:true};
});

test('a map first initialized inside a hidden role picker fits when its viewport becomes visible',()=>{
  const env=environment({width:0,height:0}),m=env.map;
  env.settle();
  assert.equal(m.stats.tileRequests,0,'hidden initialization must not request invalid tile coordinates');
  assert.ok(Number.isFinite(m.v.s)&&m.v.s>0,'hidden initialization must not write a zero or invalid camera scale');
  env.host.clientWidth=390;env.host.clientHeight=600;m.ro.fn();env.settle();
  close(m.v.s,m.min,'first valid viewport must fit the map');
  assert.ok(m.min>0);assert.ok(m.readyTiles>0);assert.equal(env.bitmap.painted,true);
  assert.ok(Number.isFinite(m.v.x)&&Number.isFinite(m.v.y));
  return {initialHiddenRequests:0,visibleScale:m.v.s,readyTiles:m.readyTiles,painted:env.bitmap.painted};
});

test('switching mobile tabs preserves the explored map camera through repeated zero-size notifications',()=>{
  const env=environment({width:390,height:600}),m=env.map;env.settle();env.view({x:-1000,y:-800,s:.45});env.settle();
  const before={v:{...m.v},target:{...m.target},width:env.canvas.width,height:env.canvas.height,clears:env.bitmap.clears};
  for(let index=0;index<3;index++){
    env.host.clientWidth=0;env.host.clientHeight=0;m.ro.fn();env.frames();
    assert.deepEqual({...m.v},before.v);assert.deepEqual({...m.target},before.target);
    assert.equal(env.canvas.width,before.width);assert.equal(env.canvas.height,before.height);
    env.host.clientWidth=390;env.host.clientHeight=600;m.ro.fn();env.settle();
    assert.deepEqual({...m.v},before.v);assert.equal(env.bitmap.painted,true);
  }
  assert.equal(env.bitmap.clears,before.clears,'same-size tab restoration must not clear map pixels');
  return {restorations:3,scale:m.v.s,preservedExploredCamera:true};
});

test('detail-width changes repaint the cleared bitmap before ResizeObserver returns',()=>{
  const env=environment({width:1144,height:824}),m=env.map;env.settle();
  assert.equal(env.bitmap.painted,true,'loaded map fixture needs image pixels');
  const checks=[];
  for(const width of [760,1144,760,1144]){
    const beforeDraws=env.drawing.draws,beforeClears=env.bitmap.clears;
    env.host.clientWidth=width;
    // Calling the registered observer synchronously models its before-paint
    // delivery: no queued animation frame is allowed to repair blank pixels.
    m.ro.fn();
    assert.equal(env.canvas.width,width*2);
    assert.equal(env.bitmap.painted,true,'opening/closing detail left a cleared bitmap until the next animation frame');
    assert.ok(env.drawing.draws>beforeDraws,'resize did not immediately redraw map images');
    assert.equal(env.bitmap.clears-beforeClears,1,'unchanged canvas height should not clear its bitmap again');
    close(m.v.s,m.min,'fitted map retains full-map scale after detail resizing');
    checks.push({width,bitmapPaintedBeforeAnimationFrame:env.bitmap.painted});env.settle();
  }
  const stable={clears:env.bitmap.clears,draws:env.drawing.draws,v:{...m.v},target:{...m.target}};
  m.ro.fn();
  assert.equal(env.bitmap.clears,stable.clears,'same-size observer notification cleared the bitmap');
  assert.equal(env.drawing.draws,stable.draws,'same-size observer notification redrew the map');
  assert.deepEqual({...m.v},stable.v);assert.deepEqual({...m.target},stable.target);
  return {transitions:checks,redundantResizeKeepsBitmap:true};
});

test('resizing an explored map preserves its scale and visible center',()=>{
  const env=environment({width:1144,height:824}),m=env.map;env.settle();env.view({x:-1700,y:-1100,s:.5});env.settle();
  const oldCenter=m.world({x:m.w/2,y:m.h/2});env.host.clientWidth=760;m.ro.fn();
  close(m.v.s,.5,'detail opening preserves explored scale');
  const center=m.world({x:m.w/2,y:m.h/2});close(center.x,oldCenter.x,'detail opening keeps world center x');close(center.y,oldCenter.y,'detail opening keeps world center y');
  assert.equal(env.bitmap.painted,true);
  return {scale:m.v.s,worldCenter:oldCenter,bitmapPaintedBeforeAnimationFrame:true};
});

test('high-DPR 1618x992 at scale 0.126 settles above the former 64-tile limit', () => {
  const env = environment(); env.view({x: 0, y: 0, s: .126}); env.settle();
  assert.equal(env.map.visibleTiles, 80, 'this is the original 80-visible-tile regression');
  assert.ok(env.map.maxCache >= 80 && env.map.maxCache <= 128);
  assert.ok(env.imageStats.repeatedErrors >= 80, 'duplicate completion guard exercised for every tile');
  return {...assertStable(env), dpr: 2, width: 1618, height: 992, scale: .126, repeatedErrorCallbacks: env.imageStats.repeatedErrors};
});

test('a viewport initially needing more than 128 tiles chooses a sustainable lower level', () => {
  const env = environment({width: 3840, height: 2160}); const scale = .26;
  const rawLevel = Math.min(manifest.maxLevel, manifest.maxLevel + Math.ceil(Math.log2(scale * 2)));
  const rawSize = manifest.tileSize * 2 ** (manifest.maxLevel - rawLevel);
  const rawVisible = Math.min(Math.ceil(manifest.width / rawSize), Math.floor(3840 / scale / rawSize) + 1) * Math.min(Math.ceil(manifest.height / rawSize), Math.floor(2160 / scale / rawSize) + 1);
  assert.ok(rawVisible > 128, `scenario must exceed the budget, got ${rawVisible}`);
  env.view({x: 0, y: 0, s: scale}); env.settle();
  assert.ok(env.map.level < rawLevel); assert.ok(env.map.visibleTiles <= 116);
  return {...assertStable(env), rawLevel, rawVisible, width: 3840, height: 2160, scale};
});

test('late old-view requests and repeated errors cannot evict visible tiles or decrement twice', () => {
  const env = environment(); env.view({x: 0, y: 0, s: .126}); env.settle(); const m = env.map;
  const visibleKeys = [...m.visibleKeys];
  // Make visible tiles older than unrelated cache records: plain LRU would
  // evict visible content when an old-view request completes.
  for (const key of visibleKeys) m.cache.get(key).used = -1000;
  for (let i = m.cache.size; i < m.maxCache; i++) m.cache.set(`old-view/filler-${i}`, {image: new env.map.preview.constructor(), used: 0});
  assert.equal(m.cache.size, m.maxCache);
  for (let x = 0; x < 6; x++) m.load(manifest.maxLevel, x, 0);
  m.drain(); assert.equal(m.activeLoads, 6); assert.equal(env.pending.length, 6);
  for (let i = 0; i < 6; i++) {
    assert.ok(env.completeNext());
    for (const key of visibleKeys) assert.ok(m.cache.has(key), `visible tile evicted by old request: ${key}`);
    assert.ok(m.cache.size <= m.maxCache && m.cache.size <= 128);
  }
  env.settle(); assert.ok(env.imageStats.clears >= 6, 'cache eviction with src="" must be exercised');
  assert.equal(m.stats.tileRequests, 86, 'only six simulated old-view requests may be added');
  return {...assertStable(env), protectedVisibleTiles: visibleKeys.length, oldRequestsCompleted: 6, clearedImageSources: env.imageStats.clears, repeatedErrorCallbacks: env.imageStats.repeatedErrors};
});

test('registered pointer handlers support hotspot-start pinch, drag, cancel, and a fresh gesture', () => {
  const entry = {id: 'fixture-building', name: 'Fixture', kind: 'building', status: 'visible', position: {x: 400, y: 400}, photos: []};
  const env = environment({entries: [entry]}); const m = env.map; const hotspot = m.markers[0].el;
  env.view({x: 100, y: 50, s: .4});
  assert.equal(env.pointer('pointerdown', 1, 300, 300, hotspot).defaultPrevented, true);
  env.pointer('pointerdown', 2, 500, 300, hotspot); env.pointer('pointermove', 2, 600, 300, hotspot);
  close(m.v.s, .6, 'two-finger 1.5x pinch'); close((400 - 100) / .4, (450 - m.v.x) / m.v.s, 'pinch keeps world point under moving midpoint');
  assert.deepEqual(env.canvas.capturedPointers.slice(0, 2), [1, 2]);
  env.pointer('pointerup', 2, 600, 300, hotspot); const afterPinch = {...m.v};
  env.pointer('pointermove', 1, 340, 325, hotspot); close(m.v.x, afterPinch.x + 40, 'remaining finger pans x'); close(m.v.y, afterPinch.y + 25, 'remaining finger pans y');
  env.pointer('pointerup', 1, 340, 325, hotspot); assert.equal(m.pointers.size, 0); assert.equal(env.calls.selected.length, 0, 'pinch must not select a building');
  env.pointer('pointerdown', 3, 250, 200, hotspot); const startDrag = {...m.v}; env.pointer('pointermove', 3, 330, 240, hotspot);
  close(m.v.x, startDrag.x + 80, 'single finger drag x'); close(m.v.y, startDrag.y + 40, 'single finger drag y');
  env.pointer('pointercancel', 3, 330, 240, hotspot); assert.equal(m.pointers.size, 0); assert.equal(m.dragStart, null); assert.equal(m.pinch, null); assert.equal(env.host.classList.contains('dragging'), false);
  env.pointer('pointerdown', 4, 100, 100, hotspot); const afterCancel = {...m.v}; env.pointer('pointermove', 4, 125, 135, hotspot);
  close(m.v.x, afterCancel.x + 25, 'fresh gesture after cancel x'); close(m.v.y, afterCancel.y + 35, 'fresh gesture after cancel y'); env.pointer('pointerup', 4, 125, 135, hotspot);
  assert.equal(env.calls.selected.length, 0, 'drag/cancel must not become a click');
  env.view({x: 100, y: 50, s: .5}); env.pointer('pointerdown', 5, 300, 250, hotspot); env.pointer('pointerup', 5, 300, 250, hotspot);
  assert.equal(env.calls.selected.length, 1); assert.equal(env.calls.selected[0][0], entry.id, 'a tap still selects the actual picked entry');
  return {pinchFactor: 1.5, hotspotStartAccepted: true, remainingFingerDrag: true, cancelThenNewGesture: true, tapSelects: env.calls.selected[0][0], activePointers: m.pointers.size};
});

test('registered wheel/keyboard handlers and actual zoom/reset/1:1 button assignments work', () => {
  const env = environment(); const m = env.map; env.view({x: 100, y: 80, s: .4});
  const before = {...m.target}; const event = env.host.dispatch('wheel', {target: env.canvas, deltaY: -100, clientX: env.host.rect.left + 500, clientY: env.host.rect.top + 400});
  assert.equal(event.defaultPrevented, true); close(m.target.s, before.s * Math.exp(.3), 'wheel zoom factor');
  close((500 - before.x) / before.s, (500 - m.target.x) / m.target.s, 'wheel zoom anchor x'); close((400 - before.y) / before.s, (400 - m.target.y) / m.target.s, 'wheel zoom anchor y');
  const ignored = {...m.target}; assert.equal(env.host.dispatch('wheel', {target: env.nodes.get('detail'), deltaY: -100}).defaultPrevented, false); close(m.target.s, ignored.s, 'detail scrolling does not zoom map');
  env.view({x: 100, y: 80, s: .4}); env.button('zoom-in'); close(m.target.s, .6, 'zoom-in actual onclick'); env.button('zoom-out'); close(m.target.s, .4, 'zoom-out actual onclick');
  env.button('actual'); close(m.target.s, 1, 'original resolution actual onclick'); env.button('reset'); close(m.target.s, m.min, 'reset actual onclick'); close(m.target.x, (m.w - manifest.width * m.min) / 2, 'reset centers x'); close(m.target.y, (m.h - manifest.height * m.min) / 2, 'reset centers y');
  env.view({x: 70, y: 90, s: .5}); assert.equal(env.host.dispatch('keydown', {key: '0'}).defaultPrevented, true); close(m.target.s, m.min, 'keyboard reset');
  return {wheelPreservesAnchor: true, detailWheelIgnored: true, actualButtonScale: 1, zoomButtons: true, resetButton: true, keyboardReset: true};
});

test('an overlapping hotspot tap and hover retain the actual targeted building', () => {
  const entries = [
    {id: 'fixture-neighbor-a', name: 'A', status: 'visible', position: {x: 400, y: 400}, bounds: [395, 395, 405, 405]},
    {id: 'fixture-target-b', name: 'B', status: 'visible', position: {x: 450, y: 400}, bounds: [350, 350, 550, 450]},
  ];
  const env = environment({entries}); const m = env.map, hotspotB = m.markers[1].el;
  env.view({x: 0, y: 0, s: .1});
  assert.equal(m.pick({x: 400, y: 400}).id, entries[0].id, 'fixture must have a different geometric pick under overlapping B marker');
  env.pointer('pointerdown', 20, 40, 40, hotspotB); env.pointer('pointerup', 20, 40, 40, env.canvas);
  assert.equal(env.calls.selected[0]?.[0], entries[1].id, 'pointer capture must not replace the starting hotspot with a neighbor');
  env.host.dispatch('pointermove', {pointerId: 21, pointerType: 'mouse', clientX: env.host.rect.left + 40, clientY: env.host.rect.top + 40, target: hotspotB});
  assert.equal(env.calls.tooltip.at(-1)?.[0].id, entries[1].id, 'hover target must also retain B');
  return {geometricPick: entries[0].id, tappedHotspot: env.calls.selected[0][0], hoveredHotspot: env.calls.tooltip.at(-1)[0].id};
});

test('cancelling one finger of a pinch cannot turn the remaining release into a tap', () => {
  const entry = {id: 'fixture-cancel', name: 'Cancel fixture', status: 'visible', position: {x: 400, y: 400}};
  const env = environment({entries: [entry]}); const m = env.map, hotspot = m.markers[0].el;
  env.view({x: 100, y: 50, s: .5});
  env.pointer('pointerdown', 30, 300, 250, hotspot); env.pointer('pointerdown', 31, 400, 250, hotspot);
  env.pointer('pointercancel', 31, 400, 250, env.canvas); env.pointer('pointerup', 30, 300, 250, env.canvas);
  assert.equal(m.pointers.size, 0); assert.equal(env.calls.selected.length, 0, 'a partial pointercancel during pinch must suppress selection when the other finger lifts');
  env.pointer('pointerdown', 32, 300, 250, hotspot); env.pointer('pointerup', 32, 300, 250, env.canvas);
  assert.equal(env.calls.selected.length, 1, 'a subsequent independent tap must work');
  return {partialPinchCancelDoesNotSelect: true, nextTapSelects: env.calls.selected[0][0], activePointers: m.pointers.size};
});

test('mobile modal leaves the camera centered in the complete map viewport', () => {
  const env=environment({width:390,height:844}),m=env.map;
  const entry={position:{x:4900,y:5100}};m.focus(entry);
  close(entry.position.x*m.target.s+m.target.x,195,'full map horizontal center');
  close(entry.position.y*m.target.s+m.target.y,422,'full map vertical center');
  m.fitBounds([4000,4500,5000,5500]);
  assert.ok(4500*m.target.s+m.target.y>=0 && 5500*m.target.s+m.target.y<=844);
  return {width:390,height:844,modalDoesNotResizeMap:true};
});

test('a narrow embedded map retains its camera space when a location window opens', () => {
  const env=environment({width:602,height:992}),m=env.map;
  const entry={position:{x:4900,y:5100}};m.focus(entry);
  close(entry.position.x*m.target.s+m.target.x,301,'full embedded horizontal center');
  close(entry.position.y*m.target.s+m.target.y,496,'full embedded vertical center');
  return {width:602,height:992,modalDoesNotResizeMap:true};
});

const failures = results.filter(result => result.status !== 'passed');
console.log(JSON.stringify({suite: 'frontend-components', status: failures.length ? 'failed' : 'passed', browserUsed: false, networkUsed: false, realDataWritten: false, applicationSha256: crypto.createHash('sha256').update(appSource).digest('hex'), passed: results.length - failures.length, failed: failures.length, tests: results}, null, 2));
if (failures.length) process.exitCode = 1;
