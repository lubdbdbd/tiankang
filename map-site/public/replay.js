import { accountReady, currentUser } from './account.js';
import './workspace.js';

const typeLabels = Object.freeze({news:'新闻',event:'事件',message:'对话',communication:'对话',model_call:'Agent 对话',agent:'Agent 对话',task:'任务',audit:'操作',lifecycle:'游戏状态',profile:'人物档案'});
const roleLabels = Object.freeze({secretary:'秘书',npc:'人物',faction:'势力',director:'总导演',news:'新闻',admin:'管理员 Agent',player:'玩家',user:'指令',assistant:'回复',system:'设定',interpret:'秘书',execute:'执行',review:'裁定'});
const stateLabels = Object.freeze({queued:'等待处理',running:'处理中',completed:'已完成',failed:'失败',awaiting_admin:'等待裁定',awaiting_player:'等待批准',waiting_budget:'等待预算',delivered:'已送达',pending:'待送达',rejected:'已拒绝',cancelled:'已取消',reserved:'等待结算',settled:'已结算',unknown:'用量待核',estimated:'已估算'});
const fieldLabels = Object.freeze({summary:'摘要',text:'正文',body:'正文',message:'回应',objective:'目标',reason:'原因',steps:'步骤',mutations:'变更',communications:'对话',recipient:'接收方',recipientId:'接收方',actorId:'人物',actor_id:'人物',resource:'资源',balance:'余额',amount:'数量',locationId:'地点',location_id:'地点',status:'状态',name:'名称',title:'标题',action:'操作',value:'内容',result:'结果',content:'内容',proposal:'计划',visibility:'可见范围',public:'公开',private:'私密',role:'身份',type:'类别',input:'输入',output:'回复',error:'错误',state:'状态',phase:'阶段',event:'事件',plan:'计划',to:'接收方',target:'目标',prompt:'设定',messages:'对话',reply:'回复',news:'新闻',approved:'批准',setting:'设定',actor:'人物'});
const asArray = value => Array.isArray(value) ? value : [];
export function replayParse(value) { if (typeof value !== 'string') return value; try { return JSON.parse(value); } catch { return value; } }
export function replayEntryText(value) {
  const parsed = replayParse(value);
  if (parsed === null || parsed === undefined) return '';
  if (typeof parsed === 'boolean') return parsed ? '是' : '否';
  if (typeof parsed !== 'object') return String(parsed);
  if (Array.isArray(parsed)) return parsed.map(replayEntryText).filter(Boolean).join('\n');
  return Object.entries(parsed).filter(([,item]) => item !== null && item !== undefined && item !== '').map(([key,item]) => `${fieldLabels[key] || key}：${replayEntryText(item)}`).join('\n');
}
function category(type) { return ['message','communication','model_call','agent'].includes(type) ? 'conversation' : type; }
export function replayTimeline(data) {
  let rows = asArray(data?.timeline);
  if (!rows.length) rows = [['news',data?.news],['event',data?.events],['message',data?.messages],['communication',data?.communications],['model_call',data?.agentRuns],['task',data?.tasks]].flatMap(([type,items]) => asArray(items).map(row => ({type,at:row.createdAt || row.created_at || row.updated_at,data:row})));
  else if (!rows.some(row => row.type === 'task')) rows = [...rows,...asArray(data?.tasks).map(row => ({type:'task',at:row.createdAt || row.created_at || row.updated_at,data:row}))];
  return rows.map((row,index) => ({...row,id:`${row.type}-${row.data?.id ?? row.data?.seq ?? index}-${index}`,category:category(row.type),at:row.at || row.createdAt || row.created_at || row.data?.createdAt || row.data?.created_at || 0,data:row.data || row})).sort((a,b) => Number(a.at) - Number(b.at));
}
export function filterReplayEntries(rows,{type = '',query = '',actor = ''} = {}) {
  const q = query.trim().toLocaleLowerCase();
  return rows.filter(row => (!type || row.category === type) && (!actor || [row.data.actor_id,row.data.actorId,row.data.sender_actor_id,row.data.recipient_actor_id].includes(actor)) && (!q || replayEntryText(row.data).toLocaleLowerCase().includes(q)));
}
export function replayCharacters(data) {
  const rows = asArray(data?.characters).map(row => ({...row,profiles:[...asArray(row.profiles)]}));
  const groups = new Map(rows.map(row => [row.character_id || row.characterId || row.id,row]));
  for (const profile of asArray(data?.profiles)) {
    const identity = profile.character_id || profile.characterId || 'profile-' + profile.id;
    let character = groups.get(identity);
    if (!character) {
      character = {id:'archive-' + identity,character_id:identity,name:profile.characterName || profile.character_name || profile.name || profile.title || '人物档案',profiles:[]};
      rows.push(character); groups.set(identity,character);
    }
    if (!character.profiles.some(row => row.id === profile.id)) character.profiles.push(profile);
  }
  return rows;
}
function node(tag,className,text) { const result = document.createElement(tag); if (className) result.className = className; if (text !== undefined) result.textContent = String(text); return result; }
function date(value,full = false) { const parsed = new Date(value); return value && Number.isFinite(parsed.getTime()) ? parsed.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',...(full ? {year:'numeric'} : {}),month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false}) : ''; }
function safePhoto(value) { return typeof value === 'string' && (/^data:image\/(png|jpeg|webp);base64,/.test(value) || /^\/api\/characters\/profiles\//.test(value) || /^\/api\/game\/replays\/session-[a-f0-9]{32}\/assets\/[a-f0-9]{64}$/.test(value)); }

export async function initializeReplay() {
  const $ = selector => document.querySelector(selector);
  let sessions = [], data = null, rows = [], profileRows = [], activeId = '', activeTab = 'timeline', generation = 0, viewGeneration = 0, nextCursor = null, total = 0;
  let characters = new Map();
  async function request(path,signal) {
    const response = await fetch(path,{credentials:'same-origin',cache:'no-store',signal});
    if (response.status === 401) { location.replace('/login.html?next=' + encodeURIComponent(location.pathname + location.search)); throw new Error('请先登录'); }
    let result; try { result = await response.json(); } catch { throw new Error('加载失败，请重试。'); }
    if (!response.ok) throw new Error(result.error?.message || result.error || '加载失败，请重试。');
    return result;
  }
  function error(message = '') { $('#replay-error').textContent = message; $('#replay-error').hidden = !message; }
  function characterName(id) { return characters.get(id)?.name || id || ''; }
  function renderSessions() {
    $('#replay-session-list').replaceChildren(...sessions.map(row => {
      const button = node('button','replay-session'); button.type = 'button'; button.setAttribute('aria-pressed',String(row.id === activeId));
      button.append(node('strong','',row.title || `第 ${row.number} 轮`),node('span','',date(row.startedAt,true)),node('small','',row.endedAt ? '结束于 ' + date(row.endedAt) : ''));
      button.addEventListener('click',() => { if (row.id !== activeId) void selectSession(row.id); }); return button;
    }));
    $('#replay-session-select').replaceChildren(...sessions.map(row => { const option = node('option','',row.title || `第 ${row.number} 轮`); option.value = row.id; return option; }));
    $('#replay-session-select').value = activeId;
    $('#replay-empty').hidden = sessions.length > 0;
    $('#replay-workspace').hidden = !sessions.length;
    $('#replay-session-select').disabled = !sessions.length;
  }
  function metadata(row) {
    const result = [];
    if (row.sender_actor_id) result.push(`${characterName(row.sender_actor_id)} → ${characterName(row.recipient_actor_id)}`);
    else if (row.actor_id || row.actorId || row.actorName) result.push(row.actorName || characterName(row.actor_id || row.actorId));
    const role = row.role || row.agentRole;
    if (role && role !== 'done' && !result.includes(roleLabels[role])) result.push(roleLabels[role] || role);
    if (roleLabels[row.phase] && row.phase !== 'done' && roleLabels[row.phase] !== roleLabels[role]) result.push(roleLabels[row.phase]);
    return result.filter(Boolean).join(' · ');
  }
  function addText(container,text,className = '') { if (text) container.append(node('p',className,text)); }
  function details(container,title,value) {
    if (value === undefined || value === null || value === '') return;
    const content = replayEntryText(value); if (!content) return;
    const disclosure = node('details','replay-details'); disclosure.append(node('summary','',title),node('div','replay-structured',content)); container.append(disclosure);
  }
  function entryCard(entry) {
    const row = entry.data, article = node('article','replay-entry');
    const heading = node('header','replay-entry-header');
    const label = node('span','replay-kind',typeLabels[entry.type] || '记录'); const time = node('time','',date(entry.at)); if (entry.at && Number.isFinite(new Date(entry.at).getTime())) time.dateTime = new Date(entry.at).toISOString();
    heading.append(label,node('span','replay-speaker',metadata(row)),time); article.append(heading);
    if (row.title) article.append(node('h3','',row.title));
    if (entry.type === 'model_call' || entry.type === 'agent') {
      const output = replayParse(row.output);
      const text = typeof output === 'object' && output !== null ? output.summary || output.text || output.message || output.reply || '' : output;
      addText(article,row.text || text);
      if (output && (!text || typeof output === 'object')) details(article,'完整回复',output);
      details(article,'输入',row.input || row.messages); details(article,'完整对话',row.trace); if (row.error) addText(article,replayEntryText(row.error),'replay-entry-error');
    } else {
      addText(article,row.body || row.text || row.summary || row.message);
      if (row.proposal) details(article,'计划',row.proposal);
      if (row.mutations) details(article,'状态变更',row.mutations);
      if (row.detail) details(article,'详情',row.detail);
      if (row.error) addText(article,replayEntryText(row.error),'replay-entry-error');
    }
    if (row.state && entry.type !== 'model_call') addText(article,stateLabels[row.state] || row.state,'replay-entry-state');
    if (entry.hasDetail) {
      const disclosure = node('details','replay-details');
      disclosure.append(node('summary','','详情'));
      let loaded = false, loading = false, content = null;
      const round = activeId;
      disclosure.addEventListener('toggle',async () => {
        if (!disclosure.open || loaded || loading) return;
        loading = true;
        if (!content) { content = node('div','replay-structured'); disclosure.append(content); }
        content.textContent = '正在加载…';
        try {
          const detail = await request('/api/game/replays/' + encodeURIComponent(round) + '/entries/' + encodeURIComponent(entry.id));
          const full = detail.data;
          content.textContent = replayEntryText(full.body || full.text || full.summary || full.message || full.output || '');
          details(content,'计划',full.proposal); details(content,'状态变更',full.mutations); loaded = true;
        } catch (failure) { content.textContent = failure.message; }
        finally { loading = false; }
      });
      article.append(disclosure);
    }
    return article;
  }
  function renderEntries() {
    if (!data) return;
    $('#replay-result-count').textContent = `${total} 条记录`;
    const list = $('#replay-timeline');
    list.replaceChildren(...(rows.length ? rows.map(entryCard) : [node('p','replay-blank','暂无符合条件的记录')]));
    $('#replay-more').hidden = nextCursor === null;
  }
  function renderCharacters() {
    const all = profileRows;
    $('#replay-character-list').replaceChildren(...(all.length ? all.map(row => {
      const card = node('article','replay-character'); const head = node('header','replay-character-heading');
      const photo = row.photoDataUrl || row.portraitDataUrl || row.portrait_url;
      if (safePhoto(photo)) { const image = node('img','replay-portrait'); image.src = photo; image.alt = row.name; image.loading = 'lazy'; head.append(image); }
      const title = node('div'); title.append(node('h3','',row.name)); if (row.status) title.append(node('p','replay-character-status',row.status)); head.append(title); card.append(head);
      if (row.description) addText(card,row.description);
      const before = row.initial;
      if (before && (before.description !== row.description || before.status !== row.status || before.location_id !== row.location_id)) details(card,'初始状态',{...(before.status ? {status:before.status} : {}),...(before.location_id ? {location_id:data.placeNames?.[before.location_id] || before.location_id} : {}),...(before.description !== row.description && before.description ? {text:before.description} : {})});
      if (row.location_id) addText(card,'地点：' + (data.placeNames?.[row.location_id] || row.location_id),'replay-character-status');
      const resources = asArray(row.resources);
      if (resources.length) details(card,'资源',resources.map(item => ({name:item.resource,balance:Number(item.balance) / 1000000})));
      const memories = asArray(row.memories);
      if (memories.length) details(card,'记忆',memories.map(item => ({type:item.type,text:item.text})));
      const plans = asArray(row.plans);
      if (plans.length) details(card,'计划',plans.map(item => ({text:item.text,state:stateLabels[item.state] || item.state})));
      const profiles = asArray(row.profiles).length ? row.profiles : asArray(data.profiles).filter(profile => (profile.character_id || profile.characterId) === (row.character_id || row.characterId || row.id));
      for (const profile of profiles) {
        const section = node('section','replay-profile'); section.append(node('h4','',profile.title || '人物档案'));
        if (profile.author?.username || profile.authorName) addText(section,profile.author?.username || profile.authorName,'replay-profile-author');
        addText(section,profile.text);
        if (safePhoto(profile.photoDataUrl)) { const image = node('img','replay-profile-photo'); image.src = profile.photoDataUrl; image.alt = profile.title || row.name; image.loading = 'lazy'; section.append(image); }
        if (asArray(profile.history).length) {
          const history = node('details','replay-details'); history.append(node('summary','',`档案记录 · ${profile.history.length}`));
          for (const version of profile.history) {
            const record = node('section','replay-profile-version'); record.append(node('h5','',`第 ${version.revision} 版 · ${date(version.saved_at || version.created_at)}`)); addText(record,version.text);
            const photo = version.photoDataUrl || (version.photo?.encoding === 'base64' ? 'data:image/png;base64,' + version.photo.data : '');
            if (safePhoto(photo)) { const image = node('img','replay-profile-photo'); image.src = photo; image.alt = profile.title || row.name; image.loading = 'lazy'; record.append(image); }
            history.append(record);
          }
          section.append(history);
        }
        card.append(section);
      }
      return card;
    }) : [node('p','replay-blank','暂无符合条件的人物')]));
    $('#replay-result-count').textContent = `${total} 位人物`;
    $('#replay-more').hidden = nextCursor === null;
  }
  function renderView() {
    const profiles = activeTab === 'characters';
    $('#replay-timeline').hidden = profiles; $('#replay-character-list').hidden = !profiles; $('#replay-more').hidden = profiles;
    $('#replay-type').hidden = activeTab !== 'timeline';
    for (const button of document.querySelectorAll('[data-replay-tab]')) button.setAttribute('aria-pressed',String(button.dataset.replayTab === activeTab));
    if (profiles) renderCharacters(); else renderEntries();
  }
  function acceptPage(result,append = false) {
    total = result.total; nextCursor = result.nextCursor;
    if (activeTab === 'characters') profileRows = append ? [...profileRows,...asArray(result.entries)] : asArray(result.entries);
    else rows = append ? [...rows,...asArray(result.entries)] : asArray(result.entries);
    renderView();
  }
  async function loadView(append = false) {
    if (!data) return;
    const version = ++viewGeneration, round = activeId;
    const query = new URLSearchParams({view:activeTab,limit:'40'});
    if (activeTab === 'timeline' && $('#replay-type').value) query.set('type',$('#replay-type').value);
    if ($('#replay-search').value.trim()) query.set('q',$('#replay-search').value.trim());
    if ($('#replay-actor').value) query.set('actor',$('#replay-actor').value);
    if (append && nextCursor !== null) query.set('cursor',String(nextCursor));
    error(); $('#replay-more').disabled = true; $('#replay-main').setAttribute('aria-busy','true');
    try {
      const result = await request('/api/game/replays/' + encodeURIComponent(round) + '?' + query);
      if (version !== viewGeneration || round !== activeId) return;
      acceptPage(result,append);
    } catch (failure) { if (version === viewGeneration && round === activeId) error(failure.message); }
    finally { if (version === viewGeneration) { $('#replay-more').disabled = false; $('#replay-main').setAttribute('aria-busy','false'); } }
  }
  async function selectSession(id) {
    const load = ++generation; ++viewGeneration; activeId = id; data = null; rows = []; profileRows = []; nextCursor = null; activeTab = 'timeline'; error();
    for (const selector of ['#replay-search','#replay-type','#replay-actor']) $(selector).value = '';
    $('#replay-more').disabled = false;
    renderSessions(); $('#replay-content').hidden = true; $('#replay-loading').hidden = false; $('#replay-main').setAttribute('aria-busy','true');
    history.replaceState(null,'','/replay.html?session=' + encodeURIComponent(id));
    try {
      const result = await request('/api/game/replays/' + encodeURIComponent(id));
      if (load !== generation) return;
      data = result; characters = new Map(asArray(result.characters).map(row => [row.id,row]));
      const session = result.session || sessions.find(row => row.id === id) || {};
      $('#replay-round-title').textContent = session.title || `第 ${session.number} 轮`;
      $('#replay-period').textContent = [date(session.startedAt,true),date(session.endedAt,true)].filter(Boolean).join(' — ');
      $('#replay-counts').replaceChildren(...[['人物',characters.size],['新闻',result.counts.news],['对话',result.counts.conversations],['事件',result.counts.events]].map(([title,value]) => { const item = node('span'); item.append(node('strong','',value),node('span','',title)); return item; }));
      $('#replay-actor').replaceChildren(Object.assign(node('option','','全部人物'),{value:''}),...[...characters.values()].map(row => Object.assign(node('option','',row.name),{value:row.id})));
      const download = $('#replay-download'); download.hidden = currentUser()?.isAdmin !== true; download.href = session.logUrl || '/api/admin/game/sessions/' + encodeURIComponent(id) + '/log';
      $('#replay-content').hidden = false; acceptPage(result);
    } catch (failure) { if (load === generation) error(failure.message); }
    finally { if (load === generation) { $('#replay-loading').hidden = true; $('#replay-main').setAttribute('aria-busy','false'); } }
  }
  async function loadSessions() {
    error(); $('#replay-main').setAttribute('aria-busy','true'); $('#replay-loading').hidden = false;
    try {
      const result = await request('/api/game/replays'); sessions = asArray(result.sessions); renderSessions();
      const requested = new URLSearchParams(location.search).get('session');
      const selected = sessions.find(row => row.id === requested) || sessions[0];
      if (selected) await selectSession(selected.id);
    } catch (failure) { error(failure.message); }
    finally { $('#replay-loading').hidden = true; $('#replay-main').setAttribute('aria-busy','false'); }
  }
  $('#replay-refresh').addEventListener('click',() => void loadSessions());
  $('#replay-session-select').addEventListener('change',event => void selectSession(event.target.value));
  for (const button of document.querySelectorAll('[data-replay-tab]')) button.addEventListener('click',async () => { activeTab = button.dataset.replayTab; await loadView(); });
  for (const id of ['replay-search','replay-type','replay-actor']) $('#' + id).addEventListener(id === 'replay-search' ? 'input' : 'change',() => loadView());
  $('#replay-more').addEventListener('click',() => loadView(true));
  await accountReady;
  if (currentUser()) await loadSessions();
  window.addEventListener('accountchange',event => { if (!event.detail?.user) { generation++; viewGeneration++; activeId = ''; characters.clear(); sessions = []; data = null; rows = []; profileRows = []; $('#replay-content').hidden = true; renderSessions(); } });
}
if (globalThis.document?.querySelector('#replay-main')) void initializeReplay();
