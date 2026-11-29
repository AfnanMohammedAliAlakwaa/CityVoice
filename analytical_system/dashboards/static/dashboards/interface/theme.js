(() => {
  let appearance = 'auto';
  try {
    const stored = localStorage.getItem('cityvoice.analytics.appearance');
    if (['auto', 'dark', 'light'].includes(stored)) appearance = stored;
  } catch {
    // The browser preference still applies when storage is disabled.
  }
  document.documentElement.dataset.appearance = appearance;
})();
