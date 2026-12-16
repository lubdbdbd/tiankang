import { accountReady, currentUser } from './account.js';
import './workspace.js';

const $ = selector => document.querySelector(selector);
const dialog = $('#character-dialog');
const editor = $('#character-editor');
let characters = [], selected = null, filter = 'all', busy = false, imageBusy = false;
let generation = 0, photoGeneration = 0, photo = undefined, requestId = null, failedPayload = null;
let deletion = null;
let places = [], placesLoaded = false, placesLoading = null, placesError = '', selectedPlaces = new Set();
const placeIndex = new Map();
const initialFilter = new URLSearchParams(location.search).get('filter');
if (['all', 'mine'].includes(initialFilter)) filter = initialFilter;
for (const button of document.querySelectorAll('[data-filter]')) button.setAttribute('aria-pressed', String(button.dataset.filter === filter));

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function message(selector, text = '') {
  const node = $(selector);
  node.textContent = text;
  node.hidden = !text;
}

async function request(path = '', payload) {
  const response = await fetch('/api/characters' + path, {
    method: payload === undefined ? 'GET' : 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: payload === undefined ? {} : {'Content-Type': 'application/json', 'X-Tiankang-Request': '1'},
    body: payload === undefined ? undefined : JSON.stringify(payload),
  });
  let result;
  try { result = await response.json(); } catch { throw new Error('暂时无法连接，请稍后重试。'); }
  if (response.status === 401) {
    location.assign('/login.html?next=' + encodeURIComponent(location.pathname + location.hash));
    throw new Error('请先登录。');
  }
  if (!response.ok) throw new Error(result.error || '操作失败，请重试。');
  return result;
}

function renderList() {
  const query = $('#character-search').value.trim().toLocaleLowerCase();
  const list = $('#character-list');
  list.replaceChildren();
  const completed = characters.filter(c => c.profileCount > 0).length;
  const presets = characters.filter(c => !c.custom).length;
  const custom = characters.length - presets;
  $('#character-count').textContent = `${presets}个预设角色 · ${completed}个已写作` + (custom ? ` · ${custom}个玩家创建` : '');
  const visible = characters.filter(c => (!query || (c.name + c.hint + (c.profileTitles || []).map(item => item.title).join(' ')).toLocaleLowerCase().includes(query))
    && (filter === 'all' || filter === 'mine' && c.writtenByMe));
  if (!visible.length) {
    list.append(element('p', 'character-message', '暂无符合条件的角色'));
    return;
  }
  for (const group of ['玩家创建', '优先写作', '历史与传说']) {
    const items = visible.filter(c => c.group === group);
    if (!items.length) continue;
    const section = element('section', 'character-section');
    const heading = element('h3', '', group);
    heading.append(element('span', '', String(items.length)));
    const grid = element('div', 'character-grid');
    for (const item of items) {
      const card = element('button', 'character-card' + (item.custom ? ' is-custom' : '') + (item.profileCount ? ' is-complete' : ''));
      card.type = 'button';
      card.dataset.characterId = item.id;
      const names = element('div', 'character-titles');
      names.append(element('h4', '', item.name));
      for (const title of [...new Set((item.profileTitles || []).map(profile => profile.title))].filter(title => title && title !== item.name)) names.append(element('span', 'character-profile-title', title));
      card.append(names);
      if (item.hint) card.append(element('p', '', item.hint));
      const footer = element('footer');
      footer.append(element('span', 'character-status', item.profileCount ? `已写作 · ${item.profileCount}份档案` : '待写作'));
      footer.append(element('span', '', item.writtenByMe ? '我已写作' : '查看 / 写作'));
      card.append(footer);
      card.addEventListener('click', () => openCharacter(item.id));
      grid.append(card);
    }
    section.append(heading, grid);
    list.append(section);
  }
}

async function loadList() {
  message('#character-page-error');
  $('#character-retry').hidden = true;
  try {
    characters = (await request()).characters;
    renderList();
    return true;
  } catch (error) {
    message('#character-page-error', error.message || '加载失败，请重试。');
    $('#character-retry').hidden = false;
    $('#character-count').textContent = '';
    return false;
  }
}

function changedContent() { failedPayload = null; requestId = null; }
function publishCharacterChange() {
  try { localStorage.setItem('tiankang-character-updated', `${Date.now()}-${newRequestId()}`); } catch {}
}
function defaultPlaces() { return selected?.defaultPlaceIds || []; }

async function loadPlaces() {
  if (placesLoading) return placesLoading;
  placesError = '';
  placesLoading = (async () => {
    try {
      places = (await request('/places')).places;
      placeIndex.clear();
      for (const place of places) placeIndex.set(place.id, place);
      placesLoaded = true;
    } catch (error) { placesError = error.message || '地点加载失败，请重试。'; }
    finally {
      placesLoading = null;
      renderPlacePicker();
      renderLinkedPlaces();
    }
  })();
  renderPlacePicker();
  return placesLoading;
}

function renderLinkedPlaces() {
  const container = $('#character-linked-places');
  container.replaceChildren();
  const related = (selected?.placeIds || []).map(id => placeIndex.get(id)).filter(Boolean);
  container.hidden = !related.length;
  if (!related.length) return;
  container.append(element('span', 'character-places-label', '关联地点'));
  for (const place of related) {
    const link = element('a', '', place.name);
    link.href = '/map.html#' + encodeURIComponent(place.id);
    container.append(link);
  }
}

function renderPlaceSelection() {
  const defaults = new Set(defaultPlaces());
  const ids = new Set([...defaults, ...selectedPlaces]);
  $('#character-place-count').textContent = ids.size ? `已选${ids.size}处` : '';
  const container = $('#character-place-selection');
  container.replaceChildren();
  for (const id of ids) {
    const place = placeIndex.get(id);
    if (!place) continue;
    const chip = element('span', 'character-place-chip');
    chip.append(element('span', '', place.name));
    if (defaults.has(id)) chip.append(element('small', '', '默认'));
    else {
      const remove = element('button', '', '×');
      remove.type = 'button';
      remove.setAttribute('aria-label', '移除关联地点' + place.name);
      remove.disabled = busy || imageBusy;
      remove.addEventListener('click', () => {
        selectedPlaces.delete(id);
        changedContent();
        renderPlaceSelection();
        const checkbox = Array.from($('#character-place-options').querySelectorAll('input')).find(input => input.value === id);
        if (checkbox) { checkbox.checked = false; checkbox.focus({preventScroll:true}); }
        else $('#character-place-search').focus({preventScroll:true});
      });
      chip.append(remove);
    }
    container.append(chip);
  }
}

function renderPlacePicker() {
  renderPlaceSelection();
  message('#character-place-error', placesError);
  $('#character-place-retry').hidden = !placesError;
  $('#character-place-search').disabled = !placesLoaded || busy || imageBusy;
  const container = $('#character-place-options');
  container.replaceChildren();
  if (!placesLoaded) {
    if (!placesError) container.append(element('p', 'character-place-state', '正在加载地点…'));
    return;
  }
  const query = $('#character-place-search').value.trim().toLocaleLowerCase();
  const defaults = new Set(defaultPlaces());
  const matches = places.filter(place => !query || [place.name, place.section, place.region].join(' ').toLocaleLowerCase().includes(query));
  if (!matches.length) container.append(element('p', 'character-place-state', '暂无符合条件的地点'));
  for (const place of matches) {
    const label = element('label', 'character-place-option');
    const input = element('input');
    input.type = 'checkbox'; input.value = place.id;
    input.dataset.fixed = String(defaults.has(place.id));
    input.checked = defaults.has(place.id) || selectedPlaces.has(place.id);
    input.disabled = busy || imageBusy || defaults.has(place.id);
    if (defaults.has(place.id)) input.title = '默认关联地点';
    const text = element('span');
    text.append(element('span', '', place.name));
    const context = [place.section, defaults.has(place.id) ? '默认关联' : ''].filter(Boolean).join(' · ');
    if (context) text.append(element('small', '', context));
    label.append(input, text);
    input.addEventListener('change', () => {
      if (input.checked) selectedPlaces.add(place.id); else selectedPlaces.delete(place.id);
      changedContent(); renderPlaceSelection();
    });
    container.append(label);
  }
}

function renderDetail() {
  deletion = null;
  $('#character-delete-confirm').hidden = true;
  $('#character-title').textContent = selected.name;
  $('#character-hint').textContent = selected.hint || '';
  $('#character-hint').hidden = !selected.hint;
  $('#character-read').hidden = false;
  editor.hidden = true;
  const mine = selected.profiles.find(p => p.author.id === currentUser()?.id);
  $('#character-write').textContent = mine ? '修改我的档案' : '写作这个角色';
  $('#character-delete').hidden = !(selected.custom && selected.createdByMe);
  $('#character-profile-count').textContent = `${selected.profiles.length}份档案`;
  renderLinkedPlaces();
  const profiles = $('#character-profiles');
  profiles.replaceChildren();
  if (!selected.profiles.length) profiles.append(element('p', 'character-message', '尚无角色档案'));
  for (const profile of selected.profiles) {
    const article = element('article', 'character-profile');
    const titles = element('div', 'character-titles character-archive-titles');
    titles.append(element('h3', '', selected.name));
    if (profile.title && profile.title !== selected.name) titles.append(element('h3', 'character-profile-title', profile.title));
    article.append(titles);
    const header = element('header');
    header.append(element('strong', '', profile.author.username));
    const time = element('time', '', new Date(profile.updatedAt).toLocaleString('zh-CN', {year:'numeric', month:'numeric', day:'numeric', hour:'2-digit', minute:'2-digit'}));
    time.dateTime = new Date(profile.updatedAt).toISOString();
    header.append(time);
    if (profile.review) header.append(element('span', 'character-review-state', profile.review.effective ? '已定档' : ({approved:'已审核',rejected:'已退回',pending:'待审核'}[profile.review.status] || '待审核')));
    article.append(header);
    if (profile.photoUrl) {
      const image = element('img');
      image.src = profile.photoUrl;
      image.alt = `${selected.name} · ${profile.author.username}`;
      image.loading = 'lazy';
      article.append(image);
    }
    article.append(element('p', 'character-profile-text', profile.text));
    if (profile.author.id === currentUser()?.id) {
      const actions = element('div', 'character-profile-actions');
      const remove = element('button', 'character-delete-button', '删除我的档案');
      remove.type = 'button';
      remove.addEventListener('click', () => confirmDeletion(profile));
      actions.append(remove);
      article.append(actions);
    }
    profiles.append(article);
  }
}

async function openCharacter(identity) {
  if (busy) return;
  const turn = ++generation;
  photoGeneration++;
  selected = null;
  $('#character-title').textContent = characters.find(c => c.id === identity)?.name || '角色档案';
  $('#character-hint').hidden = true;
  $('#character-read').hidden = true;
  editor.hidden = true;
  $('#character-delete-confirm').hidden = true;
  history.replaceState(null, '', location.pathname + location.search + '#' + identity);
  message('#character-detail-error');
  if (!dialog.open) dialog.showModal();
  try {
    const result = await request('/' + identity);
    if (turn !== generation || !dialog.open) return;
    selected = result.character;
    showCharacter();
  } catch (error) {
    if (turn === generation) message('#character-detail-error', error.message || '加载失败，请重新打开。');
  }
}

function showCharacter() {
  if (!selected.profiles.length) openEditor();
  else {
    renderDetail();
    $('#character-write').focus({preventScroll:true});
  }
}

function setBusy(value) {
  busy = value;
  editor.setAttribute('aria-busy', String(busy || imageBusy));
  for (const node of editor.querySelectorAll('button,input,textarea')) node.disabled = busy || imageBusy;
  for (const node of $('#character-place-options').querySelectorAll('input')) node.disabled = busy || imageBusy || node.dataset.fixed === 'true';
  $('#character-place-search').disabled = busy || imageBusy || !placesLoaded;
  for (const node of dialog.querySelectorAll('#character-read button, #character-delete-confirm button')) node.disabled = busy;
  $('#character-close').disabled = busy;
  $('#character-save').textContent = busy ? '正在保存…' : imageBusy ? '正在读取照片…' : '保存档案';
  $('#character-delete-submit').textContent = busy && deletion ? '正在删除…' : '确认删除';
}

function renderPhoto(url) {
  const preview = $('#character-photo-preview');
  preview.hidden = !url;
  if (url) preview.src = url;
  else preview.removeAttribute('src');
  $('#character-photo-remove').hidden = !url;
}

function openEditor() {
  const mine = selected?.profiles?.find(p => p.author.id === currentUser()?.id);
  deletion = null;
  photoGeneration++;
  imageBusy = false;
  photo = undefined;
  requestId = null;
  failedPayload = null;
  selectedPlaces = new Set((mine?.placeIds || []).filter(id => !defaultPlaces().includes(id)));
  $('#character-place-search').value = '';
  $('#character-place-picker').open = false;
  renderPlacePicker();
  if (!placesLoaded) void loadPlaces();
  $('#character-title').textContent = selected?.name || '自行创建角色';
  $('#character-hint').textContent = selected?.hint || '';
  $('#character-hint').hidden = !selected?.hint;
  const editableName = !selected || selected.custom && selected.createdByMe;
  $('#character-name-field').hidden = !editableName;
  $('#character-name').required = editableName;
  $('#character-name').value = editableName ? selected?.name || '' : '';
  $('#character-name').setCustomValidity('');
  $('#character-profile-title-field').hidden = !selected || selected.custom;
  $('#character-profile-title').value = mine?.title || '';
  $('#character-profile-title').setCustomValidity('');
  $('#character-text').value = mine?.text || '';
  $('#character-text').setCustomValidity('');
  renderPhoto(mine?.photoUrl || null);
  $('#character-read').hidden = true;
  $('#character-editor-delete').hidden = !(selected?.custom && selected.createdByMe);
  editor.hidden = false;
  $('#character-delete-confirm').hidden = true;
  message('#character-editor-error');
  message('#character-detail-error');
  setBusy(false);
  if (!dialog.open) dialog.showModal();
  $(editableName ? '#character-name' : '#character-text').focus({preventScroll:true});
}

function closeDialog() {
  if (busy) return;
  generation++;
  photoGeneration++;
  dialog.close();
  selected = null;
  deletion = null;
  photo = undefined;
  failedPayload = null;
  history.replaceState(null, '', location.pathname + location.search);
  $('#character-photo').value = '';
  renderPhoto(null);
}

function confirmDeletion(profile = null) {
  if (busy || !selected) return;
  photoGeneration++;
  deletion = {profile, characterId: selected.id, requestId: newRequestId(), fromEditor: !editor.hidden};
  $('#character-read').hidden = true;
  editor.hidden = true;
  $('#character-delete-prompt').textContent = profile ? '删除这份档案及其照片？' : `删除角色「${selected.name}」及你写的档案和照片？`;
  message('#character-delete-error');
  message('#character-detail-error');
  $('#character-delete-confirm').hidden = false;
  $('#character-delete-cancel').focus({preventScroll:true});
}

function newRequestId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, x => x.toString(16).padStart(2,'0')).join('');
}

async function preparePhoto(file) {
  if (!['image/png','image/jpeg','image/webp'].includes(file.type)) throw new Error('请选择PNG、JPG或WebP图片。');
  if (file.size > 12 * 1024 * 1024) throw new Error('请选择不超过12 MB的照片。');
  const url = URL.createObjectURL(file);
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    if (!image.naturalWidth || !image.naturalHeight || image.naturalWidth * image.naturalHeight > 40_000_000) throw new Error('图片尺寸过大，请换一张照片。');
    const scale = Math.min(1, 1024 / Math.max(image.naturalWidth,image.naturalHeight));
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
    canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
    canvas.getContext('2d').drawImage(image,0,0,canvas.width,canvas.height);
    let value = canvas.toDataURL('image/png');
    if (value.length > 2_800_000) {
      const smaller = document.createElement('canvas');
      smaller.width = Math.max(1, Math.round(canvas.width * .7));
      smaller.height = Math.max(1, Math.round(canvas.height * .7));
      smaller.getContext('2d').drawImage(canvas,0,0,smaller.width,smaller.height);
      value = smaller.toDataURL('image/png');
    }
    if (value.length > 2_800_000) throw new Error('照片过大，请换一张较小的照片。');
    return value;
  } finally { URL.revokeObjectURL(url); }
}

$('#character-photo').addEventListener('change', async event => {
  const file = event.target.files[0];
  event.target.value = '';
  if (!file) return;
  const turn = ++photoGeneration;
  imageBusy = true;
  setBusy(false);
  message('#character-editor-error');
  try {
    const value = await preparePhoto(file);
    if (turn !== photoGeneration) return;
    photo = value;
    failedPayload = null;
    requestId = null;
    renderPhoto(value);
  } catch (error) {
    if (turn === photoGeneration) message('#character-editor-error', error.message || '照片读取失败，请重新选择。');
  } finally {
    if (turn === photoGeneration) { imageBusy = false; setBusy(false); }
  }
});

$('#character-photo-remove').addEventListener('click', () => { photo = null; failedPayload = null; requestId = null; renderPhoto(null); });
$('#character-text').addEventListener('input', () => { $('#character-text').setCustomValidity(''); failedPayload = null; requestId = null; });
$('#character-name').addEventListener('input', () => { $('#character-name').setCustomValidity(''); failedPayload = null; requestId = null; });
$('#character-profile-title').addEventListener('input', () => { $('#character-profile-title').setCustomValidity(''); changedContent(); });
$('#character-place-search').addEventListener('input', renderPlacePicker);
$('#character-place-retry').addEventListener('click', () => { if (!busy) void loadPlaces(); });
$('#character-close').addEventListener('click', closeDialog);
dialog.addEventListener('cancel', event => { event.preventDefault(); closeDialog(); });
$('#character-create').addEventListener('click', () => { generation++; selected = null; $('#character-hint').hidden = true; openEditor(); });
$('#character-write').addEventListener('click', openEditor);
$('#character-delete').addEventListener('click', () => confirmDeletion());
$('#character-editor-delete').addEventListener('click', () => confirmDeletion());
$('#character-delete-cancel').addEventListener('click', () => {
  if (busy) return;
  if (deletion?.fromEditor) {
    deletion = null;
    $('#character-delete-confirm').hidden = true;
    editor.hidden = false;
    $('#character-editor-delete').focus({preventScroll:true});
  } else showCharacter();
});
$('#character-delete-submit').addEventListener('click', async () => {
  if (busy || !deletion) return;
  const action = deletion;
  const profile = action.profile;
  let deleted = false;
  setBusy(true);
  message('#character-delete-error');
  try {
    await request(profile ? `/profiles/${profile.id}/delete` : `/${action.characterId}/delete`,
      profile ? {revision: profile.revision, requestId: action.requestId} : {requestId: action.requestId});
    publishCharacterChange();
    if (profile) {
      selected = (await request('/' + action.characterId)).character;
    } else {
      setBusy(false);
      closeDialog();
    }
    await loadList();
    deleted = true;
  } catch (error) { message('#character-delete-error', error.message || '删除失败，请重试。'); }
  finally {
    setBusy(false);
    if (deleted && profile) showCharacter();
  }
});
$('#character-editor-cancel').addEventListener('click', () => {
  if (busy) return;
  photoGeneration++;
  if (selected?.profiles.length) showCharacter(); else closeDialog();
});
$('#character-search').addEventListener('input', renderList);
$('#character-retry').addEventListener('click', loadList);
for (const button of document.querySelectorAll('[data-filter]')) button.addEventListener('click', () => {
  filter = button.dataset.filter;
  for (const peer of document.querySelectorAll('[data-filter]')) peer.setAttribute('aria-pressed', String(peer === button));
  renderList();
});

editor.addEventListener('submit', async event => {
  event.preventDefault();
  if (busy || imageBusy) return;
  const text = $('#character-text').value.trim();
  const name = $('#character-name').value.trim();
  const title = $('#character-profile-title').value.trim();
  if (/[\u0000-\u001f\u007f]/.test(title)) { $('#character-profile-title').setCustomValidity('请填写不超过64字的档案标题。'); $('#character-profile-title').reportValidity(); return; }
  if (!$('#character-name-field').hidden && (!name || /[\u0000-\u001f\u007f]/.test(name))) {
    $('#character-name').setCustomValidity('请填写1–64字的角色标题。'); $('#character-name').reportValidity(); return;
  }
  if (!text) { $('#character-text').setCustomValidity('请填写角色描述。'); $('#character-text').reportValidity(); return; }
  const mine = selected?.profiles?.find(p => p.author.id === currentUser()?.id);
  if (!requestId) {
    requestId = newRequestId();
  }
  const payload = failedPayload || {characterId: selected?.id || null, title, text, revision: mine?.revision || 0, requestId};
  if (!failedPayload && !$('#character-name-field').hidden) payload.name = name;
  if (!failedPayload && photo !== undefined) payload.photo = photo;
  if (!failedPayload && placesLoaded) payload.placeIds = [...selectedPlaces];
  failedPayload = payload;
  setBusy(true);
  message('#character-editor-error');
  let saved = false;
  try {
    const {profile} = await request('/profiles', payload);
    publishCharacterChange();
    if (!selected) selected = {id:profile.characterId, name:'自行创建角色', hint:'', profiles:[]};
    selected.profiles = selected.profiles.filter(p => p.author.id !== profile.author.id).concat(profile);
    const {character} = await request('/' + profile.characterId);
    failedPayload = null;
    requestId = null;
    selected = character;
    history.replaceState(null, '', location.pathname + location.search + '#' + selected.id);
    renderDetail();
    await loadList();
    saved = true;
  } catch (error) { message('#character-editor-error', error.message || '保存失败，请重试。'); }
  finally { setBusy(false); if (saved) $('#character-write').focus({preventScroll:true}); }
});

window.addEventListener('accountchange', event => {
  if (!event.detail.user) location.assign('/login.html?next=' + encodeURIComponent(location.pathname));
});
await accountReady;
async function openFromLocation() {
  if (!currentUser() || busy) return;
  const identity = location.hash.slice(1);
  if (/^(?:tkc-[a-z0-9-]{1,64}|custom-[a-f0-9]{32})$/.test(identity)) {
    if (selected?.id !== identity || !dialog.open) await openCharacter(identity);
  } else if (!identity && dialog.open) closeDialog();
}
window.addEventListener('hashchange', openFromLocation);
if (currentUser()) { await Promise.all([loadList(), loadPlaces()]); await openFromLocation(); }
