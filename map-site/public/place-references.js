(function (root, factory) {
  'use strict';
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.PlaceReferences = api;
})(typeof globalThis === 'object' ? globalThis : this, function () {
  'use strict';

  // Explicit catalogue aliases. Keep story text and stable IDs in buildings.json.
  // Source-limited aliases resolve local shorthand without reusing it elsewhere.
  const ALIASES = {
    'tk-001': ['内城', '天地仁义长安万年区'],
    'tk-002': ['“紫薇”', '“九重天”', '九重天'],
    'tk-011': ['神都大学本校', '神都大学本部', '神都大学藏书阁', '深度大学'],
    'tk-014': ['徵羽报纸'],
    'tk-016': ['医学研究院', '深度大学医学研究院'],
    'tk-020': ['丰台名酒'],
    'tk-021': [{text: '内天门商圈', sources: ['tk-054']}],
    'tk-022': ['文艺联合会'],
    'tk-024': ['鑫投资控股公司', '鑫投资公司', '鑫控股公司', '鑫公司总部', '鑫公司', '“鑫”公司', '“鑫”'],
    'tk-025': ['内城官署', '天地仁义长安万年区政府'],
    'tk-030': ['魔法少女教团'],
    'tk-037': ['外天门商圈', '外天门大街'],
    'tk-038': ['朱雀区政府'],
    'tk-040': ['萱菲赛马公司'],
    'tk-041': [{text: '印钞厂', sources: ['tk-004']}],
    'tk-044': ['琉璃厂'],
    'tk-047': ['秋月公司'],
    'tk-049': ['落梅公司'],
    'tk-052': ['奶龙研究院'],
    'tk-054': [{text: '百合女', sources: ['tk-074']}],
    'tk-060': ['Infosphere', 'Infsphere'],
    'tk-066': ['神都大学美院', '美术学院'],
    'tk-071': ['言和区政府'],
    'tk-073': ['磊土木承包公司', '磊土木公司', '磊建筑公司', '磊公司', '“磊”土木承包公司', '“磊”土木公司', '“磊”公司'],
    'tk-074': ['神都大学政治经济学院', '政治与经济学院', '政治经济学院', {text: '政经男', sources: ['tk-074']}],
    'tk-080': ['朱江孤儿院'],
    'tk-081': ['商学院'],
    'tk-082': ['窜汽车企业', '窜公司', '窜牌汽车'],
    'tk-088': ['AveGojica'],
    'tk-089': ['m老书店'],
    'tk-093': [{text: '瓦尔帕莱索', sources: ['tk-093']}, {text: '制片厂', sources: ['tk-094']}],
    'tk-094': ['瓦尔帕莱索号战舰', '瓦尔帕莱索超级战舰'],
    'tk-095': ['鑫乐银行'],
    'tk-107': ['火云会'],
    'tk-110': ['永乐小学', '永乐中学']
  };
  const COMPOUNDS = [
    {text: '内/中/外城', parts: [['内', 'tk-001'], ['/'], ['中', 'tk-035'], ['/'], ['外城', 'tk-103']]},
    {text: '内外天门大街', parts: [['内', 'tk-021'], ['外天门大街', 'tk-037']]}
  ];
  const SKIP_TAGS = new Set(['A', 'BUTTON', 'CODE', 'PRE', 'SCRIPT', 'STYLE', 'TEXTAREA', 'SELECT', 'OPTION', 'SVG', 'MATH']);
  const isLatinWord = character => /[\p{L}\p{N}_]/u.test(character || '') && /[\x00-\x7f]/.test(character || '');

  function createResolver(input) {
    const buildings = Array.isArray(input) ? input : input?.buildings || [];
    const places = new Map(buildings.map(place => [place.id, place]));
    const trie = new Map();

    function add(text, target, sources, parts) {
      if (!text || (!parts && !places.has(target))) return;
      let node = trie;
      for (const character of text) {
        if (!node.has(character)) node.set(character, new Map());
        node = node.get(character);
      }
      const candidates = node.get(null) || [];
      candidates.push({text, target, sources, parts});
      node.set(null, candidates);
    }
    for (const place of buildings) add(place.name, place.id);
    for (const [id, aliases] of Object.entries(ALIASES)) {
      for (const alias of aliases) {
        if (typeof alias === 'string') add(alias, id);
        else add(alias.text, id, alias.sources);
      }
    }
    for (const compound of COMPOUNDS) {
      if (compound.parts.every(part => !part[1] || places.has(part[1]))) add(compound.text, null, null, compound.parts);
    }

    function splitText(value, sourceId) {
      const text = String(value ?? '');
      const result = [];
      function append(fragment, id) {
        const candidate = id && id !== sourceId ? places.get(id) : null;
        const place = candidate?.status !== 'hidden' ? candidate : null;
        if (!fragment) return;
        if (!place && result.length && !result[result.length - 1].placeId) result[result.length - 1].text += fragment;
        else result.push(place ? {text: fragment, placeId: place.id, placeName: place.name} : {text: fragment});
      }
      let plainStart = 0;
      for (let offset = 0; offset < text.length;) {
        let node = trie, match = null, cursor = offset;
        while (cursor < text.length) {
          const character = String.fromCodePoint(text.codePointAt(cursor));
          if (!node.has(character)) break;
          node = node.get(character);
          cursor += character.length;
          const candidates = (node.get(null) || []).filter(candidate => !candidate.sources || candidate.sources.includes(sourceId));
          if (!candidates.length) continue;
          // Latin names must be complete words, including their trailing edge.
          if ((isLatinWord(text[offset]) && isLatinWord(text[offset - 1])) ||
              (isLatinWord(text[cursor - 1]) && isLatinWord(text[cursor]))) continue;
          const scoped = candidates.filter(candidate => candidate.sources);
          const eligible = scoped.length ? scoped : candidates;
          const targets = new Set(eligible.map(candidate => candidate.target));
          match = {end: cursor, candidate: targets.size === 1 ? eligible[0] : null};
        }
        if (!match) { offset += String.fromCodePoint(text.codePointAt(offset)).length; continue; }
        append(text.slice(plainStart, offset));
        if (match.candidate?.parts) {
          for (const [fragment, id] of match.candidate.parts) append(fragment, id);
        } else append(text.slice(offset, match.end), match.candidate?.target);
        offset = match.end;
        plainStart = offset;
      }
      append(text.slice(plainStart));
      return result;
    }

    function linkify(element, sourceId) {
      if (!element?.ownerDocument) return 0;
      const document = element.ownerDocument;
      const textNodes = [];
      function visit(node) {
        if (node.nodeType === 3) { textNodes.push(node); return; }
        if (node.nodeType !== 1 || SKIP_TAGS.has(node.tagName.toUpperCase()) ||
            node.hasAttribute('contenteditable') || node.hasAttribute('data-place-id')) return;
        for (const child of Array.from(node.childNodes)) visit(child);
      }
      visit(element);
      let count = 0;
      for (const node of textNodes) {
        const fragments = splitText(node.nodeValue, sourceId);
        if (!fragments.some(fragment => fragment.placeId)) continue;
        const replacement = document.createDocumentFragment();
        for (const fragment of fragments) {
          if (!fragment.placeId) replacement.appendChild(document.createTextNode(fragment.text));
          else {
            const anchor = document.createElement('a');
            anchor.className = 'place-reference';
            anchor.href = `#${fragment.placeId}`;
            anchor.dataset.placeId = fragment.placeId;
            anchor.title = fragment.placeName;
            anchor.textContent = fragment.text;
            replacement.appendChild(anchor);
            count++;
          }
        }
        node.parentNode.replaceChild(replacement, node);
      }
      return count;
    }

    return Object.freeze({splitText, linkify});
  }

  return Object.freeze({createResolver});
});
