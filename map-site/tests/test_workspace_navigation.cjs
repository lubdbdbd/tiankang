'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const root=path.join(__dirname,'..');
const source=fs.readFileSync(path.join(root,'public/workspace.js'),'utf8').replace(/^import .*\r?\n/,'').replace(/export /g,'');
function environment({pathname='/map.html',admin=false,observer=true}={}) {
  const entries=[],properties=new Map(),listeners={},classes=new Set(['navigation-collapsed']);let height=62,resize;
  const nav={append(node){entries.push(node);},querySelector(selector){return entries.find(node=>selector==='[data-admin-entry]'?node.dataset.adminEntry:node.dataset.replayEntry);}};
  const navigation={getBoundingClientRect(){return {height};}};
  const body={style:{setProperty:(key,value)=>properties.set(key,value)},classList:{remove:name=>classes.delete(name)}};
  const document={body,querySelector:()=>navigation,querySelectorAll:selector=>selector==='.app-nav'?[nav]:[],createElement(){
    return {dataset:{},attributes:{},setAttribute(key,value){this.attributes[key]=value;},remove(){entries.splice(entries.indexOf(this),1);}};
  }};
  const context={document,location:{pathname},currentUser:()=>({isAdmin:admin}),accountReady:{then:fn=>fn()},openAccount(){},
    window:{addEventListener:(type,handler)=>listeners[type]=handler}};
  if(observer)context.ResizeObserver=class {constructor(callback){resize=callback;}observe(target){assert.equal(target,navigation);}};
  vm.createContext(context);vm.runInContext(source+'\nglobalThis.sync=syncAdminNavigation;',context);
  return {entries,properties,classes,context,listeners,setHeight(value){height=value;},resize:()=>resize()};
}
let checks=0;
function test(name,fn){fn();checks++;process.stdout.write('PASS '+name+'\n');}
test('shared navigation keeps one replay link and exposes admin only for the server role',()=>{
  const e=environment();assert.equal(e.entries.length,1);
  e.context.sync({isAdmin:true});e.context.sync({isAdmin:true});assert.equal(e.entries.length,2);
  assert.deepEqual(e.entries.map(node=>node.href),['/replay.html','/admin.html']);
  e.context.sync({isAdmin:false,username:'陆白'});assert.equal(e.entries.length,1);
});
test('responsive navigation measures its actual height and retires saved sidebar layout',()=>{
  const e=environment();assert.equal(e.classes.has('navigation-collapsed'),false);
  assert.equal(e.properties.get('--app-navigation-height'),'62px');
  e.setHeight(99);e.resize();assert.equal(e.properties.get('--app-navigation-height'),'99px');
  e.setHeight(62);e.listeners.resize();assert.equal(e.properties.get('--app-navigation-height'),'62px');
});
test('height updates work without ResizeObserver and in a hidden embedded map',()=>{
  const e=environment({observer:false});e.setHeight(0);e.listeners.resize();assert.equal(e.properties.get('--app-navigation-height'),'0px');
});
test('all workspace pages use the same navigation source without game-specific forks',()=>{
  for(const name of ['play','map','characters','replay','admin']){
    const html=fs.readFileSync(path.join(root,'public',name+'.html'),'utf8');
    assert.match(html,/href="\/workspace.css"/);assert.match(html,/class="app-navigation"/);
  }
  for(const name of ['play.css','play-workbench.css'])assert.doesNotMatch(fs.readFileSync(path.join(root,'public',name),'utf8'),/\.game-page \.app-(?:navigation|nav|brand)/);
});
process.stdout.write(checks+' workspace navigation checks passed.\n');
