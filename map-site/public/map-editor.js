import { createRequestId } from './request-id.js';
import { resolveVectorObjects,exportVectorMap } from './vector-map.js';

const clone = value => JSON.parse(JSON.stringify(value));
export function objectBounds(object) {
  if (object.kind === 'stroke') { const xs = object.points.map(point => point[0]), ys = object.points.map(point => point[1]), pad = (object.lineWidth || 1) / 2; return [Math.min(...xs)-pad,Math.min(...ys)-pad,Math.max(...xs)+pad,Math.max(...ys)+pad]; }
  if (object.kind === 'text'&&!object.baseVector) { const size = object.fontSize || 30; const lines = String(object.text || '').split('\n'); return [object.x,object.y,object.x+Math.max(...lines.map(line => [...line].length)) * size,object.y+lines.length * size * 1.25]; }
  return [object.x,object.y,object.x+object.width,object.y+object.height];
}
export function translateObject(object, dx, dy) {
  const result = clone(object);
  if (result.kind === 'stroke') result.points = result.points.map(([x,y]) => [x+dx,y+dy]);
  else { result.x += dx; result.y += dy; }
  return result;
}
export function translatePlace(place, dx, dy) {
  const shift = point => point ? {x:point.x+dx,y:point.y+dy} : null;
  const bounds = rect => rect ? [rect[0]+dx,rect[1]+dy,rect[2]+dx,rect[3]+dy] : null;
  const patch = {position:shift(place.position),bounds:bounds(place.bounds)};
  if (place.anchors?.length) patch.anchors = place.anchors.map(anchor => ({key:anchor.key,name:anchor.name,position:shift(anchor.position),bounds:bounds(anchor.bounds),...(anchor.labelBounds ? {labelBounds:bounds(anchor.labelBounds)} : {})}));
  return patch;
}
export function applyDraft(base, operations) {
  const result = clone(base); result.edits ||= []; result.places ||= [];
  for (const operation of operations) {
    if (operation.type === 'map_draw') { const index = result.edits.findIndex(object => object.id === operation.object.id); if (index < 0) result.edits.push(clone(operation.object)); else result.edits[index] = clone(operation.object); }
    else if (operation.type === 'map_remove') result.edits = result.edits.filter(object => object.id !== operation.id);
    else if (operation.type === 'map_clear') result.edits = [];
    else if (operation.type === 'place_edit') { const row = result.places.find(place => place.id === operation.id); if (row) Object.assign(row,clone(operation.patch)); }
    else if (operation.type === 'place_delete') result.places = result.places.filter(place => place.id !== operation.id);
    else if(operation.type==='vector_edit') {result.vectorOverrides||={};result.vectorOverrides[operation.id]={...result.vectorOverrides[operation.id],...clone(operation.patch)};}
    else if(operation.type==='vector_restore') {result.vectorOverrides||={};delete result.vectorOverrides[operation.id];}
  }
  if(result.map)result.map.vectorOverrides=result.vectorOverrides||result.map.vectorOverrides||{};
  return result;
}
export function hitObject(objects, point, tolerance = 0) {
  return [...objects].reverse().find(object => { const [x1,y1,x2,y2] = objectBounds(object); return point.x >= x1-tolerance && point.x <= x2+tolerance && point.y >= y1-tolerance && point.y <= y2+tolerance; });
}
export function rectFromPoints(first, last) { return {x:Math.min(first.x,last.x),y:Math.min(first.y,last.y),width:Math.max(1,Math.abs(first.x-last.x)),height:Math.max(1,Math.abs(first.y-last.y))}; }

export async function initMapEditor(atlas, initialWorld) {
  if (!atlas?.map || !initialWorld) return null;
  const map = atlas.map, host = map.host, content = document.querySelector('.map-content');
  if (document.getElementById('map-editor-toolbar')) return null;
  let stylesheet = null; if (!document.querySelector('link[href="/map-editor.css"]')) { stylesheet = document.createElement('link'); stylesheet.rel = 'stylesheet'; stylesheet.href = '/map-editor.css'; document.head.append(stylesheet); }
  document.documentElement.classList.add('map-editor-active'); if (window.parent !== window) document.documentElement.classList.add('map-embedded');
  let base = clone(initialWorld), operations = [], redo = [], selectedObject = null, selectedPlace = null, tool = 'pan', gesture = null, asset = null, savedRequest = null, saving = false, disposed = false;
  const el = (tag,className,text) => { const node = document.createElement(tag); if (className) node.className = className; if (text !== undefined) node.textContent = String(text); return node; };
  const uuid = createRequestId;
  async function request(path,payload) { const response = await fetch('/api/admin/map' + path,{method:payload === undefined ? 'GET' : 'POST',credentials:'same-origin',cache:'no-store',headers:payload === undefined ? {} : {'Content-Type':'application/json','X-Tiankang-Request':'1'},body:payload === undefined ? undefined : JSON.stringify(payload)}); let result; try { result = await response.json(); } catch { throw new Error('地图保存失败，请稍后重试。'); } if (!response.ok) throw new Error(result.error || '地图操作失败。'); return result; }
  const toolbar = el('section','map-editor-toolbar'); toolbar.id = 'map-editor-toolbar'; toolbar.setAttribute('aria-label','地图编辑工具');
  const tools = el('div','map-editor-tools'), options = el('div','map-editor-options'); toolbar.append(tools,options);
  content.insertBefore(toolbar,content.querySelector('.workspace'));
  const toolButtons = new Map();
  function button(text,fn,className='') { const node = el('button',className,text); node.type = 'button'; node.addEventListener('click',fn); return node; }
  for (const [name,label] of [['pan','平移'],['select','选择对象'],['stroke','画笔'],['mask','遮盖'],['rect','矩形'],['ellipse','椭圆'],['text','文字'],['image','图片'],['place','移动地点']]) { const node = button(label,() => setTool(name)); node.dataset.mapTool = name; node.setAttribute('aria-pressed',String(name === tool)); tools.append(node); toolButtons.set(name,node); }
  tools.append(el('span','map-editor-divider'));
  const undoButton = button('撤销',() => { if (!operations.length) return; redo.push(operations.pop()); savedRequest = null; preview(); });
  const redoButton = button('重做',() => { if (!redo.length) return; operations.push(redo.pop()); savedRequest = null; preview(); });
  const saveButton = button('保存',() => void save(),'map-editor-save');
  const historyButton = button('历史版本',() => void showHistory());
  const reloadButton = button('重新读取',() => void reload());
  const clearButton = button('清空图层',async () => { if (saving) return; const confirmed = await ask({title:'清空图层',body:'删除地图上的所有编辑图层？',action:'清空图层'}); if (confirmed) { selectedObject = null; push({type:'map_clear'}); } });
  tools.append(undoButton,redoButton,clearButton,historyButton,reloadButton,saveButton);
  const exportButton=button('导出SVG',()=>{const blob=new Blob([exportVectorMap(map)],{type:'image/svg+xml;charset=utf-8'}),url=URL.createObjectURL(blob),link=document.createElement('a');link.href=url;link.download='天康城全圖.svg';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);});tools.insertBefore(exportButton,saveButton);
  function control(label,type,value) { const wrap = el('label','',label), input = el('input'); input.type = type; input.value = value; input.setAttribute('aria-label',label); wrap.append(input); options.append(wrap); return input; }
  const color = control('颜色','color','#30584d');
  const fill = control('填充','color','#dbe1cf');
  const fillEnabled = control('填色','checkbox',''); fillEnabled.checked = false;
  const lineWidth = control('线宽','number','8'); lineWidth.min = '1'; lineWidth.max = '512';
  const fontSize = control('字号','number','60'); fontSize.min = '6'; fontSize.max = '1000';
  const text = control('文字','text',''); text.maxLength = 2000;
  const upload = el('input'); upload.type = 'file'; upload.accept = 'image/png,image/jpeg,image/webp'; upload.hidden = true; upload.setAttribute('aria-label','上传地图图片');
  const uploadButton = button('上传图片',() => upload.click()); options.append(uploadButton,upload);
  const coverButton = button('替换整张底图',() => { if (!asset) { notify('请先上传图片。',true); return; } push({type:'map_draw',object:{id:uuid(),kind:'image',x:0,y:0,width:base.map.width,height:base.map.height,assetId:asset.assetId}}); }); options.append(coverButton);
  const status = el('span','map-editor-status'); status.setAttribute('role','status'); options.append(status);
  const vectorSelect=el('select','map-vector-select');vectorSelect.setAttribute('aria-label','选择矢量对象');options.insertBefore(vectorSelect,status);
  vectorSelect.addEventListener('change',()=>{selectedPlace=null;selectedObject=vectorObjects(draft()).find(o=>o.id===vectorSelect.value)||null;setTool('select');showInspector();drawSelection();});
  const overlay = el('canvas','map-editor-canvas'); overlay.setAttribute('aria-hidden','true'); host.append(overlay); const ctx = overlay.getContext('2d');
  const inspector = el('form','map-editor-inspector'); inspector.hidden = true; inspector.setAttribute('aria-label','地图对象编辑'); host.append(inspector);
  const inspectorHeading = el('h2'); inspector.append(inspectorHeading);
  const objectTextLabel = el('label','','文字'), objectText = el('textarea'); objectText.maxLength = 2000; objectTextLabel.append(objectText); inspector.append(objectTextLabel);
  const dimensions = el('div','map-editor-inspector-grid'); inspector.append(dimensions);
  const fields = {};
  for (const [key,label] of [['x','横坐标'],['y','纵坐标'],['width','宽'],['height','高'],['fontSize','字号']]) { const wrapper = el('label','',label), input = el('input'); input.type = 'number'; input.step = '0.1'; input.setAttribute('aria-label',label); wrapper.append(input); dimensions.append(wrapper); fields[key] = {wrapper,input}; }
  const restoreVector=button('恢复对象',()=>{if(selectedObject?.baseVector)push({type:'vector_restore',id:selectedObject.id});});
  const inspectorActions = el('div','map-editor-inspector-actions'), deleteButton = button('删除对象',() => void deleteSelection(),'map-editor-danger'), closeButton = button('关闭',() => { selectedObject = null; selectedPlace = null; showInspector(); drawSelection(); }), applyButton = button('应用',() => applyInspector()); inspectorActions.append(deleteButton,restoreVector,closeButton,applyButton); inspector.append(inspectorActions); inspector.addEventListener('submit',event => { event.preventDefault(); applyInspector(); });
  const dialog = el('dialog','map-editor-dialog'); const dialogTitle = el('h2'), dialogText = el('p'), historySelect = el('select'), eraseLabel = el('label'), eraseInput = el('input'); eraseInput.type = 'checkbox'; eraseLabel.append(eraseInput,el('span','','同时擦除底图图形和印字'));
  const dialogActions = el('div','map-editor-inspector-actions'), cancelButton = button('取消',() => finishDialog(null)), confirmButton = button('确认',() => finishDialog({revision:historySelect.value,eraseMap:eraseInput.checked})); dialogActions.append(cancelButton,confirmButton); dialog.append(dialogTitle,dialogText,historySelect,eraseLabel,dialogActions); document.body.append(dialog); let dialogResolve = null;
  dialog.addEventListener('cancel',event => { event.preventDefault(); finishDialog(null); });
  function finishDialog(value) { dialog.close(); const resolve = dialogResolve; dialogResolve = null; resolve?.(value); }
  async function ask({title,body='',versions,erase=false,action='确认'}) { if (dialogResolve) finishDialog(null); dialogTitle.textContent = title; dialogText.textContent = body; dialogText.hidden = !body; historySelect.hidden = !versions; historySelect.replaceChildren(...(versions || []).map(row => { const node = el('option','',`版本 ${row.revision} · ${new Date(row.createdAt).toLocaleString('zh-CN')}`); node.value = row.revision; return node; })); eraseLabel.hidden = !erase; eraseInput.checked = erase; confirmButton.textContent = action; dialog.showModal(); cancelButton.focus(); return new Promise(resolve => { dialogResolve = resolve; }); }
  function notify(message='',error=false) { status.textContent = message; status.classList.toggle('is-error',error); }
  function draft() { return applyDraft(base,operations); }
  function vectorObjects(state){return map.vectorDocument?resolveVectorObjects(map.vectorDocument,state.vectorOverrides||state.map?.vectorOverrides):[];}
  function objectOperation(object){if(!object.baseVector)return {type:'map_draw',object};const patch={};for(const key of ['x','y','width','height','color','fill','lineWidth','text','fontSize','opacity','vertical'])if(object[key]!==undefined)patch[key]=object[key];return {type:'vector_edit',id:object.id,patch};}
  function setTool(name) { if (saving) return; gesture = null; tool = name; host.dataset.editTool = tool; for (const [key,node] of toolButtons) node.setAttribute('aria-pressed',String(key === tool)); if (tool === 'image' && !asset) { notify('请上传图片后在地图上拖动放置。'); upload.click(); } else notify(); drawSelection(); }
  function preview(temporary) {
    const state = temporary || draft(); map.edits = clone(state.edits);map.vectorObjects=vectorObjects(state);
    if (!temporary) { if (typeof map.applyWorld === 'function') map.applyWorld(state); else { map.entries = state.places; map.sites = state.places.flatMap(place => place.anchors?.length ? place.anchors.map(anchor => ({...place,position:anchor.position,bounds:anchor.bounds,anchorKey:anchor.key,anchorName:anchor.name})) : place.position ? [place] : []); map.buildHotspots(); } }
    else if (gesture?.place) { const moved = state.places.find(place => place.id === gesture.place.id); for (const marker of map.markers || []) if (marker.b.id === moved.id) { const anchor = moved.anchors?.find(anchor => anchor.key === marker.b.anchorKey); marker.b = {...marker.b,position:anchor?.position || moved.position,bounds:anchor?.bounds || moved.bounds}; } }
    map.schedule(); undoButton.disabled = !operations.length || saving; redoButton.disabled = !redo.length || saving; saveButton.disabled = !operations.length || saving;
    selectedObject = selectedObject && [...map.vectorObjects,...state.edits].find(object => object.id === selectedObject.id); selectedPlace = selectedPlace && state.places.find(place => place.id === selectedPlace.id);
    const signature=map.vectorObjects.map(o=>o.id+o.hidden+(o.text||o.name)).join('|');
    if(vectorSelect.dataset.signature!==signature){const placeholder=el('option','','选择矢量对象');placeholder.value='';vectorSelect.replaceChildren(placeholder,...map.vectorObjects.map(o=>{const option=el('option','',(o.text||o.name).replace(/\s+/g,' ')+(o.hidden?'（已隐藏）':''));option.value=o.id;return option;}));vectorSelect.dataset.signature=signature;}
    vectorSelect.value=selectedObject?.baseVector?selectedObject.id:'';
    if (!gesture) showInspector(); notify(operations.length ? `${operations.length}项未保存` : '已保存'); drawSelection();
  }
  function push(operation) { const next = clone(operation); if (next.type === 'map_draw') { delete next.object.placeId; delete next.object.purpose; } operations.push(next); redo = []; savedRequest = null; preview(); }
  function showInspector() {
    const selection = selectedObject || selectedPlace; inspector.hidden = !selection; if (!selection) return;
    inspectorHeading.textContent = selectedPlace ? selectedPlace.name : ({stroke:'画笔',rect:'矩形',ellipse:'椭圆',text:'文字',image:'图片'}[selectedObject.kind] || '对象');
    deleteButton.textContent = selectedPlace ? '删除地点' : '删除对象';
    restoreVector.hidden=!selectedObject?.baseVector;
    objectTextLabel.hidden = !selectedObject || selectedObject.kind !== 'text'; objectText.value = selectedObject?.text || '';
    if (selectedObject) { if (/^#[a-fA-F0-9]{6}$/.test(selectedObject.color || '')) color.value = selectedObject.color; fillEnabled.checked = Boolean(selectedObject.fill && !['none','transparent'].includes(selectedObject.fill)); if (/^#[a-fA-F0-9]{6}$/.test(selectedObject.fill || '')) fill.value = selectedObject.fill; if (Number.isFinite(selectedObject.lineWidth)) lineWidth.value = selectedObject.lineWidth; if (Number.isFinite(selectedObject.fontSize)) fontSize.value = selectedObject.fontSize; }
    for (const [key,{wrapper,input}] of Object.entries(fields)) { let value = selection[key]; if (selectedPlace && ['x','y'].includes(key)) value = selectedPlace.position?.[key]; const visible = Number.isFinite(value) && (selectedObject?.kind !== 'stroke') && (!selectedPlace || ['x','y'].includes(key)); wrapper.hidden = !visible; input.value = visible ? String(Math.round(value * 10) / 10) : ''; }
  }
  function applyInspector() {
    if (saving) return;
    if (selectedPlace) { const x = Number(fields.x.input.value), y = Number(fields.y.input.value); if (!Number.isFinite(x) || !Number.isFinite(y)) return; push({type:'place_edit',id:selectedPlace.id,patch:translatePlace(selectedPlace,x-selectedPlace.position.x,y-selectedPlace.position.y)}); }
    else if (selectedObject) { const object = clone(selectedObject); delete object.placeId; delete object.purpose; for (const [key,{wrapper,input}] of Object.entries(fields)) if (!wrapper.hidden) { const value = Number(input.value); if (!Number.isFinite(value) || (['width','height','fontSize'].includes(key) && value <= 0)) { notify('请填写有效尺寸。',true); return; } object[key] = value; } if (object.kind === 'text') { object.text = objectText.value; if (!object.text.trim()) return; } object.color = color.value; if (object.kind !== 'image') { object.lineWidth = Math.min(512,Math.max(0,Number(lineWidth.value) || 0)); if (['rect','ellipse','path'].includes(object.kind)) object.fill = fillEnabled.checked ? fill.value : 'none'; } push(objectOperation(object)); }
  }
  async function deleteSelection() {
    if (saving) return;
    if (selectedPlace) { const place = selectedPlace; const confirmed = await ask({title:'删除地点',body:`删除「${place.name}」？`,erase:true,action:'删除地点'}); if (confirmed) { push({type:'place_delete',id:place.id,eraseMap:confirmed.eraseMap}); selectedPlace = null; showInspector(); } }
    else if (selectedObject) { const item=selectedObject; selectedObject=null; push(item.baseVector?{type:'vector_edit',id:item.id,patch:{hidden:true}}:{type:'map_remove',id:item.id}); }
  }
  async function save() {
    if (!operations.length || saving) return; saving = true; savedRequest ||= uuid(); preview(); notify('正在保存…');
    try { const state = await request('',{operations,expectedRevision:base.revision,requestId:savedRequest}); base = state.places && Array.isArray(state.edits) ? clone(state) : await request(''); operations = []; redo = []; savedRequest = null; selectedObject = null; selectedPlace = null; try { localStorage.setItem('tiankang-map-updated',Date.now()+'-'+uuid()); } catch {} notify('已保存'); }
    catch (error) { notify(error.message,true); }
    finally { saving = false; const message = status.textContent, isError = status.classList.contains('is-error'); preview(); notify(message,isError); }
  }
  async function showHistory() {
    if (saving) return;
    try { const data = await request('/history'); const versions = data.versions || []; if (!versions.length) { notify('暂无历史版本。'); return; } const chosen = await ask({title:'恢复地图版本',body:operations.length ? '恢复后将替换未保存修改。' : '',versions,action:'恢复版本'}); if (!chosen) return;
      const old = operations; operations = [{type:'restore_snapshot',revision:Number(chosen.revision)}]; savedRequest = null; await save(); const message = status.textContent, isError = status.classList.contains('is-error'); if (operations.length) { operations = old; savedRequest = null; } preview(); notify(message,isError);
    } catch (error) { notify(error.message,true); }
  }
  async function reload() {
    if (saving) return;
    if (operations.length && !await ask({title:'重新读取地图',body:'重新读取将丢弃未保存修改。',action:'重新读取'})) return;
    try { base = await request(''); operations = []; redo = []; savedRequest = null; selectedObject = null; selectedPlace = null; preview(); }
    catch (error) { notify(error.message,true); }
  }
  upload.addEventListener('change',async () => {
    const file = upload.files[0]; upload.value = ''; if (!file || saving) return; uploadButton.disabled = true; notify('正在上传图片…');
    try {
      if (!['image/png','image/jpeg','image/webp'].includes(file.type) || file.size > 32 * 1024 * 1024) throw new Error('请选择不超过32 MB的 PNG、JPG或WebP图片。');
      let dataUrl;
      if (file.type === 'image/png') dataUrl = await new Promise((resolve,reject) => { const reader = new FileReader(); reader.onload = () => resolve(reader.result); reader.onerror = () => reject(new Error('图片读取失败，请重新选择。')); reader.readAsDataURL(file); });
      else {
        const url = URL.createObjectURL(file);
        try { const image = new Image(); image.src = url; await image.decode(); if (!image.naturalWidth || image.naturalWidth * image.naturalHeight > 120000000) throw new Error('图片尺寸超过1.2亿像素。'); const canvas = document.createElement('canvas'); canvas.width = image.naturalWidth; canvas.height = image.naturalHeight; canvas.getContext('2d').drawImage(image,0,0,canvas.width,canvas.height); dataUrl = canvas.toDataURL('image/png'); }
        finally { URL.revokeObjectURL(url); }
      }
      if (typeof dataUrl !== 'string' || !dataUrl.startsWith('data:image/png;base64,') || dataUrl.length > 44739400) throw new Error('图片过大，请换一张较小的图片。');
      asset = await request('/assets',{dataUrl}); tool = 'image'; setTool('image'); notify('在地图上拖动放置图片。');
    } catch (error) { notify(error.message,true); } finally { uploadButton.disabled = false; }
  });
  function world(event) { const p = map.world(map.point(event)); return {x:Math.max(0,Math.min(base.map.width,p.x)),y:Math.max(0,Math.min(base.map.height,p.y))}; }
  function isCanvasTarget(event) { return event.target === map.canvas || Boolean(event.target.closest?.('.hotspot')); }
  function intercept(event) { event.preventDefault(); event.stopImmediatePropagation(); }
  function drawingObject(first,last,points) { const object = {id:gesture?.id || uuid(),kind:tool === 'mask' ? 'rect' : tool,color:color.value,lineWidth:Math.min(512,Math.max(1,Number(lineWidth.value) || 1))}; if (tool === 'stroke') object.points = points; else Object.assign(object,rectFromPoints(first,last)); if (tool === 'mask') { object.fill = fill.value; object.color = fill.value; object.lineWidth = 0; } else if (['rect','ellipse'].includes(tool)) object.fill = fillEnabled.checked ? fill.value : 'none'; if (tool === 'image') { object.assetId = asset.assetId; delete object.color; delete object.lineWidth; } return object; }
  function onDown(event) {
    if (tool === 'pan' || !isCanvasTarget(event)) return; intercept(event); if (saving || gesture || event.button > 0) return;
    const point = world(event); const state = draft(); map.target = {...map.v}; map.canvas.setPointerCapture(event.pointerId); selectedObject = null; selectedPlace = null;
    if (tool === 'select') { selectedObject = hitObject([...vectorObjects(state).filter(o=>!o.hidden),...state.edits],point,8 / map.v.s); if (!selectedObject) { showInspector(); drawSelection(); return; } gesture = {pointerId:event.pointerId,id:selectedObject.id,first:point,object:clone(selectedObject),last:point}; showInspector(); }
    else if (tool === 'place') { const hit = map.pick(point); selectedPlace = hit && state.places.find(place => place.id === hit.id); if (!selectedPlace?.position) { showInspector(); drawSelection(); return; } gesture = {pointerId:event.pointerId,first:point,last:point,place:clone(selectedPlace)}; showInspector(); }
    else if (tool === 'text') { if (!text.value.trim()) { notify('请填写文字。',true); text.focus(); return; } const size = Math.min(1000,Math.max(6,Number(fontSize.value) || 60)); const lines = text.value.trim().split('\n'); const object = {id:uuid(),kind:'text',x:Math.min(point.x,base.map.width-1),y:Math.min(point.y,base.map.height-1),text:text.value.trim(),fontSize:size,color:color.value}; object.width = Math.max(.01,Math.min(base.map.width-object.x,Math.max(...lines.map(line => [...line].length)) * size)); object.height = Math.max(.01,Math.min(base.map.height-object.y,lines.length*size*1.5)); push({type:'map_draw',object}); selectedObject = object; showInspector(); drawSelection(); return; }
    else { if (tool === 'image' && !asset) { notify('请先上传图片。',true); return; } gesture = {pointerId:event.pointerId,id:uuid(),first:point,last:point,points:[[point.x,point.y]]}; }
    drawSelection();
  }
  function onMove(event) {
    if (!gesture || event.pointerId !== gesture.pointerId) return; intercept(event); const point = world(event); gesture.last = point; const state = draft();
    if (gesture.object) { const next = translateObject(gesture.object,point.x-gesture.first.x,point.y-gesture.first.y); if(next.baseVector){state.vectorOverrides||={};state.vectorOverrides[next.id]={...state.vectorOverrides[next.id],x:next.x,y:next.y};}else state.edits = state.edits.map(object => object.id === next.id ? next : object); selectedObject = next; }
    else if (gesture.place) { const patch = translatePlace(gesture.place,point.x-gesture.first.x,point.y-gesture.first.y); const row = state.places.find(place => place.id === gesture.place.id); Object.assign(row,patch); selectedPlace = row; }
    else { if (tool === 'stroke') { const last = gesture.points.at(-1); if (Math.hypot(last[0]-point.x,last[1]-point.y) * map.v.s > 1) gesture.points.push([point.x,point.y]); } state.edits.push(drawingObject(gesture.first,point,gesture.points)); }
    preview(state);
  }
  function onEnd(event) {
    if (!gesture || event.pointerId !== gesture.pointerId) return; intercept(event); const current = gesture; gesture = null;
    if (event.type === 'pointercancel') { preview(); return; }
    const distance = Math.hypot(current.last.x-current.first.x,current.last.y-current.first.y) * map.v.s;
    if (current.object) { if (distance > 1) push(objectOperation(translateObject(current.object,current.last.x-current.first.x,current.last.y-current.first.y))); else preview(); }
    else if (current.place) { if (distance > 1) push({type:'place_edit',id:current.place.id,patch:translatePlace(current.place,current.last.x-current.first.x,current.last.y-current.first.y)}); else preview(); }
    else { if (tool !== 'stroke' && distance < 3) { preview(); return; } const object = drawingObject(current.first,current.last,current.points.length === 1 ? [current.points[0],[Math.max(0,current.points[0][0]-.1),Math.max(0,current.points[0][1]-.1)]] : current.points); object.id = current.id; selectedObject = object; push({type:'map_draw',object}); }
  }
  function onClick(event) { if (tool !== 'pan' && isCanvasTarget(event)) intercept(event); }
  host.addEventListener('pointerdown',onDown,true); host.addEventListener('pointermove',onMove,true); host.addEventListener('pointerup',onEnd,true); host.addEventListener('pointercancel',onEnd,true); host.addEventListener('click',onClick,true); host.addEventListener('dblclick',onClick,true);
  function onKey(event) { if (event.target.closest?.('input,textarea,select,[contenteditable="true"]')) return; if (event.key === 'Escape') { gesture = null; selectedObject = null; selectedPlace = null; setTool('pan'); preview(); } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') { event.preventDefault(); void save(); } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'z') { event.preventDefault(); (event.shiftKey ? redoButton : undoButton).click(); } else if (event.key === 'Delete' || event.key === 'Backspace') { if (selectedObject || selectedPlace) { event.preventDefault(); void deleteSelection(); } } }
  document.addEventListener('keydown',onKey,true);
  function drawSelection() {
    if (disposed) return; const dpr = Math.min(devicePixelRatio || 1,2); const w = host.clientWidth, h = host.clientHeight; if (overlay.width !== Math.round(w*dpr)) overlay.width = Math.round(w*dpr); if (overlay.height !== Math.round(h*dpr)) overlay.height = Math.round(h*dpr); overlay.style.width = w + 'px'; overlay.style.height = h + 'px'; ctx.setTransform(dpr,0,0,dpr,0,0); ctx.clearRect(0,0,w,h);
    const object = selectedObject, place = selectedPlace; let bounds = object ? objectBounds(object) : place?.bounds;
    if (!bounds && place?.position) bounds = [place.position.x-20 / map.v.s,place.position.y-20 / map.v.s,place.position.x+20 / map.v.s,place.position.y+20 / map.v.s];
    if (bounds) { ctx.strokeStyle = '#ba542b'; ctx.lineWidth = 1.5; ctx.setLineDash([5,4]); ctx.strokeRect(bounds[0]*map.v.s+map.v.x,bounds[1]*map.v.s+map.v.y,(bounds[2]-bounds[0])*map.v.s,(bounds[3]-bounds[1])*map.v.s); ctx.setLineDash([]); }
  }
  const observer = new ResizeObserver(drawSelection); observer.observe(host);
  const previousDraw = map.draw; map.draw = function(...args) { const result = previousDraw.apply(this,args); drawSelection(); return result; };
  const beforeUnload = event => { if (operations.length) { event.preventDefault(); event.returnValue = ''; } }; window.addEventListener('beforeunload',beforeUnload);
  preview(); setTool('pan');
  return {get pending(){return clone(operations);},get tool(){return tool;},save,setTool,dispose(){disposed=true;observer.disconnect();for(const[name,handler]of[['pointerdown',onDown],['pointermove',onMove],['pointerup',onEnd],['pointercancel',onEnd],['click',onClick],['dblclick',onClick]])host.removeEventListener(name,handler,true);document.removeEventListener('keydown',onKey,true);window.removeEventListener('beforeunload',beforeUnload);map.draw=previousDraw;toolbar.remove();inspector.remove();overlay.remove();dialog.remove();stylesheet?.remove();}};
}
