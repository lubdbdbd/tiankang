import { accountReady, currentUser } from './account.js';
import { createRequestId } from './request-id.js';
import { createSecretaryEditor, secretaryNeedsSetup } from './secretary-editor.js';
import './workspace.js';

const API = '/api/game/';
export const taskStateLabels = Object.freeze({queued:'等待处理', running:'处理中', waiting:'等待进展', awaiting_input:'等待补充', waiting_budget:'等待模型服务', awaiting_player:'等待批准', awaiting_admin:'等待裁定', failed:'处理失败', completed:'已完成', rejected:'已拒绝'});

export function collectionSignature(items) { return JSON.stringify(Array.isArray(items) ? items : []); }
export function gameViewState(data) {
  const started = data?.game?.started === true;
  const paused = started && (data?.game?.paused === true || data?.game?.status === 'paused' || data?.game?.status === 'ending');
  return {waiting:!started,joining:started && !data?.player,playing:started && Boolean(data?.player),paused};
}
export function secretaryConversation(messages, playerId) { return (Array.isArray(messages) ? messages : []).filter(item => (item.role === 'player' || item.role === 'secretary') && (!item.actorId || item.actorId === playerId)); }
export function mergeTaskSnapshots(base, updates) {
  const tasks = new Map((Array.isArray(base) ? base : []).map(task => [task.id,task]));
  for (const task of updates) { const previous = tasks.get(task.id); if (!previous || Number(task.updatedAt || 0) >= Number(previous.updatedAt || 0)) tasks.set(task.id,task); }
  return [...tasks.values()];
}
export function readableText(value) {
  if (value === null || value === undefined) return '';
  if (typeof value !== 'object') return String(value);
  if (Array.isArray(value)) return value.map(readableText).filter(Boolean).join('\n');
  const fields = [value.summary, value.text, value.objective, value.reason, value.message];
  if (Array.isArray(value.steps)) fields.push(...value.steps.map((step, index) => `${index + 1}. ${readableText(step)}`));
  return [...new Set(fields.map(readableText).filter(Boolean))].join('\n') || '计划等待确认';
}
export function taskActions(task) {
  if (task.state === 'awaiting_player') return [{action:'approve',label:'批准',approved:true},{action:'approve',label:'拒绝',approved:false}];
  if (task.state === 'failed') return [{action:'retry',label:'重试'}];
  return [];
}

export function visibleTasks(tasks) {
  return (Array.isArray(tasks) ? tasks : []).filter(task => task.playerTask !== false && (!['completed','rejected'].includes(task.state) || task.hasAction === true || Boolean(task.eventId || task.resolution || task.proposal) || task.kind === 'plan_check'));
}

export function taskProgress(task) {
  if (task.progressMessage) return task.progressMessage;
  if (['awaiting_player','awaiting_admin','failed','waiting_budget','rejected'].includes(task.state)) return '';
  if (task.state === 'completed') return '';
  if (task.availableTick && task.phase === 'execute') return '等待行动完成';
  return ({secretary:'正在处理您的委托',interpret:'正在处理您的委托',npc_consult:'正在联系对方',action_review:'安排已整理，正在确认结果',awaiting_plan:'等待批准',execute:'正在落实安排',secretary_report:'正在向您汇报结果',news_write:'新闻编写',news_review:'新闻审核',publish:'新闻发布',secretary_receive:'正在转达来信'})[task.phase] || '';
}

export function matchingCharacters(candidates, value = '') {
  const normalized = text => String(text || '').normalize('NFKC').toLocaleLowerCase();
  const query = normalized(value).trim();
  return candidates.filter(item => !query || normalized([item.name,item.hint,...(Array.isArray(item.profileTitles) ? item.profileTitles.map(profile => profile.title) : [])].filter(Boolean).join(' ')).includes(query));
}

export function createPoller(run, {delay = 5000, schedule = setTimeout, cancel = clearTimeout, onError = () => {}} = {}) {
  let active = false, timer = null, inflight = null, generation = 0, failures = 0;
  async function tick() {
    if (!active || inflight) return;
    const controller = new AbortController(), currentGeneration = generation;
    inflight = controller;
    try { await run(controller.signal); failures = 0; }
    catch (error) { if (!controller.signal.aborted) { failures++; onError(error); } }
    finally {
      if (inflight === controller) inflight = null;
      if (active && currentGeneration === generation) timer = schedule(tick, Math.min(30000, delay * 2 ** Math.min(failures, 3)));
    }
  }
  return {
    start() { if (active) return; active = true; generation++; void tick(); },
    stop() { active = false; generation++; if (timer !== null) cancel(timer); timer = null; inflight?.abort(); inflight = null; },
    refresh() { if (!active || inflight) return; if (timer !== null) cancel(timer); timer = null; void tick(); },
    get active() { return active; },
  };
}

export function createMutationClient(request, nextId) {
  const pending = new Map();
  return async function mutate(action, payload) {
    const key = action + ':' + JSON.stringify(payload);
    const requestId = pending.get(key) || nextId();
    pending.set(key, requestId);
    try { const response = await request(action, {...payload, requestId}); pending.delete(key); return response; }
    catch (error) { if (error.definite) pending.delete(key); throw error; }
  };
}

export function element(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== '') node.textContent = String(text);
  return node;
}

function timeNode(value) {
  const time = element('time');
  if (!value) return time;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return time;
  time.dateTime = date.toISOString();
  time.textContent = date.toLocaleString('zh-CN', {timeZone:'Asia/Shanghai', month:'numeric', day:'numeric', hour:'2-digit', minute:'2-digit', hour12:false});
  return time;
}

async function request(path, payload, signal) {
  const response = await fetch(API + path, {method:payload === undefined ? 'GET' : 'POST', credentials:'same-origin', cache:'no-store', signal,
    headers:payload === undefined ? {} : {'Content-Type':'application/json','X-Tiankang-Request':'1'}, body:payload === undefined ? undefined : JSON.stringify(payload)});
  if (response.status === 401) { location.replace('/login.html?next=%2F'); const error = new Error('请先登录'); error.definite = true; throw error; }
  let data;
  try { data = await response.json(); } catch { throw new Error('服务暂时不可用，请重试。'); }
  if (!response.ok) { const error = new Error(typeof data.error === 'string' ? data.error : data.error?.message || '操作失败，请重试。'); error.definite = response.status < 500; throw error; }
  return data;
}

export function mergeDirectMessages(previous, incoming) {
  const messages = new Map();
  for (const message of [...previous,...incoming]) if (message && message.id !== undefined) messages.set(String(message.id),message);
  return [...messages.values()].sort((a,b) => Number(a.id) - Number(b.id));
}

export function characterPortrait(actor, className = '') {
  const portrait = element('span',`contact-portrait ${className}`.trim());
  portrait.setAttribute('aria-hidden','true');
  const state = ['queued','generating','ready','failed'].includes(actor?.portraitState) ? actor.portraitState : '';
  const busy = state === 'queued' || state === 'generating';
  portrait.dataset.state = state;
  portrait.setAttribute('aria-busy',String(busy));
  if (busy) portrait.title = '照片生成中';
  else if (state === 'failed') portrait.title = '照片生成失败';
  portrait.append(element('span','contact-initial',Array.from(actor?.name || ' ')[0]));
  if (/^\/api\/(?:game\/portraits|characters\/photos)\/[a-zA-Z0-9_-]+(?:\?v=\d+)?$/.test(actor?.portraitUrl || '')) {
    const photo = element('img'); photo.src = actor.portraitUrl; photo.alt = ''; photo.loading = 'lazy'; photo.decoding = 'async';
    photo.addEventListener('error',() => { photo.hidden = true; portrait.dataset.state = 'failed'; portrait.title = '照片加载失败'; portrait.setAttribute('aria-busy','false'); });
    portrait.append(photo);
  }
  return portrait;
}

function portraitSnapshot(actor) {
  return [actor?.id,actor?.name,actor?.portraitUrl,actor?.portraitState,actor?.portraitRevision];
}

export function createContactsController({request: fetchGame, mutate, getState, onLocate}) {
  const $ = id => document.querySelector('#' + id);
  const dialog = $('contacts-dialog'), workspace = $('contacts-workspace'), list = $('contacts-list');
  const drafts = new Map(), sending = new Set(), retrying = new Set(), readThrough = new Map();
  let contacts = [], selectedId = null, messages = [], selectedContact = null, nextBefore = null, boundPlayerId = null;
  let contactSignature = '', messageSignature = '', headerSignature = '', threadError = '', pending = false, threadLoaded = false, retryMessageId = null;
  let selectionVersion = 0, contactsEpoch = 0, selectionRequest = null, closedRefresh = null, loadingOlder = false, threadLoading = false;
  let threadRequestSequence = 0, lastThreadApplied = 0;
  const narrow = () => window.matchMedia?.('(max-width: 640px)')?.matches === true;
  const playing = () => gameViewState(getState()).playing;
  const threadVisible = () => dialog.open && (!narrow() || workspace.dataset.view === 'conversation') && document.visibilityState !== 'hidden';

  function badge(count) {
    const total = Math.max(0,Number(count) || 0);
    $('contacts-unread').textContent = total > 99 ? '99+' : String(total);
    $('contacts-unread').hidden = !total;
    $('contacts-open').setAttribute('aria-label',total ? `通讯录，${total} 条未读消息` : '通讯录');
  }
  function feedback(text = '', retry = false) {
    $('contacts-status').textContent = text;
    $('contacts-feedback').hidden = !text;
    $('contacts-retry').hidden = !retry;
  }
  function syncControls() {
    const view = gameViewState(getState()), retryBusy = retrying.has(selectedId), busy = sending.has(selectedId) || retryBusy;
    const enabled = view.playing && !view.paused && Boolean(selectedId) && threadLoaded && !threadLoading && !busy;
    $('direct-text').disabled = !enabled;
    $('direct-send').disabled = !enabled || !$('direct-text').value.trim();
    $('direct-form').setAttribute('aria-busy',String(busy));
    $('direct-retry').hidden = !retryMessageId || !threadError;
    $('direct-retry').disabled = !enabled || pending;
    $('conversation-older').disabled = loadingOlder;
    $('conversation-older').hidden = !nextBefore;
    $('direct-status').textContent = retryBusy ? '正在重试…' : busy ? '正在发送…' : threadError || (threadLoading ? '正在加载…' : view.paused ? '游戏已暂停' : pending ? '等待回复…' : '');
    $('direct-status').dataset.error = String(Boolean(threadError));
  }
  function saveDraft() { if (selectedId) drafts.set(selectedId,$('direct-text').value); }
  function renderContactList() {
    const signature = collectionSignature([contacts,selectedId]);
    if (signature === contactSignature && !Array.from(list.querySelectorAll('img')).some(photo => photo.hidden)) return;
    contactSignature = signature;
    const focusedId = document.activeElement?.dataset?.contactId;
    const previousTop = list.scrollTop;
    const rows = contacts.map(contact => {
      const button = element('button','contact-row'); button.type = 'button'; button.dataset.contactId = contact.id;
      button.setAttribute('aria-pressed',String(contact.id === selectedId)); button.setAttribute('aria-controls','conversation-panel');
      const content = element('span','contact-summary'), top = element('span','contact-row-top');
      top.append(element('strong','contact-name',contact.name));
      const unread = Math.max(0,Number(contact.unreadCount) || 0);
      if (unread) { const count = element('span','contact-unread',unread > 99 ? '99+' : unread); count.setAttribute('aria-label',`${unread} 条未读消息`); top.append(count); }
      content.append(top,element('span','contact-preview',contact.lastMessage?.text || '暂无消息'));
      button.append(characterPortrait(contact),content);
      button.addEventListener('click',() => selectContact(contact.id));
      return button;
    });
    list.replaceChildren(...(rows.length ? rows : [element('p','empty-state','暂无联系人')]));
    list.scrollTop = previousTop;
    if (focusedId) rows.find(row => row.dataset.contactId === focusedId)?.focus({preventScroll:true});
    $('contacts-empty').replaceChildren(element('p','',contacts.length ? '选择联系人' : '暂无联系人'));
  }
  function renderHeader() {
    $('conversation-map').disabled=!selectedContact?.locationId;
    const signature = collectionSignature(portraitSnapshot(selectedContact));
    if (signature === headerSignature && !Array.from($('conversation-avatar').querySelectorAll('img')).some(photo => photo.hidden)) return;
    headerSignature = signature;
    $('conversation-avatar').replaceChildren(characterPortrait(selectedContact));
    $('conversation-name').textContent = selectedContact?.name || '';
  }
  function renderMessages({bottom = false, prepend = false} = {}) {
    const signature = collectionSignature([messages,portraitSnapshot(selectedContact),portraitSnapshot(getState()?.player)]);
    if (signature === messageSignature && !Array.from($('conversation-messages').querySelectorAll('img')).some(photo => photo.hidden)) return;
    messageSignature = signature;
    const history = $('conversation-history'), previousTop = history.scrollTop, previousHeight = history.scrollHeight;
    const nearBottom = history.scrollHeight - history.scrollTop - history.clientHeight < 80;
    const nodes = messages.map(message => {
      const own = message.isOwn === true || message.fromActorId === getState()?.player?.id;
      const actor = own ? getState()?.player : selectedContact;
      const article = element('article','direct-message'); article.dataset.messageId = message.id; article.dataset.own = String(own);
      const body = element('div','direct-message-body');
      body.append(element('p','direct-bubble',message.text || ''),timeNode(message.createdAt));
      article.append(characterPortrait(actor,'message-portrait'),body);
      return article;
    });
    $('conversation-messages').replaceChildren(...(nodes.length ? nodes : [element('p','empty-state','暂无消息')]));
    history.scrollTop = prepend ? previousTop + history.scrollHeight - previousHeight : bottom || nearBottom ? history.scrollHeight : previousTop;
  }
  async function markRead() {
    const actorId = selectedId, latest = messages.at(-1)?.id, epoch = contactsEpoch;
    if (!latest || !threadVisible() || !threadLoaded || Number(readThrough.get(actorId) || 0) >= Number(latest)) return;
    try {
      const result = await mutate('conversation/read',{actorId,messageId:latest});
      if (epoch !== contactsEpoch) return;
      readThrough.set(actorId,Math.max(Number(readThrough.get(actorId) || 0),Number(latest)));
      const contact = contacts.find(item => item.id === actorId);
      if (contact && selectedId === actorId) { contact.unreadCount = result.unreadCount || 0; renderContactList(); }
      if (typeof result.totalUnreadCount === 'number') badge(result.totalUnreadCount);
    } catch { /* The next visible poll retries acknowledgement. */ }
  }
  function clearSelection() {
    saveDraft(); selectedId = null; selectedContact = null; messages = []; nextBefore = null; pending = false; retryMessageId = null;
    threadLoaded = false; threadLoading = false; threadError = ''; messageSignature = ''; headerSignature = ''; selectionVersion++;
    selectionRequest?.abort(); selectionRequest = null;
    $('conversation-panel').hidden = true; $('contacts-empty').hidden = false; $('direct-text').value = '';
    $('conversation-messages').replaceChildren(element('p','empty-state','暂无消息'));
    workspace.dataset.view = 'list'; syncControls(); renderContactList();
  }
  async function loadThread(signal, {before, bottom = false} = {}) {
    const actorId = selectedId, version = selectionVersion, load = ++threadRequestSequence;
    if (!actorId || !dialog.open) return;
    const result = await fetchGame('conversation?actorId=' + encodeURIComponent(actorId) + (before ? '&before=' + encodeURIComponent(before) : ''),undefined,signal);
    if (signal?.aborted || version !== selectionVersion || actorId !== selectedId || !dialog.open || load < lastThreadApplied) return;
    lastThreadApplied = load;
    selectedContact = result.contact || selectedContact; renderHeader();
    messages = mergeDirectMessages(messages,Array.isArray(result.messages) ? result.messages : []);
    if (!threadLoaded || before) nextBefore = result.hasMore ? result.nextBefore : null;
    threadLoaded = true; threadLoading = false; pending = result.pending === true; threadError = typeof result.error === 'string' ? result.error : '';
    retryMessageId = Number.isSafeInteger(result.retryMessageId) && result.retryMessageId > 0 ? result.retryMessageId : null;
    renderMessages({bottom,prepend:Boolean(before)}); syncControls();
    await markRead();
  }
  async function selectContact(actorId, {load = true} = {}) {
    const contact = contacts.find(item => item.id === actorId);
    if (!contact) return;
    if (selectedId !== actorId) {
      saveDraft(); selectionRequest?.abort(); selectedId = actorId; selectedContact = contact; selectionVersion++;
      messages = []; nextBefore = null; messageSignature = ''; pending = false; threadError = ''; threadLoaded = false; retryMessageId = null;
      $('direct-text').value = drafts.get(actorId) || '';
      $('conversation-messages').replaceChildren(element('p','empty-state','正在加载…'));
      renderHeader();
    }
    workspace.dataset.view = 'conversation'; $('conversation-panel').hidden = false; $('contacts-empty').hidden = true;
    threadLoading = !threadLoaded; renderContactList(); syncControls();
    if (narrow()) $('conversation-name').focus({preventScroll:true});
    if (!load) return;
    const controller = new AbortController(); selectionRequest = controller;
    try { await loadThread(controller.signal,{bottom:!threadLoaded}); }
    catch (error) { if (!controller.signal.aborted && selectedId === actorId) { threadLoading = false; threadError = error.message; syncControls(); } }
    finally { if (selectionRequest === controller) selectionRequest = null; }
  }
  async function loadContacts(signal) {
    const epoch = contactsEpoch;
    const result = await fetchGame('contacts',undefined,signal);
    if (signal?.aborted || epoch !== contactsEpoch || !playing()) return;
    contacts = (Array.isArray(result.contacts) ? result.contacts : []).filter(contact => typeof contact?.id === 'string' && contact.id);
    badge(result.unreadCount); feedback();
    if (selectedId && !contacts.some(contact => contact.id === selectedId)) clearSelection();
    renderContactList();
    if (dialog.open && !selectedId && contacts.length && !narrow()) await selectContact(contacts[0].id,{load:false});
  }
  const poller = createPoller(async signal => {
    await loadContacts(signal);
    if (selectedId && dialog.open) await loadThread(signal,{bottom:!threadLoaded});
  },{delay:3000,onError(error) {
    feedback(error.message || '加载失败，请重试。',true);
    if (selectedId && !threadLoaded) { threadLoading = false; threadError = error.message; syncControls(); }
  }});
  function afterClose({restoreFocus = true} = {}) {
    saveDraft(); poller.stop(); selectionRequest?.abort(); selectionRequest = null;
    $('contacts-open').setAttribute('aria-expanded','false');
    if (restoreFocus && !$('contacts-open').hidden) $('contacts-open').focus({preventScroll:true});
  }
  function close({restoreFocus = true} = {}) { if (dialog.open) dialog.close(); afterClose({restoreFocus}); }
  function reset() {
    contactsEpoch++; closedRefresh?.abort(); closedRefresh = null;
    close({restoreFocus:false}); clearSelection(); contacts = []; drafts.clear(); readThrough.clear(); sending.clear(); retrying.clear();
    renderContactList(); badge(0); feedback();
  }
  $('contacts-open').addEventListener('click',() => {
    if (!playing()) return;
    workspace.dataset.view = narrow() ? 'list' : selectedId ? 'conversation' : 'list';
    dialog.showModal(); $('contacts-open').setAttribute('aria-expanded','true');
    if (!contacts.length) feedback('正在加载…');
    poller.start();
  });
  $('contacts-close').addEventListener('click',() => close());
  $('conversation-map').addEventListener('click',()=>{if(selectedId&&selectedContact?.locationId){const id=selectedId;close({restoreFocus:false});onLocate?.(id);}});
  dialog.addEventListener('close',() => { if (!dialog.open) afterClose(); });
  dialog.addEventListener('click',event => {
    if (event.target !== dialog) return;
    const bounds = dialog.getBoundingClientRect();
    if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) close();
  });
  $('contacts-retry').addEventListener('click',() => { feedback('正在加载…'); poller.refresh(); });
  $('conversation-back').addEventListener('click',() => {
    saveDraft(); workspace.dataset.view = 'list';
    Array.from(list.querySelectorAll('button')).find(button => button.dataset.contactId === selectedId)?.focus({preventScroll:true});
  });
  $('conversation-older').addEventListener('click',async () => {
    if (!nextBefore || loadingOlder) return;
    loadingOlder = true; syncControls(); const controller = new AbortController(), version = selectionVersion;
    try { await loadThread(controller.signal,{before:nextBefore}); }
    catch (error) { if (version === selectionVersion) threadError = error.message; }
    finally { loadingOlder = false; syncControls(); }
  });
  $('direct-text').addEventListener('input',syncControls);
  $('direct-retry').addEventListener('click',async () => {
    const actorId = selectedId, messageId = retryMessageId, epoch = contactsEpoch, version = selectionVersion, view = gameViewState(getState());
    if (!view.playing || view.paused || !actorId || !messageId || !threadLoaded || threadLoading || pending || sending.has(actorId) || retrying.has(actorId)) return;
    retrying.add(actorId); syncControls();
    try {
      await mutate('conversation/retry',{actorId,messageId});
      if (epoch !== contactsEpoch) return;
      if (selectedId === actorId && version === selectionVersion) {
        lastThreadApplied = ++threadRequestSequence;
        retryMessageId = null; threadError = ''; pending = true; syncControls();
        if (dialog.open) await loadThread();
      }
    } catch (error) { if (epoch === contactsEpoch && selectedId === actorId && version === selectionVersion) threadError = error.message; }
    finally { if (epoch === contactsEpoch) { retrying.delete(actorId); syncControls(); } }
  });
  $('direct-text').addEventListener('keydown',event => {
    if (event.key === 'Enter' && !event.shiftKey && !event.ctrlKey && !event.metaKey && !event.altKey && !event.isComposing && !$('direct-send').disabled) {
      event.preventDefault(); $('direct-form').requestSubmit();
    }
  });
  $('direct-form').addEventListener('submit',async event => {
    event.preventDefault(); const actorId = selectedId, text = $('direct-text').value.trim(), view = gameViewState(getState()), epoch = contactsEpoch;
    if (!view.playing || view.paused || !actorId || !threadLoaded || threadLoading || sending.has(actorId) || retrying.has(actorId) || !text) return;
    const original = $('direct-text').value; sending.add(actorId); threadError = ''; syncControls();
    try {
      const result = await mutate('direct-message',{actorId,text});
      if (epoch !== contactsEpoch) return;
      if (drafts.get(actorId) === original) drafts.delete(actorId);
      if (selectedId === actorId) {
        if ($('direct-text').value === original) $('direct-text').value = '';
        if (result.message) { messages = mergeDirectMessages(messages,[result.message]); renderMessages({bottom:true}); }
      }
      if (dialog.open) poller.refresh();
    } catch (error) { if (epoch === contactsEpoch && selectedId === actorId) threadError = error.message; }
    finally { if (epoch === contactsEpoch) { sending.delete(actorId); syncControls(); } }
  });
  return {
    async openActor(id){if(!playing())return;await loadContacts();if(!contacts.some(c=>c.id===id))return;workspace.dataset.view='conversation';if(!dialog.open)dialog.showModal();$('contacts-open').setAttribute('aria-expanded','true');await selectContact(id);poller.start();},
    sync(data) {
      const playerId = data?.player?.id || null;
      if (playerId !== boundPlayerId) { reset(); boundPlayerId = playerId; }
      const view = gameViewState(data); $('contacts-open').hidden = false; $('contacts-open').disabled = !view.playing;
      if (typeof data?.directUnreadCount === 'number') badge(data.directUnreadCount);
      if (!view.playing && (dialog.open || selectedId || contacts.length)) reset();
      syncControls();
    },
    async refresh(signal) {
      if (!playing() || dialog.open || closedRefresh) return;
      const controller = new AbortController(); closedRefresh = controller;
      signal?.addEventListener('abort',() => controller.abort(),{once:true});
      try { await loadContacts(controller.signal); } catch { /* Opening the address book exposes a retry. */ }
      finally { if (closedRefresh === controller) closedRefresh = null; }
    },
    resume() {
      if (dialog.open && playing() && document.visibilityState !== 'hidden') poller.start();
      else { poller.stop(); selectionRequest?.abort(); closedRefresh?.abort(); }
    },
    reset,
  };
}

async function initGame() {
  const $ = selector => document.querySelector(selector);
  const root = $('#game-root');
  let current = null, lastLoad = 0, lastRenderedLoad = 0, characterSignature = '', newsSignature = '', messageSignature = '', taskSignature = '', attentionSignature = '', connectionError = '';
  let lastSession = undefined, joinCardSignature = '', historyOpen = false, newsFilter='all', selectedNews=null,mapReady=false,pendingMapFocus=null;
  let entryFocusPending=true;
  const acknowledgedTasks = new Map();
  const mutate = createMutationClient((path,payload) => request(path,payload), createRequestId);
  const contactsUI = createContactsController({request,mutate,getState:() => current,onLocate:id=>focusMap('actor',id)});
  const secretaryEditor = createSecretaryEditor({getState:() => current,getUser:currentUser,mutate,
    async onSaved(secretary,characterId) {
      if (current) current.secretary = secretary;
      if (characterId) await mutate('join',{characterId});
      characterSignature = ''; await refresh();
    }});
  function moveMap(host){const frame=$('#game-map');if(host.moveBefore)host.moveBefore(frame,null);else host.append(frame);}
  $('#map-open').addEventListener('click',() => { moveMap($('#map-panel'));$('#map-dialog').showModal(); $('#game-map').tabIndex = 0; loadMap(); });
  $('#map-close').addEventListener('click',() => $('#map-dialog').close());
  $('#map-dialog').addEventListener('close',() => { moveMap($('#game-map-slot'));$('#game-map').tabIndex=gameViewState(current).playing?0:-1; $('#map-open').focus({preventScroll:true}); });
  function setGameView(view){$('#game-layout').dataset.view=view;for(const tab of document.querySelectorAll('.game-tabs button'))tab.setAttribute('aria-pressed',String(tab.dataset.view===view));}
  function pushMapState(){const frame=$('#game-map');if(!frame.getAttribute('src'))return;frame.contentWindow?.postMessage({type:'tiankang-map-scene',scene:current?.mapScene||{schemaVersion:1,active:false,news:[],characters:[],chains:[],locations:[]}},location.origin);if(mapReady&&pendingMapFocus){frame.contentWindow?.postMessage({type:'tiankang-map-focus',...pendingMapFocus},location.origin);pendingMapFocus=null;}}
  function focusMap(kind,id,chain=false){if(!gameViewState(current).playing)return;const scene=current?.mapScene;if(kind==='actor'&&!scene?.characters?.some(c=>c.id===id))return;if(kind==='news'&&!(scene?.news||current?.news||[]).some(n=>String(n.id)===String(id)))return;pendingMapFocus={kind,id,chain};setGameView('map');loadMap();pushMapState();}
  $('#game-map').addEventListener('load',()=>{mapReady=false;pushMapState();});
  window.addEventListener('message',event=>{if(event.origin!==location.origin||event.source!==$('#game-map').contentWindow)return;const value=event.data;if(value?.type==='tiankang-map-ready'){mapReady=true;pushMapState();return;}if(value?.type!=='tiankang-map-select'||!gameViewState(current).playing)return;
    if(value.kind==='news'){const item=(current?.mapScene?.news||current.news||[]).find(n=>String(n.id)===String(value.id));if(!item)return;if(value.fromPlace&&$('#map-dialog').open)$('#map-dialog').close();selectedNews=item.id;newsFilter='all';newsSignature='';renderNews(current?.mapScene?.news||current.news||[]);const card=Array.from($('#news-list').querySelectorAll('[data-news-id]')).find(c=>c.dataset.newsId===String(item.id));card?.scrollIntoView?.({block:'nearest',behavior:'smooth'});if(window.innerWidth<=1100)setGameView('news');}
    else if(value.kind==='actor'){const actor=current?.mapScene?.characters?.find(c=>c.id===value.id);if(!actor)return;if(value.fromPlace&&$('#map-dialog').open)$('#map-dialog').close();if(actor.isPlayer){setGameView('secretary');$('#command-text').focus({preventScroll:true});}else void contactsUI.openActor(actor.id);}
  });
  for(const button of document.querySelectorAll('[data-news-filter]'))button.addEventListener('click',()=>{newsFilter=button.dataset.newsFilter;newsSignature='';renderNews(current?.mapScene?.news||current?.news||[]);});

  function showError(message = '') { $('#game-error').textContent = message; $('#game-error-bar').hidden = !message; }
  function loadMap() { if (!$('#game-map').getAttribute('src')) $('#game-map').setAttribute('src','/map.html?embed=1'); }
  function setFormBusy(form, busy) { form.dataset.busy = String(busy); form.setAttribute('aria-busy', String(busy)); for (const input of form.querySelectorAll('input,select,textarea,button')) input.disabled = busy; }
  function joinCandidates(value = current?.joinableCharacters) { return (Array.isArray(value) ? value : []).filter(item => typeof item.characterId === 'string' && item.characterId); }
  function syncJoinAvailability() {
    const view = gameViewState(current);
    const candidates = joinCandidates(), available = view.joining && !view.paused && candidates.length > 0, busy = $('#join-form').dataset.busy === 'true';
    const selected = candidates.find(item => item.characterId === $('#join-character').value);
    $('#join-character').disabled = !available || busy;
    $('#join-search').disabled = !available || busy;
    $('#join-submit').disabled = !available || busy || !selected;
    $('#join-selected').textContent = selected?.name || '';
    for (const input of $('#join-characters').querySelectorAll('input')) { input.disabled = !available || busy; input.checked = input.value === selected?.characterId; }
    $('#join-empty').hidden = !view.joining || candidates.length > 0;
  }
  function syncGameControls() {
    const view = gameViewState(current), enabled = view.playing && !view.paused && !secretaryNeedsSetup(current);
    $('#command-text').disabled = !enabled || $('#command-form').dataset.busy === 'true';
    $('#command-send').disabled = !enabled || $('#command-form').dataset.busy === 'true';
    for (const control of $('#task-list').querySelectorAll('button,input')) control.disabled = !enabled;
    syncJoinAvailability();
  }
  function renderOptions(select, options, placeholder) {
    const value = select.value;
    const children = [Object.assign(element('option','',placeholder), {value:''})];
    for (const item of options) children.push(Object.assign(element('option','',item.name || item.id), {value:item.id}));
    select.replaceChildren(...children);
    select.value = options.some(item => item.id === value) ? value : '';
  }
  function renderCharacters(joinableCharacters) {
    const signature = collectionSignature([joinableCharacters,current?.player?.id]);
    if (signature === characterSignature) return;
    characterSignature = signature;
    const candidates = joinCandidates(joinableCharacters).map(item => ({...item,id:item.characterId}));
    renderOptions($('#join-character'), candidates, '请选择');
    renderJoinCards();
    syncJoinAvailability();
  }
  function renderJoinCards() {
    const candidates = joinCandidates(), query = $('#join-search').value, items = matchingCharacters(candidates,query);
    const signature = collectionSignature([candidates,query]);
    $('#join-count').textContent = candidates.length ? `${items.length}个角色` : '';
    $('#join-no-match').hidden = !candidates.length || Boolean(items.length);
    if (signature === joinCardSignature) return;
    joinCardSignature = signature;
    const list = $('#join-characters'), focusedId = document.activeElement?.dataset?.characterId;
    const cards = items.map(item => {
      const card = element('label','join-character-card');
      const input = element('input'); input.type = 'radio'; input.name = 'character'; input.value = item.characterId; input.dataset.characterId = item.characterId;
      input.setAttribute('aria-label',item.name || item.characterId); input.checked = $('#join-character').value === item.characterId;
      const names = element('span','join-character-names'); names.append(element('strong','',item.name));
      const titles = [...new Set((Array.isArray(item.profileTitles) ? item.profileTitles : []).map(profile => profile.title))].filter(title => title && title !== item.name);
      for (const title of titles) names.append(element('span','join-character-title',title));
      const content = element('span','join-character-content'); content.append(names);
      if (item.hint) content.append(element('span','join-character-hint',item.hint));
      card.append(content,input);
      input.addEventListener('change',() => { if (input.disabled) return; $('#join-character').value = item.characterId; syncJoinAvailability(); });
      return card;
    });
    list.replaceChildren(...cards);
    if (focusedId) Array.from(list.querySelectorAll('input')).find(input => input.dataset.characterId === focusedId)?.focus({preventScroll:true});
    syncJoinAvailability();
  }
  function renderNews(news) {
    const signature = collectionSignature([news,newsFilter,selectedNews]);
    if (signature === newsSignature) return;
    newsSignature = signature;
    const list = $('#news-list'), previousTop = list.scrollTop;
    const items = [...news].filter(item=>newsFilter==='all'||(item.category||'recent')===newsFilter).sort((a,b) => Number(b.createdAt || 0) - Number(a.createdAt || 0) || Number(b.id) - Number(a.id));
    for(const button of document.querySelectorAll('[data-news-filter]'))button.setAttribute('aria-pressed',String(button.dataset.newsFilter===newsFilter));
    const children = items.map(item => {
      const article = element('article','news-item'+(String(item.id)===String(selectedNews)?' is-map-selected':'')); article.dataset.newsId = item.id;
      const header = element('header','news-meta');
      const ordinal = Number(item.number) || news.findIndex(record => record.id === item.id) + 1;
      const number = element('span','news-number',String(ordinal).padStart(2,'0'));
      number.setAttribute('aria-label',`新闻 ${ordinal}`);
      header.append(number,timeNode(item.publishedAt || item.createdAt));
      article.append(header);
      const kind=item.category||'recent';article.append(element('span','news-category news-category-'+kind,item.categoryLabel||({recent:'最近新闻',ongoing:'持续中新闻',major:'重大影响新闻'}[kind])));
      if (item.title) article.append(element('h3','',item.title));
      article.append(element('p','',item.body ?? item.text ?? ''));
      const actions=element('footer','news-map-actions'),locate=element('button','text-button','地图');locate.type='button';locate.addEventListener('click',()=>focusMap('news',item.id));actions.append(locate);
      if(item.chain){const chain=element('button','text-button news-chain-link',item.chain.title+' · '+item.chain.index+'/'+item.chain.length);chain.type='button';chain.addEventListener('click',()=>focusMap('news',item.id,true));actions.append(chain);}
      article.append(actions);
      return article;
    });
    list.replaceChildren(...(children.length ? children : [element('p','empty-state','暂无新闻')]));
    list.scrollTop = previousTop;
    $('#news-count').textContent = items.length ? String(items.length) : '';
  }
  function renderMessages(messages) {
    const conversation = secretaryConversation(messages,current?.player?.id);
    const signature = collectionSignature(conversation);
    if (signature === messageSignature) return;
    messageSignature = signature;
    const list = $('#secretary-messages'), nearBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 75, previousTop = list.scrollTop;
    const children = conversation.map(item => { const article = element('article','game-message'); article.dataset.messageId = item.id; article.dataset.role = item.role; const header = element('header'); const name = item.role === 'player' ? current?.player?.name || '我' : '秘书'; header.append(element('strong','',name),timeNode(item.createdAt)); article.append(header,element('p','',item.text ?? item.content ?? '')); return article; });
    list.replaceChildren(...(children.length ? children : [element('p','empty-state','暂无消息')]));
    list.scrollTop = nearBottom ? list.scrollHeight : previousTop;
  }
  function renderActivity(data) {
    const activities = (Array.isArray(data.secretaryActivity) ? data.secretaryActivity : []).filter(task => !task.actorId || task.actorId === current?.player?.id);
    const active = activities.find(task => task.state === 'running') || activities[0];
    $('#secretary-activity').hidden = !active;
    if (!active) return;
    $('#secretary-activity-title').textContent = active.state === 'waiting_budget' ? '正在等待服务恢复' : taskProgress(active) || '正在处理您的消息';
    $('#secretary-activity-detail').textContent = String(active.taskTitle || active.text || '').split('\n')[0];
  }
  function makeTaskCard(task) {
    const card = element('article','task-card'); card.dataset.taskId = task.id; card.dataset.state = task.state;
    const title = String(task.taskTitle || task.proposal?.intent?.goal || task.proposal?.summary || task.text || '任务').split('\n')[0];
    card.append(element('h3','',title.length > 88 ? title.slice(0,88) + '…' : title),element('p','task-state',taskStateLabels[task.state] || '等待处理'));
    const progress = taskProgress(task);
    if (progress) card.append(element('p','task-progress',progress));
    if (task.proposal && task.state === 'awaiting_player') {
      const proposal = readableText(task.proposal);
      if (proposal && proposal !== title) card.append(element('p','task-proposal',proposal));
    }
    if (task.resolution) {
      const result = element('div','task-result'), outcome = ({success:'成功',partial:'部分完成',failure:'未达成'})[task.resolution.outcome];
      if (outcome) result.append(element('strong','task-outcome',outcome));
      if (task.resolution.summary) result.append(element('p','',task.resolution.summary));
      const facts = [];
      if (Number.isFinite(task.resolution.durationMinutes)) facts.push(`耗时 ${task.resolution.durationMinutes} 分钟`);
      const costs = (Array.isArray(task.resolution.costs) ? task.resolution.costs : []).filter(cost => cost.actorId === current?.player?.id && Number.isFinite(cost.amount) && cost.amount > 0);
      for (const cost of costs) facts.push(`${cost.resource} −${cost.amount}`);
      if (facts.length) result.append(element('p','task-facts',facts.join(' · ')));
      card.append(result);
    }
    if (task.error) card.append(element('p','task-error',readableText(task.error)));
    card.append(timeNode(task.updatedAt || task.createdAt));
    const actions = taskActions(task);
    if (actions.length) {
      const controls = element('div','task-actions');
      for (const action of actions) { const button = element('button',action.approved === false ? 'secondary-button' : 'primary-button',action.label); button.type = 'button'; button.addEventListener('click', async () => {
        if (gameViewState(current).paused || !gameViewState(current).playing) return;
        controls.querySelectorAll('button').forEach(control => { control.disabled = true; });
        const payload = {taskId:task.operationTaskId || task.id}; if (action.approved !== undefined) payload.approved = action.approved;
        try { const result = await mutate(action.action,payload); acceptTask(result.task); showError(); await refresh(); }
        catch (error) { showError(error.message); }
        finally { syncGameControls(); }
      }); controls.append(button); }
      card.append(controls);
    }
    return card;
  }
  function renderTasks(tasks) {
    const visible = visibleTasks(tasks), signature = collectionSignature(visible);
    if (signature === taskSignature) return;
    taskSignature = signature;
    const active = visible.filter(task => !['completed','rejected'].includes(task.state)).sort((a,b) => Number(b.createdAt || 0) - Number(a.createdAt || 0));
    const history = visible.filter(task => ['completed','rejected'].includes(task.state)).sort((a,b) => Number(b.updatedAt || b.createdAt || 0) - Number(a.updatedAt || a.createdAt || 0));
    const children = active.map(item => makeTaskCard(item));
    if (history.length) {
      const archive = element('details','task-history'); archive.open = historyOpen;
      archive.addEventListener('toggle',() => { historyOpen = archive.open; });
      archive.append(element('summary','',`已结束 ${history.length}`),...history.map(item => makeTaskCard(item)));
      children.push(archive);
    }
    $('#task-list').replaceChildren(...(children.length ? children : [element('p','empty-state','暂无任务')]));
    $('#task-count').textContent = String(active.length);
    const attention = active.filter(task => ['awaiting_player','failed','waiting_budget'].includes(task.state)).map(task => task.id + task.state).join(',');
    if (attention && attention !== attentionSignature) $('#task-panel').open = true;
    attentionSignature = attention;
  }
  function acceptTask(task) {
    if (task?.playerTask === false) return;
    if (!gameViewState(current).playing || !task?.id || task.actorId && task.actorId !== current?.player?.id) return;
    acknowledgedTasks.set(task.id,task);
    const tasks = mergeTaskSnapshots(current?.tasks || [],[task]);
    if (current) current.tasks = tasks;
    renderTasks(tasks);
    $('#task-panel').open = true;
  }
  function render(data) {
    const session = data?.game?.sessionId || data?.game?.startedAt || null;
    if (lastSession !== undefined && session !== lastSession) {
      contactsUI.reset();
      secretaryEditor.reset();
      if ($('#map-dialog').open) $('#map-dialog').close();
      acknowledgedTasks.clear(); characterSignature = ''; newsSignature = ''; messageSignature = ''; taskSignature = ''; attentionSignature = '';
      $('#command-text').value = ''; $('#command-status').textContent = ''; $('#task-panel').open = false; historyOpen = false;
      $('#join-search').value = ''; $('#join-character').value = ''; joinCardSignature = '';
        newsFilter='all';selectedNews=null;pendingMapFocus=null;setGameView('map');
    }
    lastSession = session;
    for (const [id,task] of acknowledgedTasks) if (!data.player || task.actorId && task.actorId !== data.player.id) acknowledgedTasks.delete(id);
    const serverTasks = (Array.isArray(data.tasks) ? data.tasks : []).filter(task => !task.actorId || task.actorId === data.player?.id);
    for (const task of serverTasks) { const accepted = acknowledgedTasks.get(task.id); if (accepted && (Number(task.updatedAt || 0) > Number(accepted.updatedAt || 0) || task.updatedAt === accepted.updatedAt && task.state === accepted.state && task.phase === accepted.phase)) acknowledgedTasks.delete(task.id); }
    data = {...data,tasks:mergeTaskSnapshots(serverTasks,[...acknowledgedTasks.values()])};
    current = data;
    $('#admin-open').hidden = !data.isAdmin;
    const view = gameViewState(data);
    const focused = document.activeElement;
    const focusInJoin = $('#join-panel').contains(focused);
    const focusInBackground = $('#game-layout').contains(focused) || focusInJoin;
    const focusInWaiting = $('#game-waiting').contains(focused);
    root.setAttribute('aria-busy','false');
    $('#game-stage').dataset.state = view.waiting ? 'waiting' : view.joining ? 'joining' : 'playing';
    $('#player-name').textContent = view.playing ? data.player.name : '';
    $('#game-lifecycle-status').textContent = view.paused ? (data.game.status === 'ending' ? '正在结束游戏…' : '游戏已暂停') : '';
    $('#game-lifecycle-status').hidden = !view.paused;
    $('#game-waiting').hidden = !view.waiting;
    $('#join-panel').hidden = !view.joining;
    $('#game-layout').hidden = view.joining;
    $('#game-layout').inert = !view.playing;
    $('#game-layout').setAttribute('aria-hidden',String(!view.playing));
    $('#game-tabs').hidden = !view.playing;
    $('#game-map').tabIndex = view.playing||$('#map-dialog').open ? 0 : -1;
    if(view.playing)loadMap();pushMapState();
    if(view.playing&&entryFocusPending){entryFocusPending=false;const params=new URLSearchParams(location.search||'');const news=params.get('news'),actor=params.get('actor');if(news&&data.mapScene?.news?.some(n=>String(n.id)===news)){selectedNews=Number(news);focusMap('news',news);}else if(actor&&data.mapScene?.characters?.some(c=>c.id===actor)){focusMap('actor',actor);if(actor!==data.player.id)void contactsUI.openActor(actor);}}
    $('#command-text').disabled = !view.playing || $('#command-form').dataset.busy === 'true';
    $('#command-send').disabled = !view.playing || $('#command-form').dataset.busy === 'true';
    renderCharacters(Array.isArray(data.joinableCharacters) ? data.joinableCharacters : []);
    syncJoinAvailability();
    renderNews(view.playing ? (Array.isArray(data.mapScene?.news)?data.mapScene.news:Array.isArray(data.news)?data.news:[]) : []);
    renderMessages(view.playing && Array.isArray(data.messages) ? data.messages : []);
    renderTasks(view.playing && Array.isArray(data.tasks) ? data.tasks : []);
    renderActivity(view.playing ? data : {});
    syncGameControls();
    contactsUI.sync(data);
    if (!data.isAdmin && focused === $('#admin-open')) root.focus({preventScroll:true});
    else if (view.waiting && focusInBackground) $('#game-waiting-enter').focus({preventScroll:true});
    else if (!view.waiting && (focusInWaiting || view.playing && focusInJoin)) (view.joining ? $('#join-heading') : root).focus({preventScroll:true});
    secretaryEditor.sync(data);
  }
  async function refresh(signal) {
    const load = ++lastLoad;
    const data = await request('bootstrap',undefined,signal);
    if (signal?.aborted || load < lastRenderedLoad) return;
    lastRenderedLoad = load; render(data); void contactsUI.refresh(signal);
    if (connectionError && $('#game-error').textContent === connectionError) showError();
    connectionError = '';
  }
  const poller = createPoller(refresh, {onError(error) { root.setAttribute('aria-busy','false'); connectionError = error.message || '加载失败，请重试。'; showError(connectionError); }});

  $('#game-refresh').addEventListener('click', () => { showError(); if (!poller.active) poller.start(); else poller.refresh(); });
  $('#join-search').addEventListener('input',renderJoinCards);
  $('#join-character').addEventListener('change',syncJoinAvailability);
  for (const tab of document.querySelectorAll('[data-view]')) { if (tab.tagName !== 'BUTTON') continue; tab.addEventListener('click', event => { event.preventDefault(); event.stopPropagation(); if (!gameViewState(current).playing) return; $('#game-layout').dataset.view = tab.dataset.view; for (const control of document.querySelectorAll('.game-tabs button')) control.setAttribute('aria-pressed',String(control === tab)); }); }
  $('#join-form').addEventListener('submit', async event => {
    event.preventDefault(); const form = event.currentTarget; const characterId = $('#join-character').value; if (!gameViewState(current).joining || gameViewState(current).paused || !joinCandidates().some(item => item.characterId === characterId) || !form.reportValidity()) return; setFormBusy(form,true);
    try {
      if (!current?.secretary?.configured || current.secretary.confirmedSessionId !== current.game.sessionId) secretaryEditor.open({characterId});
      else { await mutate('join',{characterId}); showError(); characterSignature = ''; await refresh(); }
    }
    catch (error) { showError(error.message); }
    finally { setFormBusy(form,false); syncJoinAvailability(); }
  });
  $('#command-form').addEventListener('submit', async event => {
    event.preventDefault(); const form = event.currentTarget; const text = $('#command-text').value.trim(); if (!gameViewState(current).playing || gameViewState(current).paused || secretaryNeedsSetup(current) || !text) return; const originalText = $('#command-text').value; setFormBusy(form,true); $('#command-status').textContent = '正在发送…';
    try { const result = await mutate('command',{text}); acceptTask(result.task); if (result.task) renderActivity({secretaryActivity:[result.task]}); if ($('#command-text').value === originalText) $('#command-text').value = ''; $('#command-status').textContent = '已收到'; showError(); await refresh(); }
    catch (error) { $('#command-status').textContent = '发送失败'; showError(error.message); }
    finally { setFormBusy(form,false); syncGameControls(); }
  });
  $('#command-text').addEventListener('keydown', event => { if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.isComposing && !$('#command-send').disabled) { event.preventDefault(); $('#command-form').requestSubmit(); } });
  let visibleUserId = currentUser()?.id || null;
  function resume() {
    const userId = currentUser()?.id || null;
    if (userId !== visibleUserId) {
      visibleUserId = userId; poller.stop(); secretaryEditor.reset(); contactsUI.reset(); current = null;
      $('#secretary-messages').replaceChildren(); $('#news-list').replaceChildren(); $('#task-list').replaceChildren(); $('#secretary-activity').hidden = true;
      characterSignature = ''; newsSignature = ''; messageSignature = ''; taskSignature = ''; lastRenderedLoad = ++lastLoad;
    }
    if (document.visibilityState !== 'hidden' && currentUser()) poller.start(); else poller.stop();
    if (currentUser()) contactsUI.resume(); else contactsUI.reset();
  }
  document.addEventListener('visibilitychange',resume);
  window.addEventListener('pagehide',() => { poller.stop(); contactsUI.reset(); });
  window.addEventListener('pageshow',resume);
  window.addEventListener('accountchange',resume);
  await accountReady;
  resume();
}

if (globalThis.document?.querySelector('#game-root')) void initGame();
