(function () {
  'use strict';
  const key = 'workbench-desktop-theme';
  let theme = 'light';
  const requested = new URLSearchParams(location.search).get('theme');
  if (requested === 'dark' || requested === 'light') theme = requested;
  else {
    try {
      if (localStorage.getItem(key) === 'dark') theme = 'dark';
    } catch (error) { /* local file mode can disable storage */ }
  }
  document.documentElement.setAttribute('data-theme', theme);
  document.addEventListener('DOMContentLoaded', () => {
    const button = document.getElementById('theme-toggle');
    if (!button) return;
    function sync() {
      button.setAttribute('aria-pressed', String(theme === 'dark'));
      button.textContent = theme === 'dark' ? 'Светлая тема' : 'Тёмная тема';
    }
    sync();
    button.addEventListener('click', () => {
      theme = theme === 'dark' ? 'light' : 'dark';
      document.documentElement.setAttribute('data-theme', theme);
      try { localStorage.setItem(key, theme); } catch (error) { /* local file mode */ }
      sync();
    });
    // file:// storage semantics vary; explicit local navigation carries the chosen theme.
    for (const id of ['review-mode', 'demo-mode']) {
      const link = document.getElementById(id);
      if (link) link.addEventListener('click', () => {
        const target = new URL(link.href, location.href);
        target.searchParams.set('theme', theme);
        link.href = target.href;
      });
    }
  });
}());
