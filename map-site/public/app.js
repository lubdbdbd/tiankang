import './place-references.js';
import './place-characters.js';
import { drawMapLayers } from './map-layers.js';
import { drawVectorMap,loadVectorMap,resolveVectorObjects } from './vector-map.js';
import { initMapActivity } from './map-activity.js';
import { createPlaceWindow } from './place-window.js';

const $ = (s) => document.querySelector(s);
const esc = (s = '') => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const plain = (s = '') => s.replace(/<[^>]*>/g, '').replace(/!\[[^\]]*\]\([^)]*\)/g, '').replace(/\[([^\]]+)\]\([^)]*\)/g, '$1').replace(/[#*`_]/g, '').trim();
function inline(s) { return esc(s).replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/`([^`]+)`/g, '<code>$1</code>').replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1 ↗</a>'); }
function markdown(s = '') {
  const out = [], lists = [], details = []; let paragraph = [];
  const flush = () => { if(paragraph.length) { out.push(`<p>${paragraph.join('<br>')}</p>`); paragraph = []; } };
  const closeLists = (keep = 0) => { while(lists.length > keep) out.push(`</li></${lists.pop().tag}>`); };
  for(const raw of s.split('\n')) {
    // Notion uses tabs for child items. Preserve their columns before trimming.
    const expanded = raw.replace(/^[\t ]*/, space => { let columns = 0; for(const c of space) columns += c === '\t' ? 4 - columns % 4 : 1; return ' '.repeat(columns); });
    const line = expanded.trim(), indent = expanded.length - expanded.trimStart().length;
    const floor = details.at(-1)?.lists || 0;
    if(!line) { flush(); continue; }
    if(line === '</details>') { flush(); if(details.length) { closeLists(details.pop().lists); out.push('</details>'); } continue; }
    const item = line.match(/^([-*+]|\d+[.)])\s+(.+)$/);
    if(item) {
      flush();
      const ordered = /^\d/.test(item[1]), tag = ordered ? 'ol' : 'ul', number = ordered ? Number.parseInt(item[1], 10) : null;
      while(lists.length > floor && lists.at(-1).indent > indent) closeLists(lists.length - 1);
      if(lists.length > floor && lists.at(-1).indent === indent && lists.at(-1).tag !== tag) closeLists(lists.length - 1);
      let list = lists.at(-1);
      if(lists.length === floor || list.indent < indent) {
        out.push(`<${tag}${ordered && number !== 1 ? ` start="${number}"` : ''}>`);
        list = {tag, indent, next: number}; lists.push(list);
      } else out.push('</li>');
      out.push(`<li${ordered && number !== list.next ? ` value="${number}"` : ''}>${inline(item[2])}`);
      if(ordered) list.next = number + 1;
      continue;
    }
    if(lists.length > floor && indent <= lists.at(-1).indent) {
      flush(); while(lists.length > floor && indent <= lists.at(-1).indent) closeLists(lists.length - 1);
    }
    if(/^<details(?:\s[^>]*)?>$/.test(line)) { flush(); details.push({lists:lists.length}); out.push('<details>'); continue; }
    const summary = line.match(/^<summary>(.*?)<\/summary>$/); if(summary) { flush(); out.push(`<summary>${inline(summary[1])}</summary>`); continue; }
    if(/^<[^>]+>$/.test(line)) continue;
    const heading = line.match(/^#{1,6}\s+(.+)/); if(heading) { flush(); out.push(`<h3>${inline(heading[1])}</h3>`); continue; }
    paragraph.push(inline(line.replace(/<[^>]+>/g, '')));
  }
  flush(); while(details.length) { closeLists(details.pop().lists); out.push('</details>'); } closeLists(); return out.join('');
}

class TileMap {
  constructor(manifest, entries) {
    this.m = manifest; this.entries = entries; this.sites = entries.flatMap(b => b.anchors?.length ? b.anchors.map(a => ({...b,position:a.position,bounds:a.bounds,anchorKey:a.key,anchorName:a.name})) : b.position ? [b] : []); this.canvas = $('#map'); this.ctx = this.canvas.getContext('2d', {alpha:false}); this.host = $('#viewport');
    this.cache = new Map(); this.queue = []; this.activeLoads = 0; this.maxCache = 64; this.pointers = new Map(); this.showPoints = true;
    this.v = {x:0,y:0,s:1}; this.target = {...this.v}; this.frames = []; this.stats = {renderCount:0,tileRequests:0,tileErrors:0,maxCached:0,maxActive:0};
    this.preview = new Image(); this.preview.onload = () => this.schedule(); if(manifest.renderMode!=='vector')this.preview.src = manifest.preview;
    this.ro = new ResizeObserver(() => this.resize()); this.ro.observe(this.host);
    this.buildHotspots(); this.bind(); this.resize();
  }
  resize() {
    const w=this.host.clientWidth,h=this.host.clientHeight,dpr=Math.min(devicePixelRatio||1,2);
    // A hidden game panel has no viewport. Retain the last usable camera and
    // wait for ResizeObserver to supply real dimensions before fitting it.
    if(w<=0||h<=0)return false;
    if(w===this.w&&h===this.h&&dpr===this.dpr)return false;
    const oldW=this.w,oldH=this.h;this.w=w;this.h=h;this.dpr=dpr;
    const pixelWidth=Math.round(w*dpr),pixelHeight=Math.round(h*dpr);
    if(this.canvas.width!==pixelWidth)this.canvas.width=pixelWidth;
    if(this.canvas.height!==pixelHeight)this.canvas.height=pixelHeight;
    this.min=Math.min(w/this.m.width,h/this.m.height)*.92;
    if(oldW && oldH) {const dx=(this.w-oldW)/2,dy=(this.h-oldH)/2;this.v.x+=dx;this.v.y+=dy;this.target.x+=dx;this.target.y+=dy;if(this.fitted)this.reset(false);}
    else this.reset(false);
    // Changing a canvas backing size clears its bitmap. ResizeObserver runs
    // after animation callbacks, so deferring this draw would paint a blank frame.
    if(oldW&&oldH)this.draw(performance.now());else this.schedule();
    return true;
  }
  reset(animate=true) { if(!(this.w>0&&this.h>0&&this.min>0))return;this.fitted=true;this.set({s:this.min,x:(this.w-this.m.width*this.min)/2,y:(this.h-this.m.height*this.min)/2},animate); }
  set(v,animate=true) { this.target={...v}; if(!animate)this.v={...v};this.schedule(); }
  zoom(factor, at={x:this.w/2,y:this.h/2}) {
    this.fitted=false;const v=this.target, s=Math.max(this.min*.6, Math.min(4,v.s*factor));
    this.set({s,x:at.x-(at.x-v.x)*s/v.s,y:at.y-(at.y-v.y)*s/v.s});
  }
  focus(entry) {
    if(!entry.position) {if(entry.focusBounds)this.fitBounds(entry.focusBounds);return;}this.fitted=false;const s=Math.max(this.min*3,Math.min(.75,Math.max(this.v.s,.42))),a=this.uncoveredArea();
    this.set({s,x:a.w/2-entry.position.x*s,y:a.h/2-entry.position.y*s});
  }
  uncoveredArea() {return {w:this.w,h:this.h};}
  fitBounds(r) {const a=this.uncoveredArea(),s=Math.min(a.w/(r[2]-r[0]),a.h/(r[3]-r[1]))*.82;this.fitted=false;this.set({s,x:a.w/2-(r[0]+r[2])/2*s,y:a.h/2-(r[1]+r[3])/2*s});}
  world(p) {return {x:(p.x-this.v.x)/this.v.s,y:(p.y-this.v.y)/this.v.s};}
  point(e) {const r=this.host.getBoundingClientRect();return {x:e.clientX-r.left,y:e.clientY-r.top};}
  bind() {
    this.host.addEventListener('wheel', e=>{if(e.target.closest('.detail,.tooltip,.map-legend,.map-activity-popup,.map-editor-inspector'))return;e.preventDefault();this.zoom(Math.exp(-Math.max(-150,Math.min(150,e.deltaY))*.003),this.point(e));},{passive:false});
    this.host.addEventListener('pointerdown', e=>{
      if(e.target!==this.canvas&&!e.target.closest('.hotspot'))return;e.preventDefault();
      hideTooltip();this.canvas.setPointerCapture(e.pointerId);const p=this.point(e),marker=e.target.closest('.hotspot'),site=marker?this.sites.find(b=>b.id===marker.dataset.id&&(b.anchorKey||'')===marker.dataset.anchor):null;this.pointers.set(e.pointerId,p);this.dragStart={p,v:{...this.v},moved:false,site};this.target={...this.v};
      if(this.pointers.size===2) {const a=[...this.pointers.values()];this.pinch={distance:Math.hypot(a[1].x-a[0].x,a[1].y-a[0].y),mid:{x:(a[0].x+a[1].x)/2,y:(a[0].y+a[1].y)/2},v:{...this.v}};this.dragStart.moved=true;}
      this.host.classList.add('dragging');
    });
    this.host.addEventListener('pointermove',e=>{
      const p=this.point(e);
      if(!this.pointers.has(e.pointerId)){if(e.pointerType==='mouse'&&(e.target===this.canvas||e.target.closest('.hotspot'))){const marker=e.target.closest('.hotspot'),hit=marker?this.sites.find(b=>b.id===marker.dataset.id&&(b.anchorKey||'')===marker.dataset.anchor):this.pick(this.world(p));if(hit)showTooltip(hit,p);else hideTooltip();}return;}
      this.pointers.set(e.pointerId,p);this.fitted=false;
      if(this.pointers.size===2&&this.pinch){const a=[...this.pointers.values()], mid={x:(a[0].x+a[1].x)/2,y:(a[0].y+a[1].y)/2};const dist=Math.hypot(a[1].x-a[0].x,a[1].y-a[0].y);const s=Math.max(this.min*.6,Math.min(4,this.pinch.v.s*dist/this.pinch.distance));this.set({s,x:mid.x-(this.pinch.mid.x-this.pinch.v.x)*s/this.pinch.v.s,y:mid.y-(this.pinch.mid.y-this.pinch.v.y)*s/this.pinch.v.s},false);}
      else if(this.dragStart){const dx=p.x-this.dragStart.p.x,dy=p.y-this.dragStart.p.y;if(Math.hypot(dx,dy)>5)this.dragStart.moved=true;this.set({...this.dragStart.v,x:this.dragStart.v.x+dx,y:this.dragStart.v.y+dy},false);}
    });
    const end=e=>{if(!this.pointers.has(e.pointerId))return;const p=this.point(e),wasPinch=Boolean(this.pinch);this.pointers.delete(e.pointerId);if(this.pointers.size===0){this.host.classList.remove('dragging');if(this.dragStart&&!this.dragStart.moved&&!wasPinch){const hit=this.dragStart.site||this.pick(this.world(p));if(hit)selectEntry(hit.id,false);}this.dragStart=null;this.pinch=null;}else{this.dragStart={p:[...this.pointers.values()][0],v:{...this.v},moved:true};this.pinch=null;}};
    this.host.addEventListener('pointerup',end);this.host.addEventListener('pointercancel',e=>{this.pointers.delete(e.pointerId);this.dragStart=this.pointers.size?{p:[...this.pointers.values()][0],v:{...this.v},moved:true}:null;this.pinch=null;this.host.classList.toggle('dragging',this.pointers.size>0);});
    this.canvas.addEventListener('pointerleave',()=>hideTooltip());
    this.canvas.addEventListener('dblclick',e=>this.zoom(1.65,this.point(e)));
    this.host.addEventListener('keydown',e=>{if(e.target.closest('input,textarea,select,.map-legend,.map-activity-popup,.map-editor-inspector'))return;const d=70;if(['ArrowLeft','ArrowRight','ArrowUp','ArrowDown','+','=','-','0'].includes(e.key)){e.preventDefault();if(e.key==='0')this.reset();else if(['+','=','-'].includes(e.key))this.zoom(e.key==='-'?.7:1.4);else{this.fitted=false;this.set({...this.target,x:this.target.x+(e.key==='ArrowLeft'?d:e.key==='ArrowRight'?-d:0),y:this.target.y+(e.key==='ArrowUp'?d:e.key==='ArrowDown'?-d:0)});}}});
  }
  pick(p) {
    const candidates=[];
    for(const b of this.sites) {if(!b.position||b.status==='hidden')continue;const dx=b.position.x-p.x,dy=b.position.y-p.y;const dist=Math.hypot(dx,dy)*this.v.s;const r=b.bounds;if((r&&p.x>=r[0]&&p.x<=r[2]&&p.y>=r[1]&&p.y<=r[3])||dist<15)candidates.push({b,dist,area:r?(r[2]-r[0])*(r[3]-r[1]):0});}
    candidates.sort((a,b)=>{const nearA=a.dist<15,nearB=b.dist<15;if(nearA!==nearB)return nearA?-1:1;return nearA?a.dist-b.dist||a.area-b.area:a.area-b.area||a.dist-b.dist;});return candidates[0]?.b;
  }
  buildHotspots() {
    const container=$('#hotspots'); container.replaceChildren();this.markers=[];
    for(const b of this.sites) {if(!b.position||b.status==='hidden')continue;const el=document.createElement('button');el.className='hotspot'+(['region','district','area'].includes(b.kind)?' area':'')+(b.status==='destroyed'?' destroyed':'');el.ariaLabel=(b.anchorName&&b.anchors?.length>1?`${b.name} · ${b.anchorName}`:b.name)+(b.status==='destroyed'?' · 已损毁':'');el.title=el.ariaLabel;el.dataset.id=b.id;el.dataset.anchor=b.anchorKey||'';el.onclick=e=>{e.stopPropagation();selectEntry(b.id,false);};el.addEventListener('pointerenter',e=>showTooltip(b,this.point(e)));el.addEventListener('pointerleave',hideTooltip);el.onfocus=()=>showTooltip(b,{x:b.position.x*this.v.s+this.v.x,y:b.position.y*this.v.s+this.v.y});el.onblur=hideTooltip;
      if(b.labelMode==='overlay'){const label=document.createElement('span');label.className='hotspot-label';label.textContent=b.name;el.append(label);}
      container.append(el);this.markers.push({b,el});
    }
  }
  schedule() {if(!this.scheduled){this.scheduled=true;requestAnimationFrame(t=>{this.scheduled=false;this.draw(t);});}}
  applyWorld(state) {
    this.edits = state.edits || [];
    this.m = state.map || this.m;
    if(this.vectorDocument)this.vectorObjects=resolveVectorObjects(this.vectorDocument,state.vectorOverrides||this.m.vectorOverrides);
    const presentation = this.m.presentation || {};
    $('.topbar .brand h1')?.replaceChildren(document.createTextNode(presentation.headerTitle || this.m.title || '天康城全圖'));
    const credits = $('.topbar .brand p'), lines = presentation.headerCredits || ['徵羽出版社地圖部製 行政院監製','全圖橫縱五十一公里'];
    if(credits) credits.replaceChildren(...lines.flatMap((line,index) => index ? [document.createElement('br'),document.createTextNode(line)] : [document.createTextNode(line)]));
    if (state.places) {
      this.entries = state.places.filter(item => item.status !== 'deleted');
      this.sites = this.entries.flatMap(b => b.anchors?.length ? b.anchors.map(a => ({...b,position:a.position,bounds:a.bounds,anchorKey:a.key,anchorName:a.name})) : b.position ? [b] : []);
      db = {...db, revision:state.revision, buildings:this.entries};
      references = window.PlaceReferences.createResolver(db.buildings);
      this.buildHotspots(); renderRegions(); renderList();
      if (selected) { const next = this.entries.find(item => item.id === selected.id); if(next) selectEntry(next.id, false); else closeDetail(); }
    }
    this.schedule();
  }
  url(l,x,y) {return this.m.presentation?.tileOverrides?.[`${l}/${x}_${y}`]||this.m.tileUrl.replace('{level}',l).replace('{x}',x).replace('{y}',y);}
  load(l,x,y) {
    const key=`${l}/${x}_${y}`;if(this.cache.has(key)) {const item=this.cache.get(key);item.used=performance.now();return item.image;}
    if(this.failed?.has(key))return null;
    if(!this.queue.some(q=>q.key===key)&&!this.loadingKeys?.has(key))this.queue.push({l,x,y,key});return null;
  }
  trimCache() {while(this.cache.size>this.maxCache){const candidates=[...this.cache].filter(([key])=>!this.visibleKeys?.has(key));const oldest=candidates.sort((a,b)=>a[1].used-b[1].used)[0];if(!oldest)break;this.cache.delete(oldest[0]);oldest[1].image.onload=null;oldest[1].image.onerror=null;oldest[1].image.src='';}}
  drain() {
    this.loadingKeys??=new Set();while(this.activeLoads<6&&this.queue.length){const q=this.queue.shift();this.loadingKeys.add(q.key);this.activeLoads++;this.stats.tileRequests++;this.stats.maxActive=Math.max(this.stats.maxActive,this.activeLoads);const img=new Image();
      let settled=false;const done=(ok)=>{if(settled)return;settled=true;img.onload=null;img.onerror=null;this.activeLoads--;this.loadingKeys.delete(q.key);if(ok){this.cache.set(q.key,{image:img,used:performance.now()});this.trimCache();this.stats.maxCached=Math.max(this.stats.maxCached,this.cache.size);}else{this.stats.tileErrors++;(this.failed??=new Set()).add(q.key);}this.schedule();this.drain();};
      img.onload=()=>done(true);img.onerror=()=>done(false);img.src=this.url(q.l,q.x,q.y);
    }
  }
  draw(t) {
    if(!(this.w>0&&this.h>0&&this.v.s>0&&Number.isFinite(this.target.s)))return;
    const start=performance.now();let moving=false;
    for(const k of ['s','x','y']){const d=this.target[k]-this.v[k];if(Math.abs(d)>(k==='s'?.00002:.15)){this.v[k]+=d*.28;moving=true;}else this.v[k]=this.target[k];}
    const {x,y,s}=this.v, c=this.ctx,dpr=this.dpr;c.setTransform(dpr,0,0,dpr,0,0);c.fillStyle=this.m.backgroundColor||'#dbe1cf';c.fillRect(0,0,this.w,this.h);c.imageSmoothingEnabled=true;c.imageSmoothingQuality='high';
    let l=null,visible=0,ready=0;
    if(this.m.renderMode==='vector'){
      drawVectorMap(this);visible=1;ready=this.vectorDocument?1:0;this.queue=[];this.visibleKeys=new Set();
    }else{
    if(this.preview.complete&&this.preview.naturalWidth)c.drawImage(this.preview,x,y,this.m.width*s,this.m.height*s);
    l=Math.max(this.m.minLevel??0,Math.min(this.m.maxLevel,this.m.maxLevel+Math.ceil(Math.log2(s*dpr))));let factor,size,cols,rows,x0,x1,y0,y1,count;
    do {factor=2**(this.m.maxLevel-l);size=this.m.tileSize*factor;cols=Math.ceil(this.m.width/size);rows=Math.ceil(this.m.height/size);x0=Math.max(0,Math.floor(-x/s/size));x1=Math.min(cols-1,Math.floor((this.w-x)/s/size));y0=Math.max(0,Math.floor(-y/s/size));y1=Math.min(rows-1,Math.floor((this.h-y)/s/size));count=Math.max(0,x1-x0+1)*Math.max(0,y1-y0+1);if(count<=116||l===(this.m.minLevel??0))break;l--;}while(true);
    this.maxCache=Math.min(128,Math.max(64,count+12));this.visibleKeys=new Set();for(let ty=y0;ty<=y1;ty++)for(let tx=x0;tx<=x1;tx++)this.visibleKeys.add(`${l}/${tx}_${ty}`);
    this.trimCache();
    this.queue=[];
    for(let ty=y0;ty<=y1;ty++)for(let tx=x0;tx<=x1;tx++){visible++;const img=this.load(l,tx,ty);if(img){ready++;const dw=Math.min(size,this.m.width-tx*size),dh=Math.min(size,this.m.height-ty*size);c.drawImage(img,x+tx*size*s,y+ty*size*s,dw*s,dh*s);}}
    this.drain();
    }
    drawMapLayers(this);
    const occupied=[];
    for(const {b,el} of this.markers){const px=x+b.position.x*s,py=y+b.position.y*s,isSelected=b.id===selected?.id,area=['region','district','area'].includes(b.kind);const crowded=occupied.some(p=>Math.hypot(p.x-px,p.y-py)<(s<.2?24:14));const suppressed=!this.showPoints||area&&s<.25||crowded;el.style.left=`${px}px`;el.style.top=`${py}px`;el.hidden=(!isSelected&&suppressed)||px < -20||py < -20||px>this.w+20||py>this.h+20;el.classList.toggle('active',isSelected);if(!el.hidden)occupied.push({x:px,y:py});}
    $('#zoom-label').textContent=`${Math.round(s*100)}%`;$('#tile-status').textContent=ready===visible?'ready':`${ready}/${visible}`;
    $('#loading').hidden=Boolean(this.vectorDocument||this.preview.naturalWidth||ready);this.level=l;this.visibleTiles=visible;this.readyTiles=ready;this.stats.renderCount++;this.frames.push(performance.now()-start);if(this.frames.length>240)this.frames.shift();this.frameIntervals??=[];if(moving&&this.wasMoving&&t-this.lastFrameTime<250)this.frameIntervals.push(t-this.lastFrameTime);if(this.frameIntervals.length>240)this.frameIntervals.shift();this.lastFrameTime=t;this.wasMoving=moving;this.canvas.dataset.diagnostics=JSON.stringify({renderMode:this.m.renderMode||'raster',vectorObjects:this.vectorObjects?.length||0,vectorDrawn:this.vectorDrawn||0,revision:db?.revision,entries:this.entries.length,hotspots:this.sites.length,level:l,visibleTiles:visible,readyTiles:ready,cache:this.cache.size,maxCache:this.maxCache,tileErrors:this.stats.tileErrors,tileRequests:this.stats.tileRequests,renderMs:this.frames.slice(-120),frameIntervals:this.frameIntervals.slice(-120),scale:s});if(moving)this.schedule();
  }
}

let db, map, references, placeWindow, activities, selected=null, region='全部', locatedOnly=false, query='', detailTrigger=null;
const characterStore = window.PlaceCharacters.createStore();
const sourceUrl = 'https://app.notion.com/p/3f6afa1249398063b8d7c124bd8fd464';
const photoSrc = p => typeof p==='string'?p:(p?.displaySrc||p?.thumbSrc||p?.src);
function hideTooltip() {$('#tooltip').hidden=true;}
function showTooltip(b,p) {
  if(map?.pointers.size)return;const el=$('#tooltip');const photo=b.photos?.[0];
  if(el.dataset.id!==b.id){el.innerHTML=(photo?`<img src="${esc(photoSrc(photo))}" alt="${esc(b.name)}的照片" loading="lazy">`:'')+`<div class="tooltip-content"><div class="eyebrow">${esc(b.section||b.region||'天康城')}</div><h3>${esc(b.name)}</h3><p>${esc(plain(b.description))}</p></div>`;el.dataset.id=b.id;}
  el.hidden=false;el.style.maxWidth=`${Math.max(180,map.w-20)}px`;const height=el.offsetHeight,width=el.offsetWidth;let x=p.x+20,y=p.y+15;if(x+width>map.w-15)x=p.x-width-20;x=Math.max(10,Math.min(map.w-width-10,x));y=Math.max(15,Math.min(map.h-height-15,y));el.style.left=`${x}px`;el.style.top=`${y}px`;
}
function renderRegions() {const groups=['全部',...new Set(db.buildings.map(b=>b.region||b.section?.split(/[／/]/)[0]||'其他'))];$('#regions').innerHTML=groups.map(r=>`<button class="${r===region?'active':''}" data-region="${esc(r)}">${esc(r.replace(/[（(].*/,''))}</button>`).join('');$('#regions').onclick=e=>{const r=e.target.closest('[data-region]');if(r){region=r.dataset.region;renderRegions();renderList();}};}
function renderList() {
  const matches=db.buildings.filter(b=>b.status!=='hidden'&&(!locatedOnly||b.position)&&(region==='全部'||(b.region||b.section?.split(/[／/]/)[0]||'其他')===region)&&(!query||(b.name+' '+b.section+' '+plain(b.description)).toLowerCase().includes(query)));
  $('#result-count').textContent=`${matches.length} 个地点`;
  $('#building-list').innerHTML=matches.map(b=>`<button class="building-row ${b.id===selected?.id?'selected':''}" role="listitem" data-id="${esc(b.id)}"><span class="row-top"><span class="row-number">${String(b.ordinal||b.id.split('-').at(-1)).padStart(2,'0')}</span><span class="row-name">${esc(b.name)}</span><span class="row-arrow">↗</span></span><span class="row-meta">${esc((b.section||b.region||'天康').replace(/[（(].*/,''))}${b.position?'':['region','district'].includes(b.kind)?' · 区域资料':` <span class="pending">· 待定位</span>`}${b.status==='destroyed'?' · 已损毁':''}</span></button>`).join('')||'<p class="empty-list">没有找到对应档案。<br>换个名称或正文关键词试试。</p>';
}
function selectEntry(id,focus=true) {
  const candidate=db.buildings.find(b=>b.id===id&&b.status!=='hidden');if(!candidate){if(selected?.id===id)closeDetail();renderList();return;}if(!placeWindow.element.open)detailTrigger=document.activeElement?.closest?.('.building-row')?'directory':'map';window.atlas?.activity?.close();selected=candidate;hideTooltip();$('#directory').classList.remove('open');renderList();renderDetail();if(focus&&(selected.position||selected.focusBounds))map.focus(selected);map.schedule();history.replaceState(null,'',`#${selected.id}`);
}
function clearDetail(){const id=selected?.id;selected=null;hideTooltip();map.schedule();history.replaceState(null,'',location.pathname+location.search);renderList();return detailTrigger==='directory'?($('#open-directory').offsetParent?$('#open-directory'):$('#building-list').querySelector(`[data-id="${id}"]`)):$('#viewport');}
function closeDetail(){placeWindow?.close();}
function bindGalleryPointerGuard(detail) {
  // A detail sheet can appear under the finger that just selected a map
  // location. Its trailing compatibility click must not activate a new image.
  // Only a complete gesture on the same, already present image may open it.
  for(const image of detail.querySelectorAll('[data-action="gallery"]')) {
    image.tabIndex=0;image.role='button';image.ariaLabel=image.alt;
  }
  if(detail.galleryPointerGuard){detail.galleryPointerGuard.reset();return detail.galleryPointerGuard;}
  const pointers=new Set();let gesture=null;
  const eventDocument=detail.ownerDocument||document;
  const imageAt=target=>{const image=target?.closest?.('[data-action="gallery"]');return image&&detail.contains(image)?image:null;};
  const reset=()=>{gesture=null;};
  const handlers={pointerdown:e=>{
    const image=imageAt(e.target);gesture=pointers.size===0&&image&&e.button===0?{image,id:e.pointerId,x:e.clientX,y:e.clientY,completed:false}:null;
    pointers.add(e.pointerId);
  },pointermove:e=>{
    if(gesture&&e.pointerId===gesture.id&&Math.hypot(e.clientX-gesture.x,e.clientY-gesture.y)>8)reset();
  },pointerup:e=>{
    if(gesture&&e.pointerId===gesture.id){
      if(pointers.size===1&&imageAt(e.target)===gesture.image&&Math.hypot(e.clientX-gesture.x,e.clientY-gesture.y)<=8)gesture.completed=true;else reset();
    }
    pointers.delete(e.pointerId);
  },pointercancel:e=>{pointers.delete(e.pointerId);reset();}};
  for(const [type,handler] of Object.entries(handlers))eventDocument.addEventListener(type,handler,true);
  const guard={reset,dispose(){for(const [type,handler] of Object.entries(handlers))eventDocument.removeEventListener(type,handler,true);pointers.clear();reset();},mayOpen(e,image){
    const keyboard=e.detail===0&&!e.pointerType;
    const permitted=keyboard||Boolean(gesture?.completed&&gesture.image===image&&(e.pointerId==null||e.pointerId===gesture.id));
    reset();if(!permitted){e.preventDefault();e.stopPropagation();}return permitted;
  }};
  detail.galleryPointerGuard=guard;return guard;
}
function renderDetail() {
  void placeWindow.open(selected,activities.places[selected.id]);
}
function renderIntroduction(b,d) {
  const photo=b.photos?.[0];
  d.innerHTML=`<h3>介绍</h3>${photo?`<img class="detail-image" src="${esc(photoSrc(photo))}" alt="${esc(b.name)}照片" data-action="gallery">`:''}<div class="detail-body"><div class="detail-actions"><a class="place-reference" href="${esc(typeof b.source==='string'&&b.source.startsWith('https:')?b.source:sourceUrl)}" target="_blank" rel="noopener noreferrer">Notion 原文 ↗</a></div>${b.status==='destroyed'?'<p class="location-note">已损毁</p>':!b.position&&!['region','district'].includes(b.kind)?'<p class="location-note">待定位</p>':''}<div class="prose">${markdown(b.description)}</div>${(b.photos||[]).slice(1).map(p=>`<img class="detail-image" src="${esc(photoSrc(p))}" alt="${esc(b.name)}补充图片" loading="lazy" data-action="gallery">`).join('')}</div>`;
  if(b.anchors?.length>1)d.querySelector('.detail-actions').insertAdjacentHTML('afterend',`<div class="anchor-links">${b.anchors.map((a,i)=>`<button class="secondary-button" data-action="anchor" data-index="${i}">⌖ ${esc(a.name||`位置 ${i+1}`)}</button>`).join('')}</div>`);
  references.linkify(d.querySelector('.prose'),b.id);d.scrollTop=0;
  const children=db.buildings.filter(c=>c.parentId===b.id&&c.status!=='hidden');if(children.length)d.querySelector('.detail-body').insertAdjacentHTML('beforeend',`<div class="related"><div class="eyebrow">区域内的地点</div>${children.map(c=>`<div class="related-link"><a class="place-reference" href="#${esc(c.id)}" data-place-id="${esc(c.id)}" title="${esc(c.name)}">${esc(c.name)}</a></div>`).join('')}</div>`);
  const galleryGuard=bindGalleryPointerGuard(d);
  d.onkeydown=e=>{const image=e.target.closest('[data-action="gallery"]');if(image&&(e.key==='Enter'||e.key===' ')){e.preventDefault();image.click();}};
  d.onclick=e=>{const reference=e.target.closest('a[data-place-id]');if(reference){if(e.button===0&&!e.metaKey&&!e.ctrlKey&&!e.shiftKey&&!e.altKey){e.preventDefault();selectEntry(reference.dataset.placeId);}return;}const target=e.target.closest('[data-action]'),action=target?.dataset.action;if(action==='anchor'){closeDetail();map.focus({...b,...b.anchors[Number(target.dataset.index)]});}if(action==='gallery'){if(!galleryGuard.mayOpen(e,target))return;const owner=d.ownerDocument||document,overlay=owner.createElement('dialog');overlay.className='place-image-window';overlay.ariaLabel=b.name+'图片大图';const dismiss=owner.createElement('button'),image=owner.createElement('img');dismiss.ariaLabel='关闭大图';dismiss.textContent='×';image.src=target.src;image.alt=b.name;dismiss.onclick=()=>overlay.close();overlay.append(dismiss,image);overlay.addEventListener('cancel',event=>{event.preventDefault();event.stopPropagation();overlay.close();});overlay.addEventListener('close',()=>{overlay.remove();target.focus({preventScroll:true});});owner.body.append(overlay);overlay.showModal();}};
}
async function init() {
  const responses=await Promise.all([fetch('/api/world/map',{cache:'no-store'}),fetch('/api/world/buildings',{cache:'no-store'}),fetch('/place-activities.json')]);for(const r of responses)if(!r.ok)throw new Error(`数据读取失败：${r.status} ${r.url}`);
  const [manifest,data,activityData]=await Promise.all(responses.map(r=>r.json()));db=data;activities=activityData;references=window.PlaceReferences.createResolver(db.buildings);map=new TileMap(manifest,db.buildings);window.atlas={map,get data(){return db;},get selected(){return selected;},select:selectEntry,diagnostics:()=>({revision:db.revision,entries:db.buildings.length,located:db.buildings.filter(b=>b.position).length,cache:map.cache.size,maxCache:map.maxCache,activeLoads:map.activeLoads,visibleTiles:map.visibleTiles,readyTiles:map.readyTiles,level:map.level,scale:map.v.s,stats:{...map.stats},renderTimes:map.frames.slice()})};
  let owner=document;
  if(window.parent!==window && new URLSearchParams(location.search).get('embed')==='1') {try{if(window.parent.location.origin===location.origin)owner=window.parent.document;}catch{}}
  const gameMode=new URLSearchParams(location.search).get('embed')==='1'&&new URLSearchParams(location.search).get('admin')!=='1';
  placeWindow=createPlaceWindow({document:owner,mode:gameMode?'game':'setting',characterStore,renderIntroduction,onClose:clearDetail,onLocate:place=>{detailTrigger='map';map.focus(place);},onSelect(kind,id,playing){closeDetail();if(playing){if(window.parent!==window)window.parent.postMessage({type:'tiankang-map-select',kind,id,fromPlace:true},location.origin);else location.assign('/?'+kind+'='+encodeURIComponent(id));}else owner.defaultView.location.assign('/characters.html#'+encodeURIComponent(id));}});
  window.atlas.locationWindow=placeWindow;
  window.addEventListener('pagehide',event=>{if(!event.persisted)placeWindow.dispose();});
  await loadVectorMap(map,manifest);
  window.atlas.closeDetail=closeDetail;
  window.atlas.activity=initMapActivity(window.atlas,{editing:new URLSearchParams(location.search).get('admin')==='1',onScene:value=>placeWindow.updateScene(value)});
  renderRegions();renderList();
  map.edits = manifest.edits || []; map.schedule();
  if (new URLSearchParams(location.search).get('admin') === '1') {
    const response = await fetch('/api/admin/map', {cache:'no-store'});
    if (!response.ok) throw new Error('需要管理员权限。');
    const initial = await response.json(); map.applyWorld(initial);
    const style = document.createElement('link');style.rel='stylesheet';style.href='/map-editor.css';document.head.append(style);
    const {initMapEditor} = await import('./map-editor.js'); await initMapEditor(window.atlas, initial);
  } else {
    let refreshing = false;
    setInterval(async () => {
      if (document.hidden || refreshing) return;
      refreshing = true;
      try {
        const stateResponse = await fetch('/api/world/state', {cache:'no-store'});
        if (!stateResponse.ok) return;
        const state = await stateResponse.json();
        if (state.revision === db.revision) return;
        const responses = await Promise.all([fetch('/api/world/map',{cache:'no-store'}),fetch('/api/world/buildings',{cache:'no-store'})]);
        if (responses.some(item => !item.ok)) return;
        const [manifest, catalogue] = await Promise.all(responses.map(item => item.json()));
        map.applyWorld({revision:catalogue.revision,map:manifest,edits:manifest.edits,places:catalogue.buildings});
      } catch {} finally { refreshing = false; }
    }, 8000);
  }
  $('#search').addEventListener('input',e=>{query=e.target.value.trim().toLowerCase();renderList();});$('#building-list').onclick=e=>{const row=e.target.closest('[data-id]');if(row)selectEntry(row.dataset.id);};
  $('#filter-located').onclick=()=>{locatedOnly=!locatedOnly;$('#filter-located').setAttribute('aria-pressed',locatedOnly);renderList();};
  $('#zoom-in').onclick=()=>map.zoom(1.5);$('#zoom-out').onclick=()=>map.zoom(1/1.5);$('#reset').onclick=()=>map.reset();$('#actual').onclick=()=>map.zoom(1/map.target.s);$('#toggle-hotspots').onclick=()=>{map.showPoints=!map.showPoints;$('#toggle-hotspots').setAttribute('aria-pressed',map.showPoints);map.schedule();};
  $('#open-directory').onclick=()=>$('#directory').classList.add('open');$('#close-directory').onclick=()=>$('#directory').classList.remove('open');
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)placeWindow.refresh();});
  window.addEventListener('pageshow',event=>{if(event.persisted)placeWindow.refresh();});
  window.addEventListener('storage',event=>{if(event.key==='tiankang-character-updated')placeWindow.refresh();});
  document.addEventListener('keydown',e=>{if(e.key==='Escape')$('#directory').classList.remove('open');if(e.key==='/'&&!placeWindow.element.open&&!['INPUT','TEXTAREA'].includes(document.activeElement.tagName)){e.preventDefault();$('#directory').classList.add('open');$('#search').focus();}});
  if(location.hash&&db.buildings.some(b=>b.id===location.hash.slice(1)))selectEntry(location.hash.slice(1));
}
init().catch(error=>{$('#loading').innerHTML='<div class="error-banner"><h2>地图加载失败</h2><button onclick="location.reload()">重新读取</button></div>';console.error(error);});
