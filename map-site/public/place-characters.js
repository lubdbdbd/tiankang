(function (root, factory) {
  'use strict';
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.PlaceCharacters = api;
})(typeof globalThis === 'object' ? globalThis : this, function () {
  'use strict';

  function relatedToPlace(characters, placeId) {
    return characters.filter(character => character.profileCount > 0
      && typeof character.id === 'string' && typeof character.name === 'string'
      && Array.isArray(character.placeIds) && character.placeIds.includes(placeId));
  }

  function createStore({fetcher = (...args) => fetch(...args), now = () => Date.now(), ttl = 30000} = {}) {
    let cached = null, pending = null, version = 0;
    function invalidate() { version++; cached = null; }
    function wait(active) {
      return active.promise.then(
        data => active.version === version ? data : catalogue(),
        error => active.version === version ? Promise.reject(error) : catalogue(),
      );
    }
    function catalogue() {
      if (cached && now() - cached.time < ttl) return Promise.resolve(cached.characters);
      if (pending) return wait(pending);
      const active = {version};
      active.promise = (async () => {
        const response = await fetcher('/api/characters', {credentials: 'same-origin', cache: 'no-store'});
        if (!response.ok) {
          const error = new Error('角色读取失败。');
          error.status = response.status;
          throw error;
        }
        const data = await response.json();
        if (!Array.isArray(data.characters)) throw new Error('角色读取失败。');
        if (active.version === version) cached = {time: now(), characters: data.characters};
        return data.characters;
      })().finally(() => { if (pending === active) pending = null; });
      pending = active;
      return wait(active);
    }
    return {invalidate, get: placeId => catalogue().then(characters => relatedToPlace(characters, placeId))};
  }

  function createPanel({document, store, onUnauthorized = () => {}}) {
    let current = null, generation = 0;
    const element = (tag, className, text) => {
      const node = document.createElement(tag);
      node.className = className;
      if (text !== undefined) node.textContent = text;
      return node;
    };
    async function render() {
      if (!current) return;
      const view = current, token = ++generation, section = view.section;
      const heading = element('h3', '', '相关角色');
      section.hidden = false;
      section.setAttribute('aria-busy', 'true');
      section.replaceChildren(heading, element('p', 'related-character-status', '正在读取…'));
      try {
        const characters = await store.get(view.placeId);
        if (token !== generation || current !== view) return;
        section.replaceChildren(heading);
        for (const character of characters) {
          const link = element('a', 'related-character-link', character.name);
          link.href = '/characters.html#' + encodeURIComponent(character.id);
          link.setAttribute('aria-label', '查看角色：' + character.name);
          section.append(link);
        }
        section.hidden = characters.length === 0;
      } catch (error) {
        if (token !== generation || current !== view) return;
        if (error.status === 401) { section.hidden = true; onUnauthorized(); return; }
        const retry = element('button', 'text-button', '重新读取');
        retry.type = 'button';
        retry.onclick = render;
        section.replaceChildren(heading, element('p', 'related-character-status', '角色读取失败。'), retry);
      } finally {
        if (token === generation && current === view) section.setAttribute('aria-busy', 'false');
      }
    }
    function close() { generation++; current = null; }
    return {
      open(placeId, container) {
        close();
        const section = element('section', 'related related-characters');
        section.setAttribute('aria-label', '相关角色');
        section.setAttribute('aria-live', 'polite');
        container.append(section);
        current = {placeId, section};
        return render();
      },
      refresh() { store.invalidate(); return render(); },
      close,
    };
  }

  return {relatedToPlace, createStore, createPanel};
});
