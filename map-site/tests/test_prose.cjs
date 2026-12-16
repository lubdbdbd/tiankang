const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../public/app.js'),'utf8');
const context=vm.createContext({});
vm.runInContext(source.slice(source.indexOf('const esc ='),source.indexOf('\nclass TileMap'))+'\nthis.render=markdown;',context);
const render=context.render;

test('Notion tab indentation nests child facts under their original party',()=>{
  const catalogue=JSON.parse(fs.readFileSync(path.join(__dirname,'../data/buildings.json'),'utf8'));
  const prose=render(catalogue.buildings.find(b=>b.id==='tk-003').description);
  const section=prose.match(/<details><summary>政党详细介绍<\/summary>(.*?)<\/details>/s)[1];
  assert.match(section,/^<ul><li>保守党<ul><li>主要由内城议员组成<\/li><li>反对变革，主张维稳<\/li><\/ul><\/li><li>工党<ul>/);
  assert.match(section,/<\/ul><\/li><li>魔法少女教团<ul>/);
  assert.match(section,/<\/ul><\/li><li>神都联合会<ul>/);
  assert.equal((section.match(/<ul>/g)||[]).length,5);
  assert.equal((section.match(/<li>/g)||[]).length,13);
});
test('spaces, tabs, three levels and blank lines preserve nested list ownership',()=>{
  assert.equal(render('- 甲\n  - 乙\n    - 丙\n\n  - 丁\n- 戊'),'<ul><li>甲<ul><li>乙<ul><li>丙</li></ul></li><li>丁</li></ul></li><li>戊</li></ul>');
  assert.equal(render('\t- 甲\n\t\t- 乙\n\t- 丙'),'<ul><li>甲<ul><li>乙</li></ul></li><li>丙</li></ul>');
});
test('numbered lists preserve numbering and mixed nested list types',()=>{
  assert.equal(render('3. 甲\n   - 乙\n4. 丙\n8. 丁'),'<ol start="3"><li>甲<ul><li>乙</li></ul></li><li>丙</li><li value="8">丁</li></ol>');
  assert.equal(render('- 甲\n1. 乙\n2. 丙'),'<ul><li>甲</li></ul><ol><li>乙</li><li>丙</li></ol>');
});
test('continuation paragraphs remain inside the correct item and following prose exits',()=>{
  assert.equal(render('- 甲\n  - 乙\n\n  甲的续段\n\n正文'),'<ul><li>甲<ul><li>乙</li></ul><p>甲的续段</p></li></ul><p>正文</p>');
});
test('details boundaries, escaped markup, emphasis and existing links survive nesting',()=>{
  assert.equal(render('<details>\n<summary>资料</summary>\n\t- **甲**\n\t\t- [原文](https://example.com)\n</details>\n后文'),'<details><summary>资料</summary><ul><li><strong>甲</strong><ul><li><a href="https://example.com" target="_blank" rel="noopener noreferrer">原文 ↗</a></li></ul></li></ul></details><p>后文</p>');
  const html=render('- <img src=x onerror=alert(1)>\n  - [链接](javascript:alert(1))');
  assert.ok(!html.includes('<img'));assert.ok(!html.includes('href="javascript:'));assert.match(html,/&lt;img/);
});
test('every original description renders with balanced lists and details',()=>{
  const rows=JSON.parse(fs.readFileSync(path.join(__dirname,'../data/buildings.json'),'utf8')).buildings;
  for(const row of rows){
    const html=render(row.description),stack=[];
    for(const tag of html.matchAll(/<(\/?)(ul|ol|li|details)(?:\s[^>]*)?>/g)){
      if(tag[1])assert.equal(stack.pop(),tag[2],row.id+' unbalanced nesting');else stack.push(tag[2]);
    }
    assert.equal(stack.length,0,row.id+' unclosed list');
  }
  assert.equal(rows.length,115);
});
