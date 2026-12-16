const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const root=path.resolve(__dirname,'..'),context=vm.createContext({});
vm.runInContext(fs.readFileSync(path.join(root,'public/place-window.js'),'utf8').replace(/^import .*;\r?\n/gm,'').replace(/^export /gm,''),context);
const {assemblySeats,placeScene,placeNewsDate}=context;
const config=JSON.parse(fs.readFileSync(path.join(root,'public/place-activities.json'),'utf8'));
const parties=config.places['tk-003'].parties;
test('the chamber preserves all 49 source seats and all four party totals',()=>{
  const places=JSON.parse(fs.readFileSync(path.join(root,'data/buildings.json'),'utf8')).buildings;
  const source=places.find(p=>p.id==='tk-003');
  for(const p of parties)assert.ok(source.description.includes(`${p.name}（${p.seats}席）`));
  const seats=assemblySeats(parties);assert.equal(seats.length,49);
  for(const p of parties)assert.equal(seats.filter(s=>s.partyId===p.id).length,p.seats);
  for(const s of seats){assert.ok(Number.isFinite(s.x)&&Number.isFinite(s.y));assert.ok(s.x>=30&&s.x<=410&&s.y>=0&&s.y<=192);}
  assert.equal(new Set(seats.map(s=>`${s.x}:${s.y}`)).size,49);
  for(let i=0;i<seats.length;i++)for(let j=i+1;j<seats.length;j++)assert.ok(Math.hypot(seats[i].x-seats[j].x,seats[i].y-seats[j].y)>16,'seats must not overlap');
});
test('seat geometry tolerates a small chamber and refuses invalid totals',()=>{
  assert.equal(assemblySeats([{id:'a',seats:1}]).length,1);
  for(const seats of [-1,1.5,501,NaN])assert.equal(assemblySeats([{id:'a',seats}]).length,0);
  assert.equal(assemblySeats([]).length,0);
});
test('place relations use only the observer scene and clear when the game ends',()=>{
  const scene={active:true,characters:[{id:'known',locationId:'tk-003'},{id:'elsewhere',locationId:'tk-004'}],news:[{id:4,placeIds:['tk-003']},{id:9,placeIds:['tk-003','tk-004']},{id:10,placeIds:['tk-004']}]};
  const result=placeScene(scene,'tk-003');
  assert.equal(result.characters.length,1);assert.equal(result.characters[0].id,'known');
  assert.equal(result.news.map(n=>n.id).join(','),'9,4');
  assert.equal(placeScene({...scene,active:false},'tk-003').characters.length,0);
  assert.equal(placeScene({...scene,active:false},'tk-003').news.length,0);
  assert.equal(scene.news.map(n=>n.id).join(','),'4,9,10','filtering must not mutate shared scene order');
});
test('news timestamps accept seconds, milliseconds and ISO dates',()=>{
  for(const value of [1793318400,1793318400000,'2026-10-30T00:00:00Z'])assert.equal(placeNewsDate(value).toISOString(),'2026-10-30T00:00:00.000Z');
  assert.equal(placeNewsDate('bad date'),null);
});
