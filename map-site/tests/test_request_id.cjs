const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const vm = require('node:vm');
const crypto = require('node:crypto');
const source = fs.readFileSync(require('node:path').join(__dirname,'../public/request-id.js'),'utf8').replace(/^export /gm,'');
function generator(availableCrypto, extra = {}) {
  const context = vm.createContext({crypto:availableCrypto, ...extra});
  vm.runInContext(source + '\nglobalThis.generate = createRequestId;', context);
  return context.generate;
}
test('request identities retain the native generator when available', () => {
  assert.equal(generator({randomUUID:()=>'native-id'})(), 'native-id');
});
test('HTTP request identities stay unique and fit server limits without randomUUID', () => {
  const generate = generator({getRandomValues:crypto.webcrypto.getRandomValues.bind(crypto.webcrypto)});
  const ids = Array.from({length:10000}, generate);
  assert.equal(new Set(ids).size, ids.length);
  for (const id of ids) assert.match(id,/^[\da-f]{8}-[\da-f]{4}-4[\da-f]{3}-[89ab][\da-f]{3}-[\da-f]{12}$/);
});
test('legacy fallback remains unique within one clock tick even with a repeated random value', () => {
  const generate = generator(undefined, {Date:{now:()=>100},Math:{random:()=>.5}});
  const ids = Array.from({length:1000}, generate);
  assert.equal(new Set(ids).size, ids.length);
  for (const id of ids) assert.ok(id.length <= 128);
});

test('image connector controls complete on HTTP without randomUUID', async () => {
  const listeners=[]; const messages=[];
  const origin='http://127.0.0.1:8787';
  const window={addEventListener:(name,listener)=>listeners.push(listener),postMessage:(data,target)=>messages.push({data,target})};
  const context=vm.createContext({window,location:{origin},setTimeout,clearTimeout,
    crypto:{getRandomValues:crypto.webcrypto.getRandomValues.bind(crypto.webcrypto)}});
  const ui=fs.readFileSync(require('node:path').join(__dirname,'../public/image-browser-ui.js'),'utf8')
    .replace(/^import .*;\r?\n/gm,'').replace(/^export /gm,'');
  vm.runInContext(source+'\n'+ui+'\nglobalThis.control=imageBrowserControl;',context);
  for(const action of ['start','pause','status']){
    const result=context.control(action);const message=messages.at(-1);
    assert.equal(message.target,origin);assert.equal(message.data.action,action);
    assert.match(message.data.requestId,/^[a-f0-9-]{36}$/);
    for(const listener of listeners)listener({source:window,origin,data:{target:'tiankang-image-control-result',
      requestId:message.data.requestId,result:{ok:true,connected:true}}});
    assert.equal((await result).connected,true);
  }
  assert.equal(new Set(messages.map(item=>item.data.requestId)).size,3);
});
