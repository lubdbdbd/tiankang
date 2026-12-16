import { accountReady, currentUser } from './account.js';
import { createRequestId } from './request-id.js';
import './workspace.js';
import {loadImageBrowserStatus,mountImageBrowserControls} from './image-browser-ui.js';

export const adminStateLabels = Object.freeze({pending:'待审核',approved:'已审核',rejected:'已退回',queued:'等待处理',running:'处理中',completed:'已完成',failed:'失败',awaiting_admin:'等待裁定',awaiting_player:'等待批准',waiting_budget:'等待预算',reserved:'等待结算',settled:'已结算',unknown:'用量待核',estimated:'已估算'});
export function reviewLabel(profile) { return profile.review?.effective ? '已定档' : (adminStateLabels[profile.review?.status] || '待审核'); }
export function formatCostCny(value) {
  const micros = Math.round((Number(value) || 0) * 1000000);
  return (Math.floor((micros + 50) / 100) / 10000).toFixed(4) + ' 元';
}
export function createAdminMutator(request, uuid) {
  const pending = new Map();
  return async (path, payload) => {
    const key = path + ':' + JSON.stringify(payload);
    if (!pending.has(key)) pending.set(key, uuid());
    const result = await request(path, {...payload,requestId:pending.get(key)});
    pending.delete(key);
    return result;
  };
}
export function profilePayload(profile, fields) {
  const payload = {revision:profile.revision,title:fields.title.trim(),text:fields.text.trim(),placeIds:[...fields.placeIds]};
  if (fields.photo !== undefined) payload.photo = fields.photo;
  return payload;
}
export function filterPlaces(places, query) {
  const q = String(query || '').trim().toLocaleLowerCase();
  return places.filter(place => !q || [place.name,place.region,place.section].join(' ').toLocaleLowerCase().includes(q));
}
export function mergeRuns(previous, next) {
  const byId = new Map(previous.map(run => [run.id,run]));
  for (const run of next) byId.set(run.id,run);
  return [...byId.values()];
}
export function renderData(document, value) {
  const node = document.createElement('pre');
  node.className = 'admin-json';
  node.textContent = typeof value === 'string' ? value : JSON.stringify(value ?? null,null,2);
  return node;
}

export async function initializeAdmin() {
  const $ = selector => document.querySelector(selector);
  const panels = ['profiles','actors','places','map','runs','director','world','sessions'];
  let panel = 'profiles', authorized = false, profile = null, place = null, places = [], placeRevision = null;
  let photo, profiles = [], runs = [], nextCursor = null, selectedRun = null, runGeneration = 0, profileGeneration = 0;
  let recordKind = 'player', recordSignature = '';
  let actors = [], selectedActor = null, actorGeneration = 0, actorListGeneration = 0, actorListSignature = '', actorDetailSignature = '';
  let timer = null, stopped = false, polling = false, historyPaused = false, agentSignature = '', taskSignature = '', confirmResolve = null;
  let gameStarted = false, gamePaused = false, starting = false, lifecycleBusy = false, gameSnapshot = null;
  let account = currentUser(), accessGeneration = 0;
  let eligible = account?.isAdmin === true;
  const mutation = createAdminMutator(request, createRequestId);
  function element(tag, className, text) { const node = document.createElement(tag); if (className) node.className = className; if (text !== undefined) node.textContent = String(text); return node; }
  function notify(text = '', error = false) { const node = $(error ? '#admin-error' : '#admin-status'); node.textContent = text; node.hidden = !text; }
  function clearError() { notify('',true); }
  function date(value) { if (!value) return ''; const result = new Date(value); return Number.isFinite(result.getTime()) ? result.toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'}) : String(value); }
  function stopPolling() { clearTimeout(timer); timer = null; }
  function revokeAccess() {
    accessGeneration++; eligible = false; authorized = false; stopPolling();
    $('#admin-workspace').hidden = true; $('#admin-start-form').hidden = true;
    $('#admin-stats').replaceChildren();
    for (const dialog of document.querySelectorAll('dialog')) if (dialog.open) dialog.close();
  }
  function assertCurrentAccess(generation) {
    if (stopped || generation !== accessGeneration) throw Object.assign(new Error('仅管理员可进入。'),{stale:true});
    if (!eligible) throw new Error('仅管理员可进入。');
  }
  async function request(path, payload) {
    const generation = accessGeneration;
    assertCurrentAccess(generation);
    const response = await fetch(path,{method:payload === undefined ? 'GET' : 'POST',credentials:'same-origin',cache:'no-store',headers:payload === undefined ? {} : {'Content-Type':'application/json','X-Tiankang-Request':'1'},body:payload === undefined ? undefined : JSON.stringify(payload)});
    assertCurrentAccess(generation);
    if (response.status === 401 || response.status === 403) {
      revokeAccess();
      if (response.status === 401) { location.replace('/login.html?next=%2Fadmin.html'); throw new Error('请先登录。'); }
      let data; try { data = await response.json(); } catch {}
      throw new Error(data?.error || '仅管理员可进入。');
    }
    let data; try { data = await response.json(); } catch { throw new Error('暂时无法连接，请稍后重试。'); }
    assertCurrentAccess(generation);
    if (!response.ok) throw new Error(data.error || '操作失败，请重试。');
    if (path === '/api/admin/bootstrap' && data.isAdmin !== true) { revokeAccess(); throw new Error('仅管理员可进入。'); }
    return data;
  }
  function busy(form,value) { form.setAttribute('aria-busy',String(value)); for (const node of form.querySelectorAll('button,input,textarea,select')) node.disabled = value; }
  async function action(form, work, success = '') {
    if (form.getAttribute('aria-busy') === 'true') return;
    busy(form,true); clearError();
    try { await work(); if (success) notify(success); }
    catch (error) { if (!error.stale) notify(error.message,true); }
    finally { busy(form,false); }
  }
  function publishChange(key = 'tiankang-character-updated') { try { localStorage.setItem(key,Date.now() + '-' + createRequestId()); } catch {} }
  function renderGame(game) {
    if (game) { gameSnapshot = game; gameStarted = game.started === true; gamePaused = game.paused === true || game.status === 'paused'; }
    const ending = gameSnapshot?.status === 'ending';
    const button = $('#admin-game-start');
    button.textContent = gameStarted ? '游戏已开始' : (starting ? '正在开始…' : '游戏开始');
    button.hidden = gameStarted;
    button.disabled = gameStarted || starting || lifecycleBusy;
    $('#admin-game-pause').hidden = !gameStarted;
    $('#admin-game-end').hidden = !gameStarted;
    $('#admin-game-pause').textContent = gamePaused ? '继续游戏' : '暂停游戏';
    $('#admin-game-pause').disabled = starting || lifecycleBusy || ending;
    $('#admin-game-end').disabled = starting || lifecycleBusy || ending;
    $('#admin-game-state').textContent = ending ? '正在结束游戏…' : gameStarted ? (gamePaused ? '游戏已暂停' : '游戏进行中') : '游戏尚未开始';
    $('#admin-start-form').setAttribute('aria-busy',String(starting || lifecycleBusy));
    for (const button of $('#director-list').querySelectorAll('button')) button.disabled = gamePaused || ending || button.parentElement?.parentElement?.getAttribute('aria-busy') === 'true';
  }
  function renderSummary(data) {
    renderGame(data.game);
    const labels = {profiles:'角色档案',pendingProfiles:'待审核',places:'地点',actors:'人物',tasks:'任务',news:'新闻',runs:'运行记录',decisions:'待决事项',pendingDecisions:'待决事项'};
    $('#admin-stats').replaceChildren(...Object.entries(data.stats || {}).filter(([key]) => labels[key]).map(([key,value]) => element('span','',labels[key] + ' ' + value)));
  }
  $('#admin-start-form').addEventListener('submit',async event => {
    event.preventDefault();
    if (!authorized || gameStarted || starting) return;
    starting = true; renderGame(); $('#admin-game-error').hidden = true;
    try {
      const data = await mutation('/api/game/admin/start',{});
      renderGame(data.game || data);
      if (!gameStarted) renderSummary(await request('/api/admin/bootstrap'));
      if (!gameStarted) throw new Error('游戏尚未开始，请重试。');
      publishChange('tiankang-game-updated');
    } catch (error) { $('#admin-game-error').textContent = error.message; $('#admin-game-error').hidden = false; }
    finally { starting = false; renderGame(); }
  });
  async function changeLifecycle(actionName) {
    if (!authorized || lifecycleBusy || starting || !gameStarted) return;
    lifecycleBusy = true; renderGame(); $('#admin-game-error').hidden = true;
    try {
      const data = await mutation('/api/admin/game/' + actionName,{});
      renderGame(data.game || data);
      renderSummary(await request('/api/admin/bootstrap'));
      publishChange('tiankang-game-updated');
      if (actionName === 'end') {
        agentSignature = ''; taskSignature = ''; runs = []; selectedRun = null; nextCursor = null; recordSignature = '';
        $('#run-detail').hidden = true; $('#admin-command-text').value = '';
        $('#admin-budget-form').removeAttribute('data-loaded');
        await loadAgent(); await choose('sessions');
      } else if (panel === 'director') await loadDirector();
    } catch (error) { $('#admin-game-error').textContent = error.message; $('#admin-game-error').hidden = false; }
    finally { lifecycleBusy = false; renderGame(); }
  }
  $('#admin-game-pause').addEventListener('click',() => void changeLifecycle(gamePaused ? 'resume' : 'pause'));
  $('#admin-game-end').addEventListener('click',() => { if (gameStarted && !lifecycleBusy) { $('#admin-end-dialog').showModal(); $('#admin-end-cancel').focus(); } });
  $('#admin-end-cancel').addEventListener('click',() => $('#admin-end-dialog').close());
  $('#admin-end-submit').addEventListener('click',() => { $('#admin-end-dialog').close(); void changeLifecycle('end'); });
  function setAgentOpen(open,focus = false) {
    $('#admin-workspace').dataset.agentOpen = String(open);
    $('#admin-agent-toggle').setAttribute('aria-expanded',String(open));
    if (focus) $(open ? '#admin-command-text' : '#admin-agent-toggle').focus();
  }
  $('#admin-agent-toggle').addEventListener('click',() => setAgentOpen(true,true));
  $('#admin-agent-close').addEventListener('click',() => setAgentOpen(false,true));
  $('#admin-agent').addEventListener('keydown',event => {
    if (event.key === 'Escape' && window.matchMedia?.('(max-width: 1179px)').matches) { event.preventDefault(); setAgentOpen(false,true); }
  });
  function choose(panelName) {
    if (!panels.includes(panelName)) return;
    panel = panelName;
    for (const name of panels) { $('#admin-' + name).hidden = name !== panel; const tab = $('#admin-tab-' + name); tab.setAttribute('aria-selected',String(name === panel)); tab.tabIndex = name === panel ? 0 : -1; }
    history.replaceState(null,'',location.pathname + '#' + panel);
    clearError(); notify();
    return refreshPanel();
  }
  for (const name of panels) {
    $('#admin-tab-' + name).addEventListener('click',() => void choose(name));
    $('#admin-tab-' + name).addEventListener('keydown',event => {
      if (!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return;
      event.preventDefault(); const index = panels.indexOf(name);
      const next = event.key === 'Home' ? 0 : event.key === 'End' ? panels.length - 1 : (index + (event.key === 'ArrowRight' ? 1 : -1) + panels.length) % panels.length;
      $('#admin-tab-' + panels[next]).focus(); void choose(panels[next]);
    });
  }
  function itemButton(title, subtitle, selected, handler) {
    const node = element('button','admin-item'); node.type = 'button'; node.setAttribute('aria-pressed',String(selected));
    node.append(element('strong','',title),element('small','',subtitle)); node.addEventListener('click',handler); return node;
  }
  function actorLabel(row) { return [row.kind === 'player' ? '玩家' + (row.player?.name ? ' · ' + row.player.name : '') : 'NPC', row.active ? '启用' : '停用',row.locationName].filter(Boolean).join(' · '); }
  function renderActors() {
    $('#admin-actor-list').replaceChildren(...(actors.length ? actors.map(row => itemButton(row.name,actorLabel(row),row.id === selectedActor,() => void showActor(row.id))) : [element('p','admin-empty','暂无人物')]));
  }
  function actorSection(container, title, text) {
    if (!text) return;
    const section = element('section','admin-actor-section'); section.append(element('h3','',title),element('p','',text)); container.append(section);
  }
  async function showActor(id) {
    const generation = ++actorGeneration;
    if (selectedActor !== id) { selectedActor = id; actorDetailSignature = ''; renderActors(); }
    const container = $('#admin-actor-detail');
    if (!actorDetailSignature) { container.replaceChildren(element('p','admin-empty','加载中…')); container.setAttribute('aria-busy','true'); }
    try {
      const {actor} = await request('/api/admin/actors/' + encodeURIComponent(id));
      if (generation !== actorGeneration || selectedActor !== id) return;
      const signature = JSON.stringify(actor);
      if (signature === actorDetailSignature) return;
      actorDetailSignature = signature;
      const heading = element('div','admin-actor-heading');
      if (actor.portraitUrl) { const portrait = element('img','admin-actor-photo'); portrait.src = actor.portraitUrl; portrait.alt = actor.name + '照片'; heading.append(portrait); }
      const title = element('div'); title.append(element('h2','',actor.name),element('p','admin-actor-meta',actorLabel(actor))); heading.append(title);
      container.replaceChildren(heading);
      actorSection(container,'档案正文',actor.description);
      actorSection(container,'当前状态',actor.status);
      actorSection(container,'可见范围',actor.visibility === 'private' ? '私密' : '公开');
      actorSection(container,'知情人物',(actor.knownBy || []).map(row => row.name).join('、'));
      actorSection(container,'唤起原因',actor.origin?.reason);
      actorSection(container,'来源',actor.origin?.text);
      if (actor.tasks?.length) {
        const section = element('section','admin-actor-section'); section.append(element('h3','','任务记录'));
        for (const task of actor.tasks) { const card = element('article','admin-actor-task'); card.append(element('p','',task.text),element('small','admin-actor-meta',(adminStateLabels[task.state] || task.state) + ' · ' + date(task.updatedAt || task.createdAt))); if (task.error) card.append(element('p','',task.error)); section.append(card); }
        container.append(section);
      }
    } catch (error) {
      if (generation !== actorGeneration || selectedActor !== id) return;
      actorDetailSignature = ''; container.replaceChildren(element('p','admin-error',error.message));
    } finally { if (generation === actorGeneration) container.setAttribute('aria-busy','false'); }
  }
  async function loadActors() {
    const generation = ++actorListGeneration;
    const query = new URLSearchParams({q:$('#admin-actor-search').value.trim(),kind:$('#admin-actor-kind').value,active:$('#admin-actor-active').value}).toString();
    const data = await request('/api/admin/actors?' + query);
    if (generation !== actorListGeneration) return;
    actors = data.actors || [];
    if (selectedActor && !actors.some(row => row.id === selectedActor)) { selectedActor = null; actorDetailSignature = ''; actorGeneration++; $('#admin-actor-detail').replaceChildren(element('p','admin-empty','选择人物')); $('#admin-actor-detail').setAttribute('aria-busy','false'); }
    const signature = JSON.stringify(actors);
    if (signature !== actorListSignature) { actorListSignature = signature; renderActors(); }
    if (selectedActor) await showActor(selectedActor);
  }
  $('#admin-actor-search-form').addEventListener('submit',event => { event.preventDefault(); void action(event.currentTarget,loadActors); });
  for (const id of ['admin-actor-kind','admin-actor-active']) $('#' + id).addEventListener('change',() => void action($('#admin-actor-search-form'),loadActors));
  function activeProfilePlaces() { return places.filter(row => ['visible','destroyed'].includes(row.status || 'visible')); }
  async function ensurePlaces() {
    const data = await request('/api/admin/places'); places = data.places || []; placeRevision = data.revision;
  }
  function renderProfileList() {
    $('#admin-profile-list').replaceChildren(...(profiles.length ? profiles.map(row => itemButton([row.characterName,row.title].filter(Boolean).join(' · '),[row.author?.username,reviewLabel(row)].filter(Boolean).join(' · '),row.id === profile?.id,() => showProfile(row))) : [element('p','admin-empty','暂无角色档案')]));
  }
  function showProfile(row) {
    profile = row; photo = undefined; ++profileGeneration;
    $('#admin-profile-empty').hidden = true; $('#admin-profile-editor').hidden = false;
    $('#admin-profile-heading').textContent = row.characterName || row.characterId;
    $('#admin-profile-title').value = row.title || ''; $('#admin-profile-text').value = row.text || ''; $('#admin-profile-reason').value = row.review?.reason || '';
    $('#admin-profile-review-summary').replaceChildren(element('span','',row.author?.username || ''),element('span','',reviewLabel(row)),element('span','',date(row.updatedAt)));
    renderProfilePhoto(row.photoUrl); renderProfilePlaces(); renderProfileList();
  }
  function renderProfilePhoto(url) { const img = $('#admin-profile-photo-preview'); img.hidden = !url; if (url) img.src = url; else img.removeAttribute('src'); $('#admin-profile-photo-remove').hidden = !url; }
  function renderProfilePlaces() {
    const selected = new Set(profile?.placeIds || []);
    $('#admin-profile-places').replaceChildren(...activeProfilePlaces().map(row => { const label = element('label','admin-checkbox'); const input = element('input'); input.type = 'checkbox'; input.value = row.id; input.checked = selected.has(row.id); label.append(input,element('span','',row.name)); return label; }));
  }
  async function loadProfiles(keepSelection = true) {
    const params = new URLSearchParams({q:$('#admin-profile-search').value.trim(),status:$('#admin-profile-status').value});
    const data = await request('/api/admin/profiles?' + params); await ensurePlaces(); profiles = data.profiles || [];
    const current = keepSelection && profile && profiles.find(row => row.id === profile.id);
    if (current) showProfile(current);
    else { profile = null; $('#admin-profile-editor').hidden = true; $('#admin-profile-empty').hidden = false; renderProfileList(); }
  }
  $('#admin-profile-search-form').addEventListener('submit',event => { event.preventDefault(); void action(event.currentTarget,() => loadProfiles(false)); });
  $('#admin-profile-status').addEventListener('change',() => void action($('#admin-profile-search-form'),() => loadProfiles(false)));
  $('#admin-profile-editor').addEventListener('submit',event => {
    event.preventDefault(); if (!profile || !event.currentTarget.reportValidity()) return;
    const row = profile;
    const payload = profilePayload(row,{title:$('#admin-profile-title').value,text:$('#admin-profile-text').value,placeIds:Array.from($('#admin-profile-places').querySelectorAll('input')).filter(input => input.checked).map(input => input.value),photo});
    void action(event.currentTarget,async () => { await ensurePlaces(); const activeIds = new Set(activeProfilePlaces().map(row => row.id)); payload.placeIds = payload.placeIds.filter(id => activeIds.has(id)); await mutation('/api/admin/profiles/' + encodeURIComponent(row.id),payload); publishChange(); await loadProfiles(); },'档案已保存，等待审核。');
  });
  for (const approved of [true,false]) $('#admin-profile-' + (approved ? 'approve' : 'reject')).addEventListener('click',() => {
    if (!profile) return; const row = profile;
    const chosen = Array.from($('#admin-profile-places').querySelectorAll('input')).filter(input => input.checked).map(input => input.value).sort();
    const activeIds = new Set(activeProfilePlaces().map(row => row.id));
    if ($('#admin-profile-title').value.trim() !== (row.title || '') || $('#admin-profile-text').value.trim() !== row.text || photo !== undefined || JSON.stringify(chosen) !== JSON.stringify([...(row.placeIds || [])].filter(id => activeIds.has(id)).sort())) { notify('请先保存档案。',true); return; }
    void action($('#admin-profile-editor'),async () => { await mutation('/api/admin/profiles/' + encodeURIComponent(row.id) + '/review',{revision:row.revision,approved,reason:$('#admin-profile-reason').value.trim()}); publishChange(); await loadProfiles(); },approved ? '档案已审核并定档。' : '档案已退回。');
  });
  $('#admin-profile-photo-remove').addEventListener('click',() => { photo = null; renderProfilePhoto(null); });
  $('#admin-profile-photo').addEventListener('change',async event => {
    const file = event.target.files[0]; event.target.value = ''; if (!file || !profile) return;
    const generation = profileGeneration; busy($('#admin-profile-editor'),true); clearError();
    try {
      if (!['image/png','image/jpeg','image/webp'].includes(file.type) || file.size > 12 * 1024 * 1024) throw new Error('请选择不超过12 MB的 PNG、JPG或WebP照片。');
      const url = URL.createObjectURL(file);
      try { const image = new Image(); image.src = url; await image.decode(); if (!image.naturalWidth || image.naturalWidth * image.naturalHeight > 40000000) throw new Error('图片尺寸过大。'); const scale = Math.min(1,1024 / Math.max(image.naturalWidth,image.naturalHeight)); const canvas = document.createElement('canvas'); canvas.width = Math.max(1,Math.round(image.naturalWidth * scale)); canvas.height = Math.max(1,Math.round(image.naturalHeight * scale)); canvas.getContext('2d').drawImage(image,0,0,canvas.width,canvas.height); const result = canvas.toDataURL('image/png'); if (result.length > 2800000) throw new Error('照片过大，请换一张较小的照片。'); if (generation === profileGeneration) { photo = result; renderProfilePhoto(photo); } }
      finally { URL.revokeObjectURL(url); }
    } catch (error) { notify(error.message,true); } finally { busy($('#admin-profile-editor'),false); }
  });
  function confirmDelete(text,erase = false) {
    if (confirmResolve) confirmResolve(null);
    $('#admin-confirm-text').textContent = text; $('#admin-erase-field').hidden = !erase; $('#admin-erase-map').checked = false;
    $('#admin-confirm-dialog').showModal(); $('#admin-confirm-cancel').focus();
    return new Promise(resolve => { confirmResolve = resolve; });
  }
  function endConfirm(value) { $('#admin-confirm-dialog').close(); const resolve = confirmResolve; confirmResolve = null; resolve?.(value); }
  $('#admin-confirm-cancel').addEventListener('click',() => endConfirm(null));
  $('#admin-confirm-dialog').addEventListener('cancel',event => { event.preventDefault(); endConfirm(null); });
  $('#admin-confirm-submit').addEventListener('click',() => endConfirm({eraseMap:$('#admin-erase-map').checked}));
  $('#admin-profile-delete').addEventListener('click',async () => {
    if (!profile) return; const row = profile;
    if (!await confirmDelete(`删除「${row.characterName}」的这份档案及照片？`)) return;
    void action($('#admin-profile-editor'),async () => { await mutation('/api/admin/profiles/' + encodeURIComponent(row.id) + '/delete',{revision:row.revision}); profile = null; publishChange(); await loadProfiles(); },'档案已删除。');
  });
  const commonPlaceFields = new Set(['name','description','region','section']);
  function extraTexts(row) { return Object.fromEntries(Object.entries(row).filter(([key,value]) => typeof value === 'string' && !commonPlaceFields.has(key) && key !== 'id')); }
  function renderPlaceList() {
    const rows = filterPlaces(places,$('#place-search').value);
    $('#place-list').replaceChildren(...(rows.length ? rows.map(row => itemButton(row.name,[row.region,row.section !== row.region ? row.section : '',{deleted:'已删除',hidden:'已隐藏',destroyed:'已损毁'}[row.status]].filter(Boolean).join(' · '),row.id === place?.id,() => showPlace(row))) : [element('p','admin-empty','暂无符合条件的地点')]));
  }
  function showPlace(row) {
    place = row; $('#place-empty').hidden = true; $('#place-editor').hidden = false; $('#place-heading').textContent = row.name;
    $('#place-restore').hidden = row.status !== 'deleted'; $('#place-delete').hidden = row.status === 'deleted';
    for (const key of commonPlaceFields) $('#place-' + key).value = row[key] || '';
    const labels = {number:'编号',sourceHeading:'原文标题',source:'来源链接',sourceSnapshot:'原文文件',kind:'类别',labelMode:'地图标签'};
    $('#place-extra').replaceChildren(...Object.entries(extraTexts(row)).map(([key,value]) => { const label = element('label','admin-field',labels[key] || key); const input = element(value.length > 160 ? 'textarea' : 'input'); if (input.tagName === 'TEXTAREA') input.className = 'admin-short'; input.value = value; input.dataset.field = key; label.append(input); return label; })); renderPlaceList();
  }
  async function loadPlaces() {
    const data = await request('/api/admin/places'); places = data.places || []; placeRevision = data.revision;
    const current = place && places.find(row => row.id === place.id); if (current) showPlace(current); else { place = null; $('#place-editor').hidden = true; $('#place-empty').hidden = false; renderPlaceList(); }
  }
  $('#place-search-form').addEventListener('submit',event => { event.preventDefault(); renderPlaceList(); });
  $('#place-search').addEventListener('input',renderPlaceList);
  $('#place-editor').addEventListener('submit',event => {
    event.preventDefault(); if (!place || !event.currentTarget.reportValidity()) return; const row = place;
    void action(event.currentTarget,async () => {
      const patch = Object.fromEntries(Array.from($('#place-extra').querySelectorAll('input,textarea')).map(input => [input.dataset.field,input.value.trim()])); for (const key of commonPlaceFields) patch[key] = $('#place-' + key).value.trim();
      await mutation('/api/admin/places/' + encodeURIComponent(row.id),{patch,expectedRevision:placeRevision}); publishChange('tiankang-map-updated'); await loadPlaces();
    },'地点已保存。');
  });
  $('#place-delete').addEventListener('click',async () => {
    if (!place) return; const row = place; const confirmed = await confirmDelete(`删除地点「${row.name}」？`,true); if (!confirmed) return;
    void action($('#place-editor'),async () => { await mutation('/api/admin/places/' + encodeURIComponent(row.id) + '/delete',{eraseMap:confirmed.eraseMap,expectedRevision:placeRevision}); place = null; publishChange('tiankang-map-updated'); await loadPlaces(); },'地点已删除。');
  });
  $('#place-restore').addEventListener('click',() => {
    if (!place || place.status !== 'deleted') return; const row = place;
    void action($('#place-editor'),async () => { await mutation('/api/admin/places/' + encodeURIComponent(row.id) + '/restore',{revision:placeRevision}); publishChange('tiankang-map-updated'); await loadPlaces(); },'地点已恢复。');
  });
  async function loadRuns(more = false) {
    const generation = ++runGeneration;
    const params = new URLSearchParams(recordKind === 'calls' ? {q:$('#run-search').value.trim(),role:$('#run-role').value,state:$('#run-state').value} : {q:$('#run-search').value.trim(),kind:recordKind});
    if (more && nextCursor) params.set('before',nextCursor);
    const data = await request('/api/admin/' + (recordKind === 'calls' ? 'runs' : 'dialogues') + '?' + params); if (generation !== runGeneration) return;
    const incoming = recordKind === 'calls' ? data.runs || [] : data.dialogues || [];
    runs = more ? mergeRuns(runs,incoming) : incoming; nextCursor = data.nextCursor || null; historyPaused = more;
    $('#runs-more').hidden = !nextCursor; renderRuns();
  }
  function renderRuns() {
    $('#run-list').replaceChildren(...(runs.length ? runs.map(row => itemButton(recordKind === 'calls' ? [row.actorName,row.role,row.phase].filter(Boolean).join(' · ') : row.title,
      recordKind === 'calls' ? [(adminStateLabels[row.state] || row.state),date(row.createdAt),row.costCny == null ? '' : `${Number(row.costCny).toFixed(4)}元`].filter(Boolean).join(' · ') : `${row.messageCount} 条消息 · ${date(row.updatedAt)}`,
      row.id === selectedRun,() => void showRun(row.id))) : [element('p','admin-empty',recordKind === 'calls' ? '暂无调用记录' : '暂无对话')]));
  }
  function renderDialogueMessage(message) {
    const node = element('article','admin-dialogue-message');
    const heading = element('div','admin-dialogue-heading');
    heading.append(element('strong','',`${message.sender?.name || ''} → ${message.recipient?.name || ''}`),element('time','',date(message.createdAt))); node.append(heading);
    if (message.text) node.append(element('p','admin-dialogue-text',message.text));
    if (message.data !== undefined && message.data !== null) {
      const labels = {title:'标题',body:'正文',summary:'摘要',intent:'行动意图',description:'内容',text:'内容',reason:'理由',message:'回应',rationale:'依据',adjudication:'裁决'};
      let shown = Boolean(message.text);
      if (message.data && typeof message.data === 'object') for (const [key,value] of Object.entries(message.data)) {
        if (!labels[key] || typeof value !== 'string' || !value || value === message.text) continue;
        node.append(element('p','admin-dialogue-text',labels[key] + '：' + value)); shown = true;
      }
      const detail = element('details','admin-dialogue-source'); detail.append(element('summary','','原始消息'),renderData(document,message.data));
      if (!shown) detail.open = true;
      node.append(detail);
    }
    if (message.error || message.state === 'failed') node.append(element('p','admin-error',message.error || adminStateLabels.failed));
    else if (message.state === 'reserved') node.append(element('p','admin-state','等待回应'));
    return node;
  }
  async function showRun(id) {
    const kind = recordKind, changed = selectedRun !== id;
    selectedRun = id; renderRuns();
    const container = $('#run-detail'); container.hidden = false;
    if (changed) { recordSignature = ''; container.replaceChildren(element('p','admin-empty','正在读取…')); }
    container.setAttribute('aria-busy','true');
    try {
      const data = await request('/api/admin/' + (kind === 'calls' ? 'runs/' : 'dialogues/') + encodeURIComponent(id));
      if (id !== selectedRun || kind !== recordKind) return;
      const signature = JSON.stringify(data); if (signature === recordSignature) return; recordSignature = signature;
      const scrollTop = container.scrollTop, atBottom = container.scrollHeight - scrollTop - container.clientHeight < 90;
      if (kind !== 'calls') {
        container.replaceChildren(element('h2','',data.dialogue?.title || '对话'));
        const log = element('div','admin-dialogue-log'); log.setAttribute('role','log');
        log.append(...(data.messages?.length ? data.messages.map(renderDialogueMessage) : [element('p','admin-empty','暂无对话')])); container.append(log);
        if (data.runs?.length) {
          const details = element('details','admin-dialogue-calls'); details.append(element('summary','','调用明细'));
          for (const run of data.runs) {
            const button = itemButton([run.actorName,run.role,run.phase].filter(Boolean).join(' · '),(adminStateLabels[run.state] || run.state) + ' · ' + date(run.createdAt),false,() => void selectRecordKind('calls',run.id)); details.append(button);
          }
          container.append(details);
        }
      } else {
        container.replaceChildren(element('h2','',data.run?.actorName || data.run?.role || '调用明细'));
        for (const [key,title] of [['run','运行'],['input','输入'],['output','输出'],['trace','工具记录'],['task','任务'],['usage','用量'],['error','错误']]) if (data[key] !== undefined && data[key] !== null && data[key] !== '') { const section = element('section','admin-log-section'); section.append(element('h3','',title),renderData(document,data[key])); container.append(section); }
      }
      if (!changed) container.scrollTop = atBottom ? container.scrollHeight : scrollTop;
    }
    catch (error) { notify(error.message,true); }
    finally { if (id === selectedRun && kind === recordKind) container.setAttribute('aria-busy','false'); }
  }
  async function selectRecordKind(kind, id = null) {
    recordKind = kind; selectedRun = null; recordSignature = ''; nextCursor = null; runs = []; historyPaused = false;
    for (const button of document.querySelectorAll('[data-record]')) button.setAttribute('aria-pressed',String(button.dataset.record === kind));
    $('#run-role').hidden = kind !== 'calls'; $('#run-state').hidden = kind !== 'calls';
    const detail = $('#run-detail'); detail.hidden = false; detail.replaceChildren(element('p','admin-empty',kind === 'calls' ? '选择调用记录' : '选择对话'));
    $('#run-list').replaceChildren(element('p','admin-empty','正在读取…'));
    await action($('#admin-runs'),async () => { await loadRuns(); if (id) await showRun(id); });
  }
  for (const button of document.querySelectorAll('[data-record]')) button.addEventListener('click',() => void selectRecordKind(button.dataset.record));
  $('#run-search-form').addEventListener('submit',event => { event.preventDefault(); void action(event.currentTarget,() => loadRuns()); });
  for (const id of ['run-role','run-state']) $('#' + id).addEventListener('change',() => void action($('#run-search-form'),() => loadRuns()));
  $('#runs-more').addEventListener('click',() => void action($('#admin-runs'),() => loadRuns(true)));
  function taskCard(task) {
    const node = element('article','admin-task-card'); node.append(element('h3','',task.text || task.title || '任务'),element('span','admin-task-state',(adminStateLabels[task.state] || task.state || '') + ' · ' + date(task.updatedAt || task.createdAt)));
    if (task.message || task.error) node.append(element('p','',task.message || task.error)); return node;
  }
  async function loadAgent() {
    const data = await request('/api/admin/tasks'); const tasks = data.tasks || [], messages = data.messages || [];
    const signature = JSON.stringify(messages);
    if (signature !== agentSignature) { agentSignature = signature; const log = $('#admin-agent-messages'); const stick = log.scrollHeight - log.scrollTop - log.clientHeight < 90; log.replaceChildren(...(messages.length ? messages.map(row => { const node = element('article','admin-chat-message'); node.append(element('strong','',['admin','player','user'].includes(row.role) ? '陆白' : '管理员 Agent'),element('p','',row.text || row.message || '')); return node; }) : [element('p','admin-empty','暂无对话')])); if (stick) log.scrollTop = log.scrollHeight; }
    const ts = JSON.stringify(tasks); if (ts !== taskSignature) { taskSignature = ts; $('#admin-agent-tasks').replaceChildren(...(tasks.length ? tasks.map(taskCard) : [element('p','admin-empty','暂无任务')])); }
  }
  $('#admin-command-form').addEventListener('submit',event => {
    event.preventDefault(); const text = $('#admin-command-text').value.trim(); if (!text) return; const original = $('#admin-command-text').value;
    const form = event.currentTarget; if (form.getAttribute('aria-busy') === 'true') return;
    busy(form,true); $('#admin-command-error').hidden = true; $('#admin-command-status').hidden = true;
    void (async () => {
      try { await mutation('/api/admin/command',{text}); if ($('#admin-command-text').value === original) $('#admin-command-text').value = ''; $('#admin-command-status').textContent = '已提交。'; $('#admin-command-status').hidden = false; await loadAgent(); }
      catch (error) { $('#admin-command-error').textContent = error.message; $('#admin-command-error').hidden = false; }
      finally { busy(form,false); }
    })();
  });
  $('#admin-command-text').addEventListener('keydown',event => { if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.isComposing && !$('#admin-command-send').disabled) { event.preventDefault(); $('#admin-command-form').requestSubmit(); } });
  async function loadDirector() {
    const data = await request('/api/game/admin/decisions'); const tasks = data.decisions || data.tasks || [];
    const reasons = new Map(Array.from($('#director-list').querySelectorAll('input')).map(input => [input.dataset.taskId,input.value]));
    $('#director-list').replaceChildren(...(tasks.length ? tasks.map(task => {
      const node = taskCard(task);
      if (task.proposal) {
        if (task.proposal.summary && task.proposal.summary !== task.text) node.append(element('p','admin-decision-summary',task.proposal.summary));
        const source = element('details','admin-dialogue-source'); source.append(element('summary','','原始提案'),renderData(document,task.proposal)); node.append(source);
      }
      const input = element('input'); input.maxLength = 1000; input.dataset.taskId = task.id; input.setAttribute('aria-label','裁决原因'); input.placeholder = '裁决原因'; input.value = reasons.get(task.id) || ''; node.append(input);
      const actions = element('div','admin-actions');
      for (const approved of [false,true]) { const button = element('button',approved ? 'primary-button' : 'admin-secondary',approved ? '批准' : '拒绝'); button.type = 'button'; button.disabled = gamePaused; button.addEventListener('click',() => { if (gamePaused) return; void action(node,async () => { await mutation('/api/game/admin/decisions',{taskId:task.id,approved,reason:input.value.trim()}); await loadDirector(); },'裁决已提交。'); }); actions.append(button); }
      node.append(actions); return node;
    }) : [element('p','admin-empty','暂无待管理员裁决事项')]));
  }
  async function loadWorld() {
    await loadImageBrowserStatus(request);
    const data = await request('/api/admin/bootstrap'); const config = data.budget || {};
    if (!$('#admin-budget-form').dataset.loaded) { $('#admin-daily-budget').value = config.dailyBudgetCny ?? ''; $('#admin-max-call').value = config.maxCallCny ?? ''; $('#admin-budget-form').dataset.loaded = '1'; }
    const usage = data.usage;
    if (!usage) return;
    const money = formatCostCny;
    const card = (title,value) => {
      const box=element('section','admin-usage-card'); box.append(element('h2','',title));
      const list=element('dl','admin-usage-values');
      for (const [label,amount] of [['已结算',value.settledCny],['待核预留',value.pendingCny],['文本已结算',value.text?.settledCny],['文本待核',value.text?.pendingCny],['照片已结算',value.portrait?.settledCny],['照片待核',value.portrait?.pendingCny]]) list.append(element('dt','',label),element('dd','',money(amount)));
      box.append(list);
      if (value.remainingCny != null) box.append(element('p','','本日剩余上限 '+money(value.remainingCny)));
      return box;
    };
    $('#admin-usage').replaceChildren(card('本日 · '+usage.daily.day,usage.daily),...(usage.session ? [card(`${usage.session.ended ? '最近一局' : '本局'} · 第 ${usage.session.number} 轮`,usage.session)] : []));
  }
  async function loadSessions() {
    const [data,bootstrap] = await Promise.all([request('/api/admin/game/sessions'),request('/api/admin/bootstrap')]);
    const fees = new Map((bootstrap.usage?.sessions || []).map(row => [row.id,row]));
    const rows = data.sessions || [];
    $('#admin-session-list').replaceChildren(...(rows.length ? rows.map(row => {
      const card = element('article','admin-session');
      const info = element('div');
      info.append(element('h3','',row.title || `第 ${row.number || row.round || row.id} 轮`),element('p','',[date(row.startedAt),date(row.endedAt)].filter(Boolean).join(' — ')));
      const fee=fees.get(row.id);
      if (fee) info.append(element('p','admin-session-cost',`已结算 ${formatCostCny(fee.settledCny)} · 待核 ${formatCostCny(fee.pendingCny)} · 文本 ${formatCostCny(fee.text.settledCny)} · 照片 ${formatCostCny(fee.portrait.settledCny)}`));
      const controls = element('div','admin-session-actions');
      const replay = element('a','admin-secondary','复盘'); replay.href = '/replay.html?session=' + encodeURIComponent(row.id);
      const download = element('a','primary-button','下载日志'); download.href = row.logUrl || '/api/admin/game/sessions/' + encodeURIComponent(row.id) + '/log'; download.setAttribute('download','');
      controls.append(replay,download); card.append(info,controls); return card;
    }) : [element('p','admin-empty','暂无已结束的游戏')]));
  }
  $('#admin-budget-form').addEventListener('submit',event => { event.preventDefault(); if (!event.currentTarget.reportValidity()) return; void action(event.currentTarget,async () => { await mutation('/api/game/admin/config',{dailyBudgetCny:Number($('#admin-daily-budget').value),maxCallCny:Number($('#admin-max-call').value)}); },'模型 API 费用上限已保存。'); });
  async function refreshPanel() {
    if (!authorized) return;
    try {
      if (panel === 'profiles') await loadProfiles();
      else if (panel === 'actors') await loadActors();
      else if (panel === 'places') await loadPlaces();
      else if (panel === 'runs') await loadRuns();
      else if (panel === 'director') await loadDirector();
      else if (panel === 'world') await loadWorld();
      else if (panel === 'sessions') await loadSessions();
      else if (panel === 'map') { const frame = $('#admin-map-frame'); if (!frame.getAttribute('src')) frame.src = frame.dataset.src; }
    } catch (error) { notify(error.message,true); }
  }
  function schedulePoll() {
    stopPolling();
    if (!stopped && authorized && document.visibilityState !== 'hidden') timer = setTimeout(poll,3500);
  }
  async function refreshAdmin(full = true) {
    const generation = accessGeneration, wasAuthorized = authorized;
    const data = await request('/api/admin/bootstrap');
    assertCurrentAccess(generation);
    authorized = true; $('#admin-workspace').hidden = false; $('#admin-start-form').hidden = false;
    renderSummary(data); clearError();
    try {
      await loadAgent();
      if (!wasAuthorized) await choose(panels.includes(location.hash.slice(1)) ? location.hash.slice(1) : panel);
      else if (full) await refreshPanel();
      else if (panel === 'actors') await loadActors();
      else if (panel === 'runs' && !historyPaused) { await loadRuns(); if (selectedRun) await showRun(selectedRun); }
      else if (panel === 'director' && !$('#director-list').querySelector('[aria-busy="true"]') && !$('#director-list').contains(document.activeElement)) await loadDirector();
    } finally { schedulePoll(); }
  }
  $('#admin-refresh').addEventListener('click',() => void action($('#admin-refresh'),() => refreshAdmin()));
  async function poll() {
    stopPolling();
    if (stopped || document.visibilityState === 'hidden' || !authorized || polling) return;
    polling = true;
    try { await refreshAdmin(false); }
    catch (error) { if (!error.stale) notify(error.message,true); }
    finally { polling = false; schedulePoll(); }
  }
  document.addEventListener('visibilitychange',() => { stopPolling(); if (document.visibilityState !== 'hidden' && authorized) void poll(); });
  window.addEventListener('pagehide',() => { stopped = true; accessGeneration++; stopPolling(); });
  window.addEventListener('accountchange',event => {
    const next = event.detail?.user;
    if (next?.isAdmin !== true || next.id !== account?.id) revokeAccess();
    account = next; eligible = next?.isAdmin === true;
    if (!eligible) notify('仅管理员可进入。',true);
  });
  await accountReady;
  if (!eligible) { notify('仅管理员可进入。',true); return; }
  mountImageBrowserControls(request);
  try { await refreshAdmin(); }
  catch (error) { if (!error.stale) notify(error.message,true); }
}

if (typeof document !== 'undefined' && document.querySelector('.admin-page')) void initializeAdmin();
