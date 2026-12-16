import { openAccount, accountReady, currentUser } from './account.js';

function revealCurrentNavigation(nav) {
  if (!(nav.scrollWidth > nav.clientWidth)) return;
  const current = nav.querySelector('[aria-current="page"]');
  if (!current) return;
  const menu = nav.getBoundingClientRect(), item = current.getBoundingClientRect();
  if (item.right > menu.right) nav.scrollLeft += item.right - menu.right;
  else if (item.left < menu.left) nav.scrollLeft -= menu.left - item.left;
}

export function syncAdminNavigation(user) {
  for (const nav of document.querySelectorAll('.app-nav')) {
    let replay = nav.querySelector('[data-replay-entry]');
    if (!replay) {
      replay = document.createElement('a'); replay.href = '/replay.html'; replay.dataset.replayEntry = '1'; replay.textContent = '复盘';
      nav.append(replay);
    }
    if (location.pathname === '/replay.html') replay.setAttribute('aria-current','page');
    let entry = nav.querySelector('[data-admin-entry]');
    if (user?.isAdmin === true) {
      if (!entry) {
        entry = document.createElement('a');
        entry.href = '/admin.html';
        entry.dataset.adminEntry = '1';
        entry.textContent = '管理员总控台';
        nav.append(entry);
      }
      if (location.pathname === '/admin.html') entry.setAttribute('aria-current', 'page');
    } else entry?.remove();
    revealCurrentNavigation(nav);
  }
}
window.addEventListener('accountchange', event => syncAdminNavigation(event.detail?.user));
accountReady.then(() => syncAdminNavigation(currentUser()));

const navigation = document.querySelector('.app-navigation');
if (navigation) {
  document.body.classList.remove('navigation-collapsed');
  const syncHeight = () => {
    document.body.style.setProperty('--app-navigation-height', `${navigation.getBoundingClientRect().height}px`);
    document.querySelectorAll('.app-nav').forEach(revealCurrentNavigation);
  };
  syncHeight();
  if (typeof ResizeObserver !== 'undefined') new ResizeObserver(syncHeight).observe(navigation);
  window.addEventListener('resize', syncHeight);
}

for (const button of document.querySelectorAll('[data-account-open]')) {
  button.addEventListener('click', () => openAccount());
}
