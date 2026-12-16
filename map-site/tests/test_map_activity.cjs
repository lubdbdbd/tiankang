const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const context=vm.createContext({});
for(const file of ['vector-map.js','map-activity.js'])vm.runInContext(fs.readFileSync(path.join(__dirname,'../public',file),'utf8').replace(/^export /gm,''),context);
vm.runInContext('this.api={clusterMapItems,personMarkerMetrics,resolveVectorObjects,exportVectorMap}',context);
const {clusterMapItems,personMarkerMetrics,resolveVectorObjects,exportVectorMap}=context.api;

test('person glyphs and anchor offsets shrink continuously with map scale',()=>{
  const near=personMarkerMetrics(.42),half=personMarkerMetrics(.21),overview=personMarkerMetrics(.042);
  assert.equal(near.scale,1);assert.equal(half.scale,.5);
  assert.ok(Math.abs(overview.scale-.1)<1e-10);
  assert.equal(half.offsetX,near.offsetX/2);assert.equal(half.offsetY,near.offsetY/2);
  assert.ok(overview.scale<half.scale);assert.equal(overview.clusterRadius,28);
  assert.equal(personMarkerMetrics(4).scale,1.25);
});
test('small visible person glyphs retain accessible grouping and every identity',()=>{
  const people=Array.from({length:7},(_,id)=>({id,position:{x:100+id*10,y:100}}));
  const camera={x:0,y:0,s:.042},groups=clusterMapItems(people,camera,personMarkerMetrics(camera.s).clusterRadius);
  assert.equal(groups.length,1);assert.equal(groups[0].items.length,7);
  const zoom={x:0,y:0,s:4};assert.equal(clusterMapItems(people,zoom,personMarkerMetrics(zoom.s).clusterRadius).flatMap(g=>g.items).length,7);
});
test('screen clustering follows zoom and retains every event with major priority',()=>{
  const points=[{position:{x:10,y:20},category:'recent'},{position:{x:35,y:20},category:'major'},{position:{x:100,y:20},category:'ongoing'}];
  assert.equal(clusterMapItems(points,{x:0,y:0,s:1}).length,2);
  const distant=clusterMapItems(points,{x:50,y:50,s:.1});assert.equal(distant.length,1);assert.equal(distant[0].category,'major');assert.equal(distant[0].items.length,3);
  assert.equal(clusterMapItems(points,{x:0,y:0,s:3}).length,3);
});
test('drafts never mutate the original geometry or hidden source layers',()=>{
  const original={objects:[{id:'psd-1',x:2,text:'旧文字',hidden:true}]};const next=resolveVectorObjects(original,{'psd-1':{text:'新文字',x:50}});
  assert.equal(next[0].text,'新文字');assert.equal(next[0].hidden,true);assert.equal(original.objects[0].x,2);assert.equal(next[0].baseVector,true);
});
test('SVG export contains editable paths, source text, overlays and no injected markup',()=>{
  const xml=exportVectorMap({m:{width:100,height:100},vectorObjects:[{id:'p',kind:'path',x:0,y:0,width:10,height:10,originalWidth:10,originalHeight:10,path:'M0 0L10 10Z',fill:'#faf8f3',color:'#26483f',lineWidth:2},{id:'t',kind:'text',x:2,y:4,width:40,height:20,fontSize:10,text:'<script>坏 & 文本</script>',color:'#26483f'},{id:'hidden',hidden:true,kind:'rect'}],edits:[{id:'draw',kind:'stroke',points:[[1,2],[3,4]],color:'#26483f',lineWidth:2}]});
  assert.match(xml,/<path /);assert.match(xml,/<text /);assert.match(xml,/<polyline /);assert.match(xml,/&lt;script&gt;/);assert.ok(!xml.includes('<script>'));assert.ok(!xml.includes('id="hidden"'));assert.ok(!xml.includes('<image'));
});
