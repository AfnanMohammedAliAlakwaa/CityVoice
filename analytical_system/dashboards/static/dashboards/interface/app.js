(() => {
  const root = document.documentElement;
  const appearance = document.querySelector('#appearance');
  const preferredColor = window.matchMedia('(prefers-color-scheme: dark)');

  appearance.value = root.dataset.appearance;
  appearance.addEventListener('change', () => {
    root.dataset.appearance = appearance.value;
    try {
      localStorage.setItem('cityvoice.analytics.appearance', appearance.value);
    } catch {
      // The selected theme remains active on this page.
    }
    drawTrend();
  });

  const period = document.querySelector('#id_period');
  if (period) {
    const syncDates = () => {
      for (const field of document.querySelectorAll('.custom-date')) {
        field.hidden = period.value !== 'custom' && !field.querySelector('.errorlist');
      }
    };
    period.addEventListener('change', syncDates);
    syncDates();
  }

  const canvas = document.querySelector('.trend-canvas');
  const payload = document.querySelector('#trend-series');
  const data = payload ? JSON.parse(payload.textContent) : [];
  function drawTrend() {
    if (!canvas || !data.length) return;
    const { width, height } = canvas.getBoundingClientRect();
    if (width < 100 || height < 80) return;
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.scale(ratio, ratio);
    const colors = getComputedStyle(root);
    const origin = 44;
    const usableWidth = width - origin - 38;
    const usableHeight = height - 58;
    const maxValue = Math.max(4, ...data.flatMap(row => row.slice(1)));
    const step = Math.ceil(maxValue / 4);
    const x = i => origin + 12 + usableWidth * i / Math.max(data.length - 1, 1);
    const y = value => 16 + usableHeight * (1 - value / (step * 4));
    ctx.font = '12px system-ui, sans-serif';
    ctx.direction = 'ltr';
    ctx.textBaseline = 'middle';
    for (let tick = 0; tick <= 4; tick++) {
      const value = tick * step;
      ctx.strokeStyle = colors.getPropertyValue('--line').trim();
      ctx.beginPath();
      ctx.moveTo(origin, y(value));
      ctx.lineTo(width - 15, y(value));
      ctx.stroke();
      ctx.fillStyle = colors.getPropertyValue('--muted').trim();
      ctx.textAlign = 'right';
      ctx.fillText(value, origin - 8, y(value), origin - 10);
    }
    for (const [column, token] of [[1, '--chart-one'], [2, '--chart-two']]) {
      const color = colors.getPropertyValue(token).trim();
      ctx.strokeStyle = color;
      ctx.fillStyle = color;
      ctx.lineWidth = 2.5;
      ctx.beginPath();
      data.forEach((row, i) => ctx[i === 0 ? 'moveTo' : 'lineTo'](x(i), y(row[column])));
      ctx.stroke();
      if (data.length <= 32) {
        data.forEach((row, i) => {
          ctx.beginPath();
          ctx.arc(x(i), y(row[column]), 3, 0, Math.PI * 2);
          ctx.fill();
        });
      }
    }
    ctx.fillStyle = colors.getPropertyValue('--muted').trim();
    ctx.textAlign = 'center';
    const gap = Math.max(1, Math.ceil(data.length / Math.max(2, Math.floor(usableWidth / 100))));
    data.forEach((row, i) => {
      if (i % gap === 0) ctx.fillText(row[0], x(i), height - 19);
    });
  }

  if (canvas) {
    new ResizeObserver(drawTrend).observe(canvas);
    preferredColor.addEventListener('change', drawTrend);
    drawTrend();
  }
})();
