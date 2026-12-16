// The PSD source is rendered as geometry at the current camera scale.
// No raster preview or image pyramid participates in vector rendering.
export function resolveVectorObjects(source,overrides={}) {
  return (source?.objects||[]).map(object=>({...object,...overrides[object.id],baseVector:true}));
}
export function exportVectorMap(map) {
  const xml=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&apos;'}[c]));
  const parts=[`<svg xmlns="http://www.w3.org/2000/svg" width="${map.m.width}" height="${map.m.height}" viewBox="0 0 ${map.m.width} ${map.m.height}">`];
  for(const o of [...(map.vectorObjects||[]),...(map.edits||[])]){
    if(o.hidden||o.opacity===0)continue;
    const attributes=`id="${xml(o.id)}" opacity="${o.opacity??1}" fill="${xml(o.fill||'none')}" stroke="${xml(o.color||'none')}" stroke-width="${o.lineWidth||0}"`;
    if(o.kind==='path')parts.push(`<path ${attributes} fill-rule="${o.fillRule||'evenodd'}" transform="translate(${o.x} ${o.y}) scale(${o.width/o.originalWidth} ${o.height/o.originalHeight})" d="${xml(o.path)}"/>`);
    else if(o.kind==='stroke')parts.push(`<polyline ${attributes} stroke-linecap="round" stroke-linejoin="round" points="${o.points.map(p=>p.join(',')).join(' ')}"/>`);
    else if(o.kind==='rect')parts.push(`<rect ${attributes} x="${o.x}" y="${o.y}" width="${o.width}" height="${o.height}"/>`);
    else if(o.kind==='ellipse')parts.push(`<ellipse ${attributes} cx="${o.x+o.width/2}" cy="${o.y+o.height/2}" rx="${o.width/2}" ry="${o.height/2}"/>`);
    else if(o.kind==='text'){
      parts.push(`<g id="${xml(o.id)}" opacity="${o.opacity??1}" fill="${xml(o.color)}" font-size="${o.fontSize}" font-family="KingHwaOldSong,SimSun,serif">`);
      const lines=o.text.split('\n');
      if(o.vertical)lines.forEach((line,col)=>{const x=lines.length>1?o.x+o.width-o.fontSize/2-col*o.fontSize*1.2:o.x+o.width/2;[...line].forEach((char,i)=>parts.push(`<text x="${x}" y="${o.y+(i+.83)*o.fontSize}" text-anchor="middle">${xml(char)}</text>`));});
      else lines.forEach((line,i)=>parts.push(`<text x="${o.x}" y="${o.y+(i*1.2+.83)*o.fontSize}">${xml(line)}</text>`));
      parts.push('</g>');
    }else if(o.kind==='image'&&/^[a-f0-9]{64}$/.test(o.assetId))parts.push(`<image id="${xml(o.id)}" x="${o.x}" y="${o.y}" width="${o.width}" height="${o.height}" href="${location.origin}/api/world/assets/${o.assetId}"/>`);
  }
  return parts.join('')+'</svg>';
}
export async function loadVectorMap(map,manifest) {
  if(manifest.renderMode!=='vector'||!manifest.vectorSource)return false;
  if(!map.vectorDocument){const response=await fetch(manifest.vectorSource,{credentials:'same-origin',cache:'no-cache'});if(!response.ok)throw Error('矢量地图读取失败');const data=await response.json();if(data.schemaVersion!==1||data.sourceSha256!==manifest.vectorSourceSha256)throw Error('矢量地图校验失败');map.vectorDocument=data;}
  map.vectorObjects=resolveVectorObjects(map.vectorDocument,manifest.vectorOverrides);
  map.vectorPaths??=new Map();map.schedule();return true;
}
export function drawVectorMap(map) {
  if(!map.vectorDocument)return false;
  const ctx=map.ctx,{x,y,s}=map.v;
  ctx.save();ctx.translate(x,y);ctx.scale(s,s);
  let drawn=0;const smallText=[];
  for(const object of map.vectorObjects||[]){
    if(object.hidden||object.opacity===0)continue;
    if((object.x+object.width)*s+x<0||(object.y+object.height)*s+y<0||object.x*s+x>map.w||object.y*s+y>map.h)continue;
    ctx.save();ctx.globalAlpha=object.opacity??1;ctx.fillStyle=object.fill&&object.fill!=='none'?object.fill:object.color||'#293d35';ctx.strokeStyle=object.color&&object.color!=='none'?object.color:'#293d35';
    if(object.kind==='path'){
      let cached=map.vectorPaths.get(object.id);
      if(!cached||cached.source!==object.path){cached={source:object.path,path:new Path2D(object.path)};map.vectorPaths.set(object.id,cached);}
      ctx.translate(object.x,object.y);ctx.scale(object.width/object.originalWidth,object.height/object.originalHeight);
      if(object.fill&&object.fill!=='none')ctx.fill(cached.path,object.fillRule||'evenodd');
      if(object.lineWidth>0&&object.color!=='none'){ctx.lineWidth=object.lineWidth;ctx.stroke(cached.path);}
    }else if(object.kind==='rect')ctx.fillRect(object.x,object.y,object.width,object.height);
    else if(object.kind==='text'){
      // Source text stays editable; at a distant camera, labels use screen
      // type and collision detection instead of shrinking to illegibility.
      if(object.fontSize*s<11){if(object.fontSize>=30||s>=.12)smallText.push(object);ctx.restore();continue;}
      ctx.fillStyle=object.color;ctx.font=`${object.fontSize}px "KingHwaOldSong","SimSun",serif`;ctx.textBaseline='top';
      if(object.vertical){ctx.textAlign='center';const columns=object.text.split('\n');columns.forEach((line,col)=>{const cx=columns.length>1?object.x+object.width-object.fontSize/2-col*object.fontSize*1.2:object.x+object.width/2;[...line].forEach((c,i)=>ctx.fillText(c,cx,object.y+i*object.fontSize));});}
      else for(const [i,line] of object.text.split('\n').entries())ctx.fillText(line,object.x,object.y+i*object.fontSize*1.2,Math.max(object.width,object.fontSize));
    }
    drawn++;ctx.restore();
  }
  ctx.restore();
  const boxes=[];ctx.save();ctx.textAlign='center';ctx.textBaseline='middle';ctx.lineJoin='round';
  for(const o of smallText.sort((a,b)=>b.fontSize-a.fontSize)){
    const text=o.text.replace(/\s+/g,''),size=o.fontSize>=30?12:11,px=(o.x+o.width/2)*s+x,py=(o.y+o.height/2)*s+y;
    ctx.font=`${size}px "STSong","SimSun",serif`;const w=ctx.measureText(text).width+10,h=size+10;
    if(px<0||py<0||px>map.w||py>map.h||boxes.some(b=>Math.abs(b.x-px)<(b.w+w)/2&&Math.abs(b.y-py)<(b.h+h)/2))continue;
    boxes.push({x:px,y:py,w,h});ctx.lineWidth=4;ctx.strokeStyle='#f5f4eee8';ctx.strokeText(text,px,py);ctx.fillStyle=o.fontSize>=30?'#3c5145':'#5e6b5d';ctx.fillText(text,px,py);drawn++;
  }
  ctx.restore();map.vectorDrawn=drawn;return true;
}
