#!/usr/bin/env node
'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {createResolver} = require('../public/place-references.js');
const catalogue = JSON.parse(fs.readFileSync(path.resolve(__dirname, '../data/buildings.json'), 'utf8'));
const resolver = createResolver(catalogue);
const targets = (text, source) => resolver.splitText(text, source).filter(part => part.placeId).map(part => part.placeId);

// Independently reviewed target sets for every description in revision 3.
// Counts are deliberately not snapshots of the rendering implementation.
const expectedTargets = `
001:002 027 035 103
002:001 003 004 005 006 007 009 010
003:001 011 030 035 103
004:041
005:004 011 066
006:001 011 035 103
007:004
008:011 109
009:001 005 035 103
010:
011:002 004 006 008 074
012:011
013:001 002 006 011 035
014:004
015:001 011 013
016:014 035 103
017:001 004 035 103 107
018:
019:001
020:
021:037
022:021 030
023:
024:004 021 023 037
025:001 004
026:011 013
027:001
028:027
029:001 028 035 073
030:001 012 016 022
031:011 030 103
032:024
033:001 004 035 103
034:001
035:
036:035
037:103
038:
039:004
040:001 024
041:004 024 107
042:
043:
044:
045:
046:
047:035
048:001 035 103
049:024 048 103
050:048 103 107
051:004
052:011 016 103
053:001 103
054:011 021 030 031 035 051
055:056
056:084
057:004
058:
059:
060:024
061:
062:011
063:064 069
064:001 063 066 069 071
065:064 103
066:
067:066
068:
069:024 064 070
070:029 073
071:069 070
072:
073:024 103
074:011 054
075:001 035
076:072
077:001 035 073 103
078:
079:072 076
080:001 011
081:011 074
082:
083:084
084:
085:
086:
087:086
088:035 103
089:011 057 084
090:082
091:
092:
093:
094:011 083 093
095:024
096:
097:054 103
098:035 103
099:
100:
101:
102:024
103:107
104:001 103
105:103
106:103
107:001 035 103
108:106
109:
110:103
111:
112:
113:112
114:
115:008
`.trim().split('\n').map(line => {
  const [id, values] = line.split(':');
  return [`tk-${id}`, values.trim() ? values.trim().split(/\s+/).map(value => `tk-${value}`) : []];
});
assert.equal(expectedTargets.length, 115);
assert.equal(catalogue.buildings.length, expectedTargets.length, 'Update the reviewed reference audit when catalogue entries change');
const reviewed = new Map(expectedTargets);
let linkCount = 0;
for (const place of catalogue.buildings) {
  const parts = resolver.splitText(place.description, place.id);
  assert.equal(parts.map(part => part.text).join(''), place.description, `${place.id}: preserve every source character`);
  const links = parts.filter(part => part.placeId);
  assert.ok(links.every(part => part.placeId !== place.id), `${place.id}: no self navigation`);
  assert.deepEqual([...new Set(links.map(part => part.placeId))].sort(), reviewed.get(place.id), `${place.id} ${place.name}: reviewed cross references`);
  for (const part of links) assert.equal(part.placeName, catalogue.buildings.find(target => target.id === part.placeId).name);
  linkCount += links.length;
}

assert.deepEqual(targets('磊公司向“鑫”公司借款；鑫投资公司；鑫控股公司。', 'tk-073'), ['tk-024', 'tk-024', 'tk-024']);
assert.deepEqual(targets('磊土木公司、磊建筑公司、“磊”土木公司', 'tk-024'), ['tk-073', 'tk-073', 'tk-073']);
assert.deepEqual(targets('神都大学政治经济学院与神都大学美院、医学研究院', 'tk-024'), ['tk-074', 'tk-066', 'tk-016']);
assert.deepEqual(targets('深度大学医学研究院与深度大学', 'tk-030'), ['tk-016', 'tk-011']);
assert.deepEqual(targets('魔法少女教团与文艺联合会', 'tk-024'), ['tk-030', 'tk-022']);
assert.deepEqual(targets('内城官署、天地仁义长安万年区政府、朱雀区政府', 'tk-024'), ['tk-025', 'tk-025', 'tk-038']);
assert.deepEqual(targets('“紫薇”、紫薇区、紫薇门、“九重天”', 'tk-024'), ['tk-002', 'tk-055', 'tk-002']);
assert.deepEqual(targets('内天门商圈', 'tk-054'), ['tk-021']);
assert.deepEqual(targets('内天门商圈', 'tk-001'), [], 'A local description does not create a global invented place alias');
assert.deepEqual(targets('制片厂', 'tk-094'), ['tk-093']);
assert.deepEqual(targets('制片厂、瓦尔帕莱索', 'tk-001'), [], 'Shared ship/studio name needs explicit context');
assert.deepEqual(targets('瓦尔帕莱索号战舰、瓦尔帕莱索电影制片厂', 'tk-001'), ['tk-094', 'tk-093']);
assert.deepEqual(targets('奶龙和奶蛙、鑫哥、乾哥、冬泳怪鸽、神都联合会、北海、临川河、扶桑门', 'tk-024'), [], 'People, creatures and uncatalogued places are not location aliases');
assert.deepEqual(targets('内/中/外城、内外天门大街', 'tk-024'), ['tk-001', 'tk-035', 'tk-103', 'tk-021', 'tk-037']);
assert.deepEqual(targets('Infosphere、Infsphere、AveGojica、xInfosphere、InfosphereX、myAveGojica2', 'tk-024'), ['tk-060', 'tk-060', 'tk-088']);
assert.deepEqual(createResolver([{id: 'a', name: '同名'}, {id: 'b', name: '同名'}]).splitText('同名'), [{text: '同名'}], 'Conflicting names remain plain text');
assert.deepEqual(createResolver([{id: 'tk-011', name: '神都大学'}, {id: 'a', name: '神都大学本部'}]).splitText('神都大学本部'), [{text: '神都大学本部'}], 'An alias collision blocks the whole longest name instead of linking a shorter prefix');
assert.deepEqual(createResolver([{id: 'tk-011', name: '神都大学'}, {id: 'tk-016', name: '神都大学医学研究院', status: 'hidden'}]).splitText('神都大学医学研究院、医学研究院与神都大学'), [{text: '神都大学医学研究院、医学研究院与'}, {text: '神都大学', placeId: 'tk-011', placeName: '神都大学'}], 'Hidden targets consume their complete names and aliases without exposing a link or falling back to a shorter prefix');
assert.deepEqual(createResolver([{id: 'tk-011', name: '神都大学'}]).splitText('“鑫”公司与神都大学'), [{text: '“鑫”公司与'}, {text: '神都大学', placeId: 'tk-011', placeName: '神都大学'}], 'An alias cannot create a link to a missing catalogue ID');

// Minimal DOM representation exercises mutation of already-rendered Markdown.
// Links, code, attributes, interactive controls and formatting must survive.
class Node {
  constructor(type, doc) { this.nodeType = type; this.ownerDocument = doc; this.childNodes = []; this.parentNode = null; }
  appendChild(child) {
    if (child.nodeType === 11) { for (const item of [...child.childNodes]) this.appendChild(item); return child; }
    child.parentNode = this; this.childNodes.push(child); return child;
  }
  replaceChild(replacement, child) {
    const index = this.childNodes.indexOf(child);
    assert.ok(index >= 0);
    const incoming = replacement.nodeType === 11 ? replacement.childNodes : [replacement];
    incoming.forEach(item => { item.parentNode = this; });
    this.childNodes.splice(index, 1, ...incoming); child.parentNode = null;
  }
  get textContent() { return this.nodeType === 3 ? this.nodeValue : this.childNodes.map(child => child.textContent).join(''); }
  set textContent(text) { this.childNodes = []; this.appendChild(this.ownerDocument.createTextNode(text)); }
}
class Element extends Node {
  constructor(tag, doc) { super(1, doc); this.tagName = tag.toUpperCase(); this.dataset = {}; this.attributes = new Map(); }
  hasAttribute(name) { return this.attributes.has(name) || name === 'data-place-id' && this.dataset.placeId !== undefined; }
  setAttribute(name, value) { this.attributes.set(name, value); }
}
class Document {
  createElement(tag) { return new Element(tag, this); }
  createTextNode(value) { const node = new Node(3, this); node.nodeValue = value; return node; }
  createDocumentFragment() { return new Node(11, this); }
}
const document = new Document();
const element = (tag, text, attributes = {}) => {
  const node = document.createElement(tag); node.textContent = text;
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  return node;
};
const body = document.createElement('div');
const emphasis = element('strong', '“鑫”公司');
const existing = element('a', '磊公司', {href: 'https://example.com'});
const code = element('code', '鑫公司');
const button = element('button', '神都大学');
const editable = element('span', '文艺联合会', {contenteditable: ''});
const list = document.createElement('ul');
list.appendChild(element('li', '魔法少女教团与医学研究院'));
const details = document.createElement('details');
details.appendChild(element('summary', '永乐神殿'));
details.appendChild(list);
const attribute = element('span', '<img src=x onerror=alert(1)>神都大学', {title: '鑫公司'});
for (const node of [emphasis, existing, code, button, editable, details, attribute]) body.appendChild(node);
const originalText = body.textContent;
assert.equal(resolver.linkify(body, 'tk-001'), 5);
assert.equal(body.textContent, originalText);
assert.equal(emphasis.childNodes[0].tagName, 'A', 'Formatting wraps the generated anchor');
assert.equal(existing.childNodes.length, 1, 'Do not nest links');
assert.equal(existing.childNodes[0].nodeType, 3);
for (const protectedNode of [code, button, editable]) assert.equal(protectedNode.childNodes[0].nodeType, 3);
assert.equal(attribute.attributes.get('title'), '鑫公司', 'Attributes are never rewritten');
assert.equal(attribute.childNodes[0].nodeValue, '<img src=x onerror=alert(1)>', 'Text remains text without HTML injection');
assert.equal(resolver.linkify(body, 'tk-001'), 0, 'Linkification is idempotent');
const anchor = emphasis.childNodes[0];
assert.equal(anchor.href, '#tk-024');
assert.equal(anchor.dataset.placeId, 'tk-024');
assert.equal(anchor.title, '鑫投资控股公司总部');

console.log(`Place reference checks passed: ${catalogue.buildings.length} descriptions, ${linkCount} cross-reference occurrences, aliases, ambiguity, preserved text and DOM safety.`);
