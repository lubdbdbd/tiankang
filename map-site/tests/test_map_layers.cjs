const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const test=require('node:test');
const assert=require('node:assert/strict');
const source=fs.readFileSync(path.join(__dirname,'../public/map-layers.js'),'utf8').replace('export function','function');
function render(edits){
  const calls=[];
  const ctx=new Proxy({}, {get:(_,key)=>(...args)=>calls.push([key,...args]),set:(_,key,value)=>{calls.push(['style',key,value]);return true;}});
  const context=vm.createContext({Map,Image:class{set src(value){calls.push(['imageSrc',value]);}},Math});
  vm.runInContext(source,context);
  const map={ctx,v:{x:20,y:30,s:.5},edits,schedule(){}};
  context.drawMapLayers(map);
  return calls;
}
test('canvas overlays use the same world transform as the original map',()=>{
  const calls=render([{kind:'rect',x:10,y:20,width:80,height:40,fill:'#eadbbe',lineWidth:0}]);
  assert.deepEqual(calls.find(row=>row[0]==='translate'),['translate',20,30]);
  assert.deepEqual(calls.find(row=>row[0]==='scale'),['scale',.5,.5]);
  assert.deepEqual(calls.find(row=>row[0]==='rect'),['rect',10,20,80,40]);
  assert.ok(calls.some(row=>row[0]==='fill'));
  assert.ok(!calls.some(row=>row[0]==='stroke'));
});
test('freehand stroke and text preserve entered points and line breaks',()=>{
  const calls=render([{kind:'stroke',points:[[1,2],[3,4]],lineWidth:5},{kind:'text',text:'甲\n乙',x:50,y:70,fontSize:20,fill:'none',color:'#233344'}]);
  assert.deepEqual(calls.find(row=>row[0]==='moveTo'),['moveTo',1,2]);
  assert.deepEqual(calls.find(row=>row[0]==='lineTo'),['lineTo',3,4]);
  assert.deepEqual(calls.filter(row=>row[0]==='fillText'),[['fillText','甲',50,70],['fillText','乙',50,98]]);
  assert.ok(calls.some(row=>row[0]==='style'&&row[1]==='fillStyle'&&row[2]==='#233344'));
  assert.ok(!calls.some(row=>row[0]==='style'&&row[2]==='none'));
});
test('map images load only authorized same-origin content hashes',()=>{
  const hash='a'.repeat(64);
  const calls=render([{kind:'image',assetId:'https://example.com/x'},{kind:'image',assetId:hash}]);
  assert.deepEqual(calls.filter(row=>row[0]==='imageSrc'),[['imageSrc','/api/world/assets/'+hash]]);
});
