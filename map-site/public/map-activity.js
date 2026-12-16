export const MAP_CATEGORIES=Object.freeze({recent:'最近新闻',ongoing:'持续中新闻',major:'重大影响新闻'});
const priority={recent:1,ongoing:2,major:3};

export function personMarkerMetrics(cameraScale){
  const scale=Number.isFinite(cameraScale)?Math.min(1.25,Math.max(0,cameraScale)/.42):0;
  return {scale,clusterRadius:Math.max(28,34*scale),offsetX:14*scale,offsetY:-22*scale};
}

export function clusterMapItems(items,camera,radius=30){
  const groups=[];
  for(const item of items){const x=item.position.x*camera.s+camera.x,y=item.position.y*camera.s+camera.y;
    let group=groups.find(g=>Math.hypot(g.x-x,g.y-y)<radius);
    if(!group){group={x,y,items:[],category:item.category||'recent'};groups.push(group);}
    group.items.push(item);if((priority[item.category]||0)>(priority[group.category]||0))group.category=item.category;
  }
  return groups;
}

export function initMapActivity(atlas,{editing=false,onScene=()=>{}}={}){
  const map=atlas.map,host=map.host;
  const el=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e;};
  const layer=el('div','map-activity-layer');layer.setAttribute('aria-label','地图动态标记');host.append(layer);
  const links=document.createElementNS('http://www.w3.org/2000/svg','svg');links.classList.add('map-event-links');links.setAttribute('aria-hidden','true');host.insertBefore(links,layer);
  const legend=el('details','map-legend');legend.open=window.innerWidth>900;const summary=el('summary','','图例'),preview=el('span','map-legend-preview');preview.setAttribute('aria-hidden','true');for(const kind of ['recent','ongoing','major','person'])preview.append(el('i','map-symbol map-symbol-'+kind));summary.append(preview);legend.append(summary);
  const legendBody=el('div','map-legend-body');legend.append(legendBody);host.append(legend);
  const filters=new Map([['recent',true],['ongoing',true],['major',true],['person',true]]);
  const definitions=[['recent','最近新闻','新近发生的事件'],['ongoing','持续中新闻','同一事件的连续进展'],['major','重大影响新闻','已经产生重大影响'],['person','认识的人物','人物的可见位置'],['place','地点','点选查看地点档案']];
  for(const [kind,title,hint] of definitions){const row=el(kind==='place'?'div':'button','map-legend-row');if(kind!=='place'){row.type='button';row.setAttribute('aria-pressed','true');row.addEventListener('click',()=>{filters.set(kind,!filters.get(kind));row.setAttribute('aria-pressed',String(filters.get(kind)));draw(true);});}const icon=el('i','map-symbol map-symbol-'+kind);icon.setAttribute('aria-hidden','true');const words=el('span','');words.append(el('strong','',title),el('small','',hint));row.append(icon,words);legendBody.append(row);}
  const popup=el('section','map-activity-popup');popup.hidden=true;popup.setAttribute('aria-label','地图标记详情');host.append(popup);
  let scene=null,signature='',groupsSignature='',selected=null,requestId=0,lastApplied=0,disposed=false,initialBounds=null;
  function tellParent(kind,id){if(window.parent!==window)window.parent.postMessage({type:'tiankang-map-select',kind,id},location.origin);else location.assign('/?'+kind+'='+encodeURIComponent(id));}
  function closePopup(){popup.hidden=true;selected=null;layer.querySelectorAll('.selected').forEach(e=>e.classList.remove('selected'));}
  function prepareFocus(){if(atlas.selected)atlas.closeDetail?.();document.querySelector('#directory')?.classList.remove('open');if(window.innerWidth<=520)legend.open=false;}
  function heading(title){popup.replaceChildren();const top=el('header','map-activity-popup-top');top.append(el('h3','',title));const close=el('button','icon-button','×');close.type='button';close.setAttribute('aria-label','关闭标记详情');close.addEventListener('click',closePopup);top.append(close);popup.append(top);popup.hidden=false;}
  function showNews(items,{chain=null}={}){
    const unique=[...new Map(items.map(i=>[i.record.id,i.record])).values()].sort((a,b)=>b.id-a.id);
    if(!unique.length){closePopup();return;}
    if(chain)unique.sort((a,b)=>a.id-b.id);
    heading(chain?chain.title:unique.length>1?unique.length+'条新闻':unique[0].categoryLabel||MAP_CATEGORIES[unique[0].category]);
    for(const item of unique){const entry=el('article','map-popup-news');entry.dataset.newsId=item.id;
      const category=el('span','news-category news-category-'+item.category,item.categoryLabel||MAP_CATEGORIES[item.category]);entry.append(category);
      const button=el('button','map-popup-title',item.title||String(item.body||'').slice(0,56));button.type='button';button.addEventListener('click',()=>tellParent('news',item.id));entry.append(button);
      if(item.chain){entry.append(el('p','map-popup-chain',item.chain.title+' · '+item.chain.index+'/'+item.chain.length));const chain=el('button','text-button','查看事件链');chain.type='button';chain.addEventListener('click',()=>{selectNews(item.id,{chain:true});tellParent('news',item.id);});entry.append(chain);}
      if(item.category==='major'&&item.impact?.reason)entry.append(el('p','map-popup-impact',item.impact.reason));
      const locations=(item.placeIds||[]).map(id=>scene.locations.find(p=>p.id===id)?.name).filter(Boolean);entry.append(el('small','map-popup-location',locations.join('、')||'未明确地点'));popup.append(entry);
    }
  }
  function showPeople(items){heading(items.length>1?items.length+'位认识的人物':items[0].record.name);
    for(const {record} of items){const row=el('div','map-popup-person');const avatar=el('span','map-person-avatar');if(record.portraitUrl){const image=el('img');image.src=record.portraitUrl;image.alt='';avatar.append(image);}else avatar.textContent=record.name?.slice(0,1)||'人';const body=el('div');body.append(el('strong','',record.name));if(record.title)body.append(el('p','',record.title));const place=scene.locations.find(p=>p.id===record.locationId);body.append(el('small','',place?.name||'位置未明'));const action=el('button','text-button',record.isPlayer?'秘书':'联系');action.type='button';action.addEventListener('click',()=>tellParent('actor',record.id));body.append(action);row.append(avatar,body);popup.append(row);}
  }
  function newsItems(){const items=[];if(!scene?.active)return items;
    for(const record of scene.news||[]){if(!filters.get(record.category||'recent'))continue;for(const id of record.placeIds||[]){const p=scene.locations.find(x=>x.id===id);const position=p?.position||(p?.focusBounds?{x:(p.focusBounds[0]+p.focusBounds[2])/2,y:(p.focusBounds[1]+p.focusBounds[3])/2}:null);if(position)items.push({kind:'news',id:'n'+record.id+'-'+id,position,category:record.category,record});}}
    return items;
  }
  function personItems(){if(!scene?.active||!filters.get('person'))return [];
    return (scene.characters||[]).flatMap(record=>{const place=scene.locations.find(p=>p.id===record.locationId);return place?.position?[{kind:'person',id:'a'+record.id,position:place.position,record}]:[];});
  }
  function makePin(group,kind,index){const button=el('button','map-activity-pin '+(kind==='person'?'map-person-pin':'map-news-pin map-news-'+group.category));button.type='button';button.dataset.group=String(index);button.dataset.kind=kind;
    const count=new Set(group.items.map(x=>x.record.id)).size;button.setAttribute('aria-label',kind==='person'?group.items.map(x=>x.record.name).join('、'):MAP_CATEGORIES[group.category]+' · '+count+'条');
    const glyph=el('span','map-pin-glyph');
    if(kind==='person'){const record=group.items[0].record;if(record.portraitUrl){const img=el('img');img.src=record.portraitUrl;img.alt='';glyph.append(img);}else glyph.textContent=record.name?.slice(0,1)||'人';if(record.isPlayer)button.classList.add('map-player-pin');}
    else glyph.append(el('i','map-symbol map-symbol-'+group.category));
    button.append(glyph);if(count>1)button.append(el('span','map-pin-count',String(count)));
    if(kind==='news'&&(selected?.news===group.items[0].record.id||selected?.chain&&group.items.some(i=>i.record.chain?.id===selected.chain)))button.classList.add('selected');
    if(kind==='person'&&group.items.some(i=>i.record.id===selected?.actor))button.classList.add('selected');
    button.addEventListener('click',event=>{event.stopPropagation();prepareFocus();selected=kind==='person'?{actor:group.items[0].record.id}:{news:group.items[0].record.id};layer.querySelectorAll('.selected').forEach(e=>e.classList.remove('selected'));button.classList.add('selected');if(kind==='person')showPeople(group.items);else{showNews(group.items);tellParent('news',group.items[0].record.id);}});
    return button;
  }
  function draw(force=false){if(disposed)return;
    if(initialBounds&&map.w>0&&map.h>0){const bounds=initialBounds;initialBounds=null;if(map.fitted)map.fitBounds(bounds);}
    const personMetrics=personMarkerMetrics(map.v.s);
    layer.style.setProperty('--map-person-scale',String(personMetrics.scale));
    const news=clusterMapItems(newsItems(),map.v,28),people=clusterMapItems(personItems(),map.v,personMetrics.clusterRadius);
    const groupKey=JSON.stringify([news.map(g=>g.items.map(i=>i.id)),people.map(g=>g.items.map(i=>i.id))]);
    if(force||groupKey!==groupsSignature){groupsSignature=groupKey;layer.replaceChildren(...news.map((g,i)=>makePin(g,'news',i)),...people.map((g,i)=>makePin(g,'person',i)));}
    for(const button of layer.children){const group=(button.dataset.kind==='person'?people:news)[Number(button.dataset.group)];if(!group)continue;const person=button.dataset.kind==='person';const px=group.x+(person?personMetrics.offsetX:0),py=group.y+(person?personMetrics.offsetY:0);button.style.left=px+'px';button.style.top=py+'px';button.hidden=px<-30||py<-30||px>map.w+30||py>map.h+30;}
    links.setAttribute('viewBox',`0 0 ${map.w} ${map.h}`);links.replaceChildren();
    if(selected?.chain){const chain=scene?.chains.find(c=>c.id===selected.chain);const points=[];for(const id of chain?.eventIds||[]){const n=scene.news.find(x=>x.eventId===id);for(const placeId of n?.placeIds||[]){const p=scene.locations.find(x=>x.id===placeId)?.position;if(p)points.push([p.x*map.v.s+map.v.x,p.y*map.v.s+map.v.y]);}}if(points.length>1){const path=document.createElementNS('http://www.w3.org/2000/svg','polyline');path.setAttribute('points',points.map(p=>p.join(',')).join(' '));path.setAttribute('class','map-chain-line');links.append(path);}}
  }
  function selectNews(id,{chain=false}={}){const item=scene?.news.find(n=>String(n.id)===String(id));if(!item)return false;prepareFocus();selected=chain&&item.chain?{chain:item.chain.id}:{news:item.id};const places=(chain&&item.chain?item.chain.placeIds:item.placeIds).map(id=>scene.locations.find(p=>p.id===id)).filter(Boolean);
    if(places.length===1&&places[0].position)map.focus(places[0]);else if(places.length){const points=places.flatMap(p=>p.bounds?[[p.bounds[0],p.bounds[1]],[p.bounds[2],p.bounds[3]]]:p.position?[[p.position.x,p.position.y]]:[]);if(points.length){const xs=points.map(p=>p[0]),ys=points.map(p=>p[1]);map.fitBounds([Math.min(...xs)-100,Math.min(...ys)-100,Math.max(...xs)+100,Math.max(...ys)+100]);}}else map.reset();
    showNews(chain&&item.chain?scene.news.filter(n=>item.chain.eventIds.includes(n.eventId)).map(record=>({record})):[{record:item}],{chain:chain?item.chain:null});draw(true);return true;
  }
  function selectActor(id){const person=scene?.characters.find(c=>c.id===id);if(!person)return false;prepareFocus();selected={actor:person.id};const place=scene.locations.find(p=>p.id===person.locationId);if(place)map.focus(place);showPeople([{record:person}]);draw(true);return true;}
  function apply(value){if(!value||value.schemaVersion!==1)return;const next=JSON.stringify(value);if(next===signature)return;signature=next;const changedSession=scene?.sessionId!==value.sessionId;if(changedSession||!value.active)closePopup();if(changedSession&&value.active&&window.parent!==window&&!editing)initialBounds=value.locations.find(p=>p.kind==='region'&&p.name==='外城')?.focusBounds||null;scene=value;onScene(value);draw(true);if(selected?.news)showNews([{record:scene.news.find(n=>n.id===selected.news)}].filter(x=>x.record));else if(selected?.chain){const chain=scene.chains.find(c=>c.id===selected.chain);if(chain)showNews(scene.news.filter(n=>chain.eventIds.includes(n.eventId)).map(record=>({record})),{chain});else closePopup();}else if(selected?.actor){const record=scene.characters.find(c=>c.id===selected.actor);if(record)showPeople([{record}]);else closePopup();}}
  async function refresh(){if(disposed||editing||document.hidden)return;const seq=++requestId;try{const response=await fetch('/api/game/map',{credentials:'same-origin',cache:'no-store'});if(!response.ok)return;const value=await response.json();if(seq<lastApplied)return;lastApplied=seq;apply(value);}catch{}}
  const onMessage=event=>{if(event.origin!==location.origin||event.source!==window.parent||window.parent===window)return;const value=event.data;if(value?.type==='tiankang-map-scene'){lastApplied=++requestId;apply(value.scene);}else if(value?.type==='tiankang-map-focus'){if(value.kind==='news')selectNews(value.id,{chain:Boolean(value.chain)});else if(value.kind==='actor')selectActor(value.id);}};
  window.addEventListener('message',onMessage);
  const previous=map.draw;map.draw=function(...args){const value=previous.apply(this,args);draw();return value;};
  const onKey=event=>{if(event.key==='Escape')closePopup();};host.addEventListener('keydown',onKey);
  const timer=editing?null:setInterval(refresh,5000);if(!editing)void refresh();
  if(window.parent!==window)window.parent.postMessage({type:'tiankang-map-ready'},location.origin);
  return {apply,selectNews,selectActor,close:closePopup,refresh,get scene(){return scene;},dispose(){disposed=true;if(timer)clearInterval(timer);window.removeEventListener('message',onMessage);host.removeEventListener('keydown',onKey);map.draw=previous;layer.remove();links.remove();legend.remove();popup.remove();}};
}
