export const DEFAULT_PERSONA = '回答自然、简短清楚，主动汇报进展与结果。按我的原话办事，不自行追加要求。';

export function secretaryNeedsSetup(data) {
  return data?.game?.started === true && Boolean(data.player) &&
    (!data.secretary?.configured || data.secretary.confirmedSessionId !== data.game.sessionId);
}

export async function secretaryPhoto(file) {
  if (!file || !['image/png','image/jpeg','image/webp'].includes(file.type) || file.size > 12000000) throw new Error('请选择不超过 12 MB 的照片。');
  const url = URL.createObjectURL(file), img = new Image();
  try {
    await new Promise((resolve,reject) => { img.onload = resolve; img.onerror = () => reject(new Error('照片读取失败，请重新选择。')); img.src = url; });
    const scale = Math.min(1,768 / img.naturalWidth,960 / img.naturalHeight);
    const canvas = document.createElement('canvas'); canvas.width = Math.max(1,Math.round(img.naturalWidth * scale)); canvas.height = Math.max(1,Math.round(img.naturalHeight * scale));
    canvas.getContext('2d').drawImage(img,0,0,canvas.width,canvas.height);
    const result = canvas.toDataURL('image/png');
    if (result.length > 2800000) throw new Error('照片过大，请选择较小的图片。');
    return result;
  } finally { URL.revokeObjectURL(url); }
}

export function createSecretaryEditor({getState,getUser,mutate,onSaved}) {
  const $ = id => document.getElementById(id), dialog = $('secretary-dialog'), form = $('secretary-form');
  let epoch = 0, photoEpoch = 0, ownerId = null, revision = 0, photo = null, photoUrl = null, joining = null, mandatory = false, busy = false;
  function picture(node,src) {
    const image = document.createElement('img'); image.alt = ''; image.src = src;
    node.replaceChildren(image);
  }
  function preview() {
    const node = $('secretary-photo-preview');
    const src = typeof photo === 'string' && photo.startsWith('data:') ? photo : photo === 'keep' ? photoUrl : null;
    if (src) picture(node,src); else node.textContent = '秘';
    $('secretary-photo-remove').hidden = !src;
  }
  function error(message = '') { $('secretary-error').textContent = message; $('secretary-error').hidden = !message; }
  function setBusy(value) { busy = value; form.setAttribute('aria-busy',String(value)); for (const control of form.querySelectorAll('button,input,textarea')) control.disabled = value; $('secretary-close').disabled = value; $('secretary-photo-select').setAttribute('aria-disabled',String(value)); }
  function close() {
    if (busy || mandatory) return;
    epoch++; photoEpoch++; joining = null; dialog.close();
  }
  function open({characterId = null,required = false} = {}) {
    if (dialog.open) return;
    const data = getState(); epoch++; photoEpoch++; ownerId = getUser()?.id; revision = data?.secretary?.revision || 0;
    joining = characterId; mandatory = required; photoUrl = data?.secretary?.portraitUrl || null; photo = photoUrl ? 'keep' : null;
    $('secretary-persona').value = data?.secretary?.configured ? data.secretary.prompt : '';
    $('secretary-save').textContent = joining || mandatory ? '保存并进入' : '保存';
    $('secretary-close').hidden = mandatory;
    error(); preview(); dialog.showModal(); $('secretary-persona').focus();
  }
  dialog.addEventListener('cancel',event => { if (busy || mandatory) event.preventDefault(); else { epoch++; photoEpoch++; joining = null; } });
  $('secretary-close').addEventListener('click',close);
  $('secretary-settings').addEventListener('click',() => open());
  $('secretary-default').addEventListener('click',() => { $('secretary-persona').value = DEFAULT_PERSONA; form.requestSubmit(); });
  $('secretary-photo').addEventListener('change',async event => {
    const generation = ++photoEpoch, session = epoch, file = event.target.files?.[0];
    if (!file || busy) return;
    error(); setBusy(true);
    try { const normalized = await secretaryPhoto(file); if (session === epoch && generation === photoEpoch && ownerId === getUser()?.id) { photo = normalized; preview(); } }
    catch (cause) { if (session === epoch) error(cause.message); }
    finally { if (session === epoch) setBusy(false); event.target.value = ''; }
  });
  $('secretary-photo-remove').addEventListener('click',() => { photoEpoch++; photo = null; preview(); });
  const select = $('secretary-photo-select');
  select.setAttribute('tabindex','0'); select.setAttribute('role','button');
  select.addEventListener('keydown',event => { if ((event.key === 'Enter' || event.key === ' ') && !busy) { event.preventDefault(); $('secretary-photo').click(); } });
  form.addEventListener('submit',async event => {
    event.preventDefault(); if (busy || ownerId !== getUser()?.id || !form.reportValidity()) return;
    const session = epoch, characterId = joining;
    setBusy(true); error();
    try {
      const data = await mutate('secretary',{prompt:$('secretary-persona').value.trim(),photo,revision});
      if (session !== epoch || ownerId !== getUser()?.id) return;
      revision = data.secretary.revision;
      await onSaved(data.secretary,characterId);
      if (session !== epoch || ownerId !== getUser()?.id) return;
      mandatory = false; joining = null; dialog.close(); epoch++; photoEpoch++;
    } catch (cause) { if (session === epoch) error(cause.message); }
    finally { setBusy(false); }
  });
  let signature = '';
  return {open,
    sync(data) {
      const next = data?.secretary?.portraitUrl || '';
      if (signature !== next) { signature = next; if (next) picture($('secretary-avatar'),next); else $('secretary-avatar').textContent = '秘'; }
      if (dialog.open && ownerId !== getUser()?.id) { epoch++; photoEpoch++; mandatory = false; busy = false; dialog.close(); joining = null; setBusy(false); }
      if (secretaryNeedsSetup(data) && !dialog.open) open({required:true});
    },
    reset() { epoch++; photoEpoch++; mandatory = false; joining = null; ownerId = null; revision = 0; photo = null; photoUrl = null; signature = ''; busy = false; setBusy(false); $('secretary-persona').value = ''; $('secretary-avatar').textContent = '秘'; preview(); if (dialog.open) dialog.close(); }
  };
}
