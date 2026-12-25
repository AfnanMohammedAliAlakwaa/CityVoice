(() => {
    "use strict";
    const panel = document.querySelector('[data-wh-tab]');
    const legacy = {quality: 'quality', rejections: 'quality', inventory: 'inventory', history: 'history', 'run-details': 'history'};
    const wanted = legacy[window.location.hash.slice(1)];
    if (panel && wanted && panel.dataset.whTab !== wanted && !new URL(window.location.href).searchParams.has('tab')) {
        const target = new URL(window.location.href);
        target.searchParams.set('tab', wanted);
        window.location.replace(target.href);
    }
    document.querySelectorAll("[data-wh-print]").forEach(button => {
        button.addEventListener("click", () => window.print());
    });
})();
