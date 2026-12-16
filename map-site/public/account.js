const $ = (selector) => document.querySelector(selector);
const dialog = $('#account-dialog');
const form = $('#account-form');
const prefix = '/api/account/';
const loginPage = document.body.dataset.accountPage === 'login';
let user = null, mode = 'register', busy = false, imageBusy = false;
let registrationAvatar = null, profileAvatar = null, photoGeneration = 0;
export function currentUser() { return user ? {...user} : null; }
export function openAccount() { open('profile'); }

function nextPage() {
  const next = new URLSearchParams(location.search).get('next') || '/';
  try {
    const parsed = new URL(next, location.origin);
    if (next.startsWith('/') && !next.startsWith('//') && !next.includes('\\') && parsed.origin === location.origin && parsed.pathname !== '/login.html') return parsed.pathname + parsed.search + (parsed.hash || location.hash);
  } catch { /* Use the site home for an invalid return path. */ }
  return '/';
}
const silhouette = '<svg viewBox="0 0 40 40" fill="none" aria-hidden="true"><circle cx="20" cy="14" r="7" fill="currentColor"/><path d="M7 35c0-8 5-12 13-12s13 4 13 12" fill="currentColor"/></svg>';

function showMessage(id, message = '') {
  const target = $(id);
  if (!target) return;
  target.textContent = message;
  target.hidden = !message;
}

function renderAvatar(target, src, name = '') {
  if (!target) return;
  target.replaceChildren();
  if (src) {
    const image = document.createElement('img');
    image.src = src;
    image.alt = '';
    target.append(image);
  } else if (name) {
    target.textContent = [...name][0];
  } else {
    target.innerHTML = silhouette;
  }
}

function setUser(next) {
  user = next;
  if ($('#account-guest')) $('#account-guest').hidden = !!user;
  if ($('#account-user')) $('#account-user').hidden = !user;
  if (user && $('#account-user')) {
    $('#account-name').textContent = user.username;
    $('#account-user').setAttribute('aria-label', `管理账号：${user.username}`);
    renderAvatar($('#account-avatar'), user.avatarUrl, user.username);
  }
  window.dispatchEvent(new CustomEvent('accountchange', {detail: {user: currentUser()}}));
  if (loginPage && user) location.replace(nextPage());
  else if (!loginPage && !user) location.replace('/login.html?next=' + encodeURIComponent(location.pathname + location.search + location.hash));
}

async function request(action, payload) {
  const response = await fetch(prefix + action, {
    method: payload === undefined ? 'GET' : 'POST',
    credentials: 'same-origin', cache: 'no-store',
    headers: payload === undefined ? {} : {'Content-Type': 'application/json', 'X-Tiankang-Request': '1'},
    body: payload === undefined ? undefined : JSON.stringify(payload),
  });
  let result;
  try { result = await response.json(); } catch { throw new Error('账号服务暂时不可用，请稍后重试。'); }
  if (!response.ok) {
    if (response.status === 401 && action !== 'login') setUser(null);
    throw new Error(result.error || '操作失败，请稍后重试。');
  }
  return result;
}

function setBusy(value) {
  busy = value;
  dialog.setAttribute('aria-busy', String(value));
  for (const control of dialog.querySelectorAll('input, button')) {
    if (!['account-close', 'account-browse'].includes(control.id)) control.disabled = value || imageBusy;
  }
  $('#account-submit').textContent = value ? (mode === 'register' ? '正在注册…' : '正在登录…') : (mode === 'register' ? '注册并登录' : '登录');
}

function changeMode(next) {
  photoGeneration++;
  imageBusy = false;
  mode = next;
  const register = mode === 'register', profile = mode === 'profile';
  $('#account-title').textContent = profile ? '我的账号' : register ? '注册账号' : '登录';
  form.hidden = profile;
  if ($('#account-profile')) $('#account-profile').hidden = !profile;
  $('#account-registration').hidden = !register;
  $('#account-confirm').required = register;
  $('#account-password').autocomplete = register ? 'new-password' : 'current-password';
  $('#username-hint').hidden = !register;
  $('#password-hint').hidden = !register;
  if ($('#account-switch-label')) $('#account-switch-label').textContent = register ? '已有账号？' : '还没有账号？';
  if ($('#account-switch')) $('#account-switch').textContent = register ? '登录' : '注册';
  if (loginPage) {
    document.title = `${register ? '注册' : '登录'} · 徵羽经辞录·天康`;
    $('#account-tab-register')?.setAttribute('aria-pressed', String(register));
    $('#account-tab-login')?.setAttribute('aria-pressed', String(!register));
    resetPasswordVisibility();
  }
  $('#account-password').value = '';
  $('#account-confirm').value = '';
  $('#account-confirm').setCustomValidity('');
  showMessage('#account-error');
  showMessage('#profile-error');
  if (profile && user) {
    profileAvatar = user.avatarUrl;
    $('#profile-name').textContent = user.username;
    renderAvatar($('#profile-avatar'), profileAvatar, user.username);
    $('#profile-photo-remove').hidden = !profileAvatar;
    $('#profile-save').hidden = true;
  }
  setBusy(false);
}

function open(next) {
  if (loginPage) {
    if (!busy && mode !== next) changeMode(next);
    $('#account-username').focus({preventScroll: true});
    return;
  }
  if (busy) { if (!dialog.open) dialog.showModal(); return; }
  changeMode(next);
  if (!dialog.open) dialog.showModal();
  (next === 'profile' ? $('#account-close') : $('#account-username')).focus({preventScroll: true});
}

function close() {
  if (loginPage) return;
  photoGeneration++;
  dialog.close();
  $('#account-password').value = '';
  $('#account-confirm').value = '';
}

// Decode before upload and crop centrally to a small PNG; no original is sent.
async function prepareAvatar(file) {
  if (!['image/png', 'image/jpeg', 'image/webp'].includes(file.type)) throw new Error('请选择 PNG、JPG 或 WebP 图片。');
  if (file.size > 5 * 1024 * 1024) throw new Error('请选择不超过 5 MB 的图片。');
  const url = URL.createObjectURL(file);
  try {
    const image = new Image();
    image.src = url;
    try { await image.decode(); } catch { throw new Error('头像读取失败，请重新选择图片。'); }
    if (!image.naturalWidth || !image.naturalHeight || image.naturalWidth * image.naturalHeight > 40_000_000) throw new Error('图片尺寸过大，请换一张图片。');
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 128;
    const side = Math.min(image.naturalWidth, image.naturalHeight);
    canvas.getContext('2d').drawImage(image, (image.naturalWidth - side) / 2, (image.naturalHeight - side) / 2, side, side, 0, 0, 128, 128);
    return canvas.toDataURL('image/png');
  } finally { URL.revokeObjectURL(url); }
}

async function choosePhoto(event, profile) {
  const file = event.target.files[0];
  event.target.value = '';
  if (!file) return;
  const generation = ++photoGeneration;
  const errorId = profile ? '#profile-error' : '#account-error';
  showMessage(errorId);
  imageBusy = true;
  setBusy(false);
  try {
    const avatar = await prepareAvatar(file);
    if (generation !== photoGeneration) return;
    if (profile) {
      profileAvatar = avatar;
      renderAvatar($('#profile-avatar'), avatar, user?.username);
      $('#profile-photo-remove').hidden = false;
      $('#profile-save').hidden = false;
    } else {
      registrationAvatar = avatar;
      renderAvatar($('#register-avatar'), avatar);
      $('#register-photo-remove').hidden = false;
    }
  } catch (error) {
    if (generation === photoGeneration) showMessage(errorId, error.message || '头像读取失败，请重新选择图片。');
  } finally {
    if (generation === photoGeneration) { imageBusy = false; setBusy(false); }
  }
}

function resetPasswordVisibility() {
  if (!$('#account-password-toggle')) return;
  $('#account-password').type = $('#account-confirm').type = 'password';
  $('#account-password-toggle').textContent = '显示';
  $('#account-password-toggle').setAttribute('aria-label', '显示密码');
  $('#account-password-toggle').setAttribute('aria-pressed', 'false');
}

$('#account-register')?.addEventListener('click', () => open('register'));
$('#account-login')?.addEventListener('click', () => open('login'));
$('#account-user')?.addEventListener('click', () => open('profile'));
$('#account-close')?.addEventListener('click', close);
$('#account-browse')?.addEventListener('click', close);
$('#account-switch')?.addEventListener('click', () => { changeMode(mode === 'register' ? 'login' : 'register'); $('#account-username').focus(); });
$('#account-tab-register')?.addEventListener('click', () => open('register'));
$('#account-tab-login')?.addEventListener('click', () => open('login'));
$('#account-password-toggle')?.addEventListener('click', () => {
  const reveal = $('#account-password').type === 'password';
  $('#account-password').type = $('#account-confirm').type = reveal ? 'text' : 'password';
  $('#account-password-toggle').textContent = reveal ? '隐藏' : '显示';
  $('#account-password-toggle').setAttribute('aria-label', reveal ? '隐藏密码' : '显示密码');
  $('#account-password-toggle').setAttribute('aria-pressed', String(reveal));
});
dialog.addEventListener('cancel', () => { $('#account-password').value = ''; $('#account-confirm').value = ''; });
dialog.addEventListener('keydown', event => event.stopPropagation());
$('#account-confirm').addEventListener('input', () => $('#account-confirm').setCustomValidity(''));
$('#account-password').addEventListener('input', () => $('#account-confirm').setCustomValidity(''));
$('#register-photo').addEventListener('change', event => choosePhoto(event, false));
$('#profile-photo')?.addEventListener('change', event => choosePhoto(event, true));
$('#register-photo-remove').addEventListener('click', () => {
  registrationAvatar = null;
  renderAvatar($('#register-avatar'), null);
  $('#register-photo-remove').hidden = true;
});
$('#profile-photo-remove')?.addEventListener('click', () => {
  profileAvatar = null;
  renderAvatar($('#profile-avatar'), null, user?.username);
  $('#profile-photo-remove').hidden = true;
  $('#profile-save').hidden = false;
});

form.addEventListener('submit', async event => {
  event.preventDefault();
  if (busy || imageBusy) return;
  const register = mode === 'register';
  if (register && $('#account-password').value !== $('#account-confirm').value) {
    $('#account-confirm').setCustomValidity('两次输入的密码不一致。');
    $('#account-confirm').reportValidity();
    return;
  }
  showMessage('#account-error');
  setBusy(true);
  try {
    const payload = {username: $('#account-username').value, password: $('#account-password').value};
    if (register) payload.avatar = registrationAvatar;
    const result = await request(register ? 'register' : 'login', payload);
    setUser(result.user);
    registrationAvatar = null;
    renderAvatar($('#register-avatar'), null);
    $('#register-photo-remove').hidden = true;
    form.reset();
    close();
  } catch (error) { showMessage('#account-error', error.message || '连接失败，请检查网络后重试。'); }
  finally { setBusy(false); }
});

$('#profile-save')?.addEventListener('click', async () => {
  if (busy || imageBusy) return;
  setBusy(true);
  showMessage('#profile-error');
  try {
    setUser((await request('avatar', {avatar: profileAvatar})).user);
    changeMode('profile');
  } catch (error) { showMessage('#profile-error', error.message || '连接失败，请重试。'); }
  finally { setBusy(false); }
});

$('#account-logout')?.addEventListener('click', async () => {
  if (busy) return;
  setBusy(true);
  showMessage('#profile-error');
  try { await request('logout', {}); setUser(null); close(); }
  catch (error) { showMessage('#profile-error', error.message || '连接失败，请重试。'); }
  finally { setBusy(false); }
});

renderAvatar($('#register-avatar'), null);
let sessionRequest;
async function refreshSession(initial = false) {
  if (sessionRequest) return sessionRequest;
  sessionRequest = (async () => {
    try {
      setUser((await request('session')).user);
      if (dialog.open && mode === 'profile') {
        if (!user) changeMode('login');
        else if ($('#profile-save').hidden) changeMode('profile');
      }
    } catch {
      if (loginPage) showMessage('#account-error', '账号服务暂时不可用，请稍后重试。');
    } finally { sessionRequest = null; }
  })();
  return sessionRequest;
}
document.addEventListener('visibilitychange', () => { if (!document.hidden && !busy) refreshSession(); });
window.addEventListener('pageshow', event => { if (event.persisted) refreshSession(); });
export const accountReady = refreshSession(true);
