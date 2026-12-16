/* One location window for the setting map and every embedded map. */
import {createRecruitment} from './recruitment.js';
export function assemblySeats(parties) {
  const total = parties.reduce((sum, p) => sum + p.seats, 0);
  if (!total || total > 500 || parties.some(p => !Number.isSafeInteger(p.seats) || p.seats < 0)) return [];
  const rows = Math.max(2, Math.ceil(Math.sqrt(total / 3)));
  const weights = Array.from({length: rows}, (_, i) => i + 2);
  const counts = weights.map(w => Math.floor(total * w / weights.reduce((a,b) => a+b, 0)));
  for (let i = counts.reduce((a,b) => a+b, 0); i < total; i++) counts[(total-i-1) % rows]++;
  const points = counts.flatMap((count, row) => Array.from({length: count}, (_, index) => {
    const angle = count === 1 ? Math.PI / 2 : Math.PI * (index / (count - 1));
    const radius = 78 + row * (100 / Math.max(1, rows-1));
    return {angle, radius, x: 220-radius*Math.cos(angle), y: 192-radius*Math.sin(angle)};
  })).sort((a,b) => a.angle-b.angle || b.radius-a.radius);
  let cursor = 0;
  for (const party of parties) for (let i=0; i<party.seats; i++) Object.assign(points[cursor++], {partyId:party.id, name:party.name, color:party.color});
  return points;
}

export function placeScene(scene, placeId) {
  if (!scene?.active) return {characters:[], news:[]};
  return {
    characters:(scene.characters || []).filter(c => c.locationId === placeId),
    news:(scene.news || []).filter(n => Array.isArray(n.placeIds) && n.placeIds.includes(placeId)).sort((a,b) => b.id-a.id),
  };
}

export function placeNewsDate(value) {
  const date=new Date(typeof value==='number' && value<1e12 ? value*1000 : value);
  return Number.isNaN(+date)?null:date;
}

export function createPlaceWindow({document, mode, characterStore, renderIntroduction, onClose, onSelect, onLocate}) {
  const make = (tag, cls, value) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (value !== undefined) node.textContent = value;
    return node;
  };
  if (!document.querySelector('link[data-place-window-style]')) {
    const sheet=make('link'); sheet.rel='stylesheet'; sheet.href='/place-window.css'; sheet.dataset.placeWindowStyle=''; document.head.append(sheet);
  }
  const dialog=make('dialog','place-window'); dialog.id='place-window'; dialog.setAttribute('aria-labelledby','place-window-title');
  const header=make('header','place-window-header'), titleBlock=make('div','place-window-heading');
  const region=make('p','place-window-region'), title=make('h2','',''); title.id='place-window-title'; title.tabIndex=-1;
  titleBlock.append(region,title);
  const locate=make('button','place-window-locate','定位到地图'); locate.type='button';
  const close=make('button','icon-button place-window-close','×'); close.type='button'; close.setAttribute('aria-label','关闭地点详情'); close.autofocus=true;
  header.append(titleBlock,locate,close);
  const tabs=make('nav','place-window-tabs'); tabs.setAttribute('aria-label','地点内容');
  const layout=make('div','place-window-layout'), left=make('aside','place-window-related'), center=make('section','place-window-activity'), right=make('section','place-window-introduction');
  left.id='place-window-related'; center.id='place-window-activity'; right.id='place-window-introduction';
  left.setAttribute('aria-label','关联人物和新闻'); center.setAttribute('aria-label','地点活动'); right.setAttribute('aria-label','地点介绍');
  layout.append(left,center,right); dialog.append(header,tabs,layout); document.body.append(dialog);
  let current=null, scene=null, generation=0, opener=null, catalogue=[], disposed=false;
  let recruitment=null;
  const tabButtons=[];
  for (const [view,label,panel] of [['activity','列席',center],['related','人物与新闻',left],['introduction','介绍',right]]) {
    const button=make('button','',label); button.type='button'; button.dataset.view=view; button.setAttribute('aria-controls',panel.id);
    button.onclick=()=>setView(view); tabs.append(button); tabButtons.push(button);
  }
  function setView(view) {
    dialog.dataset.view=view;
    for (const button of tabButtons) button.setAttribute('aria-pressed', String(button.dataset.view===view));
    for (const panel of [left,center,right]) panel.scrollTop=0;
  }
  function empty(message) { return make('p','place-window-empty',message); }
  function showRelated() {
    if (!current) return;
    const visible=placeScene(scene,current.id);
    const characters=mode==='game' || scene?.active ? visible.characters : catalogue;
    const people=make('section','place-window-people'); people.append(make('h3','','关联人物'));
    for (const person of characters) {
      const row=make('button','place-window-person'); row.type='button';
      const avatar=make('span','place-window-avatar');
      if (person.portraitUrl && /^\/(?!\/)/.test(person.portraitUrl)) { const image=make('img'); image.src=person.portraitUrl; image.alt=''; avatar.append(image); }
      else avatar.textContent=person.name?.slice(0,1) || '人';
      const words=make('span','place-window-person-words'); words.append(make('strong','',person.name)); if(person.title)words.append(make('small','',person.title));
      row.append(avatar,words); row.onclick=()=>onSelect('actor',person.id,Boolean(scene?.active)); people.append(row);
    }
    if (!characters.length) people.append(empty('暂无关联人物'));
    const news=make('section','place-window-news'); news.append(make('h3','','相关新闻'));
    for (const item of visible.news) {
      const row=make('button','place-window-news-item'); row.type='button'; row.dataset.newsId=String(item.id);
      const meta=make('span','place-window-news-meta');
      meta.append(make('span','place-window-news-category',item.categoryLabel || ({recent:'最近新闻',ongoing:'持续中新闻',major:'重大影响新闻'}[item.category]) || '新闻'));
      if (item.createdAt) { const date=placeNewsDate(item.createdAt); if(date){const time=make('time','',date.toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}));time.dateTime=date.toISOString();meta.append(time);} }
      row.append(meta,make('strong','',item.title || item.body?.slice(0,56) || '新闻'));
      if (item.body) row.append(make('span','place-window-news-body',item.body));
      if (item.chain) row.append(make('small','place-window-chain',item.chain.title+' · '+item.chain.index+'/'+item.chain.length));
      row.onclick=()=>onSelect('news',item.id,true); news.append(row);
    }
    if (!visible.news.length) news.append(empty('暂无相关新闻'));
    left.replaceChildren(people,news);
  }
  function renderAssembly(activity) {
    const heading=make('div','place-assembly-heading'); heading.append(make('h3','',activity.title));
    const reset=make('button','text-button','全部'); reset.type='button'; heading.append(reset); center.append(heading);
    const svg=document.createElementNS('http://www.w3.org/2000/svg','svg'); svg.setAttribute('viewBox','0 0 440 230'); svg.setAttribute('role','img');
    const total=activity.parties.reduce((sum,p)=>sum+p.seats,0);
    svg.setAttribute('aria-label',activity.title+'，共'+total+'席。'+activity.parties.map(p=>p.name+p.seats+'席').join('，')); svg.classList.add('place-seat-chart');
    for (const seat of assemblySeats(activity.parties)) {
      const dot=document.createElementNS('http://www.w3.org/2000/svg','circle'); dot.setAttribute('cx',seat.x);dot.setAttribute('cy',seat.y);dot.setAttribute('r','8');dot.setAttribute('fill',seat.color);dot.dataset.party=seat.partyId;svg.append(dot);
    }
    const count=document.createElementNS('http://www.w3.org/2000/svg','text');count.setAttribute('x','220');count.setAttribute('y','171');count.classList.add('place-seat-total');
    const label=document.createElementNS('http://www.w3.org/2000/svg','text');label.setAttribute('x','220');label.setAttribute('y','198');label.classList.add('place-seat-label');svg.append(count,label);center.append(svg);
    const legend=make('div','place-party-list'); legend.setAttribute('aria-label','政党议席'); center.append(legend);
    let active=null;
    const update=id=>{
      active=id; const party=activity.parties.find(p=>p.id===active); count.textContent=String(party?.seats ?? total); label.textContent=party?.name || '总席位';
      for(const dot of svg.querySelectorAll('circle'))dot.classList.toggle('seat-dimmed',Boolean(active&&dot.dataset.party!==active));
      for(const button of legend.children)button.setAttribute('aria-pressed',String(button.dataset.party===active));
      reset.disabled=!active;
    };
    for(const party of activity.parties) {
      const button=make('button','place-party');button.type='button';button.dataset.party=party.id;button.setAttribute('aria-label',party.name+'，'+party.seats+'席');
      const swatch=make('i','place-party-color');swatch.style.backgroundColor=party.color;swatch.setAttribute('aria-hidden','true');
      button.append(swatch,make('span','',party.name));const number=make('strong','',String(party.seats));number.append(make('small','','席'));button.append(number);
      button.onclick=()=>update(active===party.id?null:party.id);legend.append(button);
    }
    reset.onclick=()=>update(null);update(null);
  }
  function closeWindow() { generation++; recruitment?.dispose();recruitment=null;if(dialog.open)dialog.close(); }
  close.onclick=closeWindow;
  locate.onclick=()=>{const place=current;closeWindow();onLocate(place);};
  let backdropPointer=false;
  dialog.addEventListener('pointerdown',event=>{backdropPointer=event.target===dialog && (event.clientX<dialog.getBoundingClientRect().left || event.clientX>dialog.getBoundingClientRect().right || event.clientY<dialog.getBoundingClientRect().top || event.clientY>dialog.getBoundingClientRect().bottom);});
  dialog.addEventListener('click',event=>{if(event.target===dialog&&backdropPointer)closeWindow();backdropPointer=false;});
  dialog.addEventListener('cancel',event=>{event.preventDefault();event.stopPropagation();closeWindow();});
  dialog.addEventListener('close',()=>{if(dialog.open||disposed)return;document.documentElement.classList.remove('place-window-open');generation++;current=null;catalogue=[];const target=onClose() || (opener?.isConnected?opener:null);target?.focus({preventScroll:true});});
  return {
    element:dialog,
    async open(place,activity) {
      if(disposed)return;
      const token=++generation;
      recruitment?.dispose();recruitment=null;
      if(!dialog.open) opener=document.activeElement;
      current=place;catalogue=[];title.textContent=place.name;region.textContent=place.section || place.region || '天康城';
      locate.hidden=!(place.position || place.focusBounds);
      center.replaceChildren();center.dataset.empty=String(!activity);
      tabButtons[0].textContent=activity?.title || '活动';
      if(activity?.type==='assembly') renderAssembly(activity);
      if(activity?.type==='recruitment') recruitment=createRecruitment({document,container:center,placeId:place.id});
      renderIntroduction(place,right);
      showRelated();setView('activity');
      if(!dialog.open){document.documentElement.classList.add('place-window-open');dialog.showModal();}
      close.focus({preventScroll:true});
      if(mode!=='game' && !scene?.active) {
        try { const people=await characterStore.get(place.id); if(token!==generation || current!==place)return;catalogue=people;showRelated(); }
        catch(error) { if(token!==generation || current!==place)return; const retry=make('button','text-button','重新读取');retry.onclick=()=>this.open(place,activity);left.querySelector('.place-window-people').replaceChildren(make('h3','','关联人物'),empty(error.status===401?'请登录后查看':'人物读取失败'),retry); }
      }
    },
    close:closeWindow,
    updateScene(value) {scene=value;showRelated();recruitment?.refresh();},
    refresh() {characterStore.invalidate();if(current && mode!=='game'&&!scene?.active){const place=current,token=++generation;void characterStore.get(place.id).then(people=>{if(token===generation&&current===place){catalogue=people;showRelated();}}).catch(()=>{});}},
    dispose() {disposed=true;generation++;recruitment?.dispose();recruitment=null;document.documentElement.classList.remove('place-window-open');right.galleryPointerGuard?.dispose();for(const gallery of document.querySelectorAll('.place-image-window'))gallery.remove();dialog.remove();},
  };
}
