// Background for the /m/* pages: the landing's footer mosaic (static/landing.js) as a quiet full-viewport field.
// Dim squares twinkle in the gutters; on wide screens a QR-like block (finder squares + seeded modules, encodes
// nothing) assembles in the right gutter and a green ripple runs out from it every few seconds. The field fades to
// near nothing over the content column and toward the bottom, so text keeps its contrast.
// Lean: one canvas, lit cells precomputed per layout, ≤ 30 fps, paused while the tab is hidden; reduced motion
// draws one still frame. CSP-safe: no inline styles; without JS the canvas stays empty.
(function () {
  'use strict';
  const cv = document.querySelector('.qrfield');
  const main = document.querySelector('.main');
  const top = document.querySelector('.top');
  if (!cv || !main || !cv.getContext) return;
  const ctx = cv.getContext('2d');
  const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const N = 21, G = 14, RIPPLE = 6; // QR modules, grid cell (px, the landing's footer cell), seconds between ripples
  const ease = (p) => (p < 0.5 ? 4 * p * p * p : 1 - Math.pow(-2 * p + 2, 3) / 2);
  let seed = 7; const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
  const finder = (x, y) => [[0, 0], [N - 7, 0], [0, N - 7]].find(([fx, fy]) => x >= fx && x < fx + 7 && y >= fy && y < fy + 7);
  const mods = [];
  for (let y = 0; y < N; y++) for (let x = 0; x < N; x++) {
    const f = finder(x, y);
    if (f) { if (Math.max(Math.abs(x - f[0] - 3), Math.abs(y - f[1] - 3)) !== 2) mods.push([x, y, 1]); }
    else if (!finder(x - 1, y) && !finder(x, y - 1) && !finder(x + 1, y) && !finder(x, y + 1) && rnd() < 0.46) mods.push([x, y, 0]);
  }

  let W = 0, H = 0, cells = [], qr = null, tiles = [], start = null, last = 0, raf = 0;
  const layout = () => {
    const dpr = Math.min(devicePixelRatio || 1, 2);
    W = innerWidth; H = innerHeight;
    cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const m = main.getBoundingClientRect(), mid = (m.left + m.right) / 2, half = m.width / 2;
    // QR in the right gutter when it fits at a legible cell size; otherwise only the field
    const gutter = W - m.right, g = Math.min(G, Math.floor((gutter - 64) / N));
    qr = g >= 8 ? { g, x: m.right + (gutter - g * N) / 2, y: 132 } : null;
    const t = top ? top.getBoundingClientRect() : null; // keep the header note clear too
    const cx = qr ? qr.x + (g * N) / 2 : W / 2, cy = qr ? qr.y + (g * N) / 2 : 0;
    seed = 11; cells = [];
    for (let j = 0; j * G < H; j++) for (let i = 0; i * G < W; i++) {
      const px = i * G, py = j * G;
      if (qr && px + G > qr.x && px < qr.x + g * N && py + G > qr.y && py < qr.y + g * N) continue; // under the QR
      const h = Math.abs(Math.sin(i * 12.9898 + j * 78.233) * 43758.5453 % 1);
      const col = Math.min(1, Math.max(0, (Math.abs(px + G / 2 - mid) - half + 24) / 96)); // 0 over the column
      const down = Math.max(0, 1 - py / (H * 0.85)) ** 1.4; // a hero-area field, gone by the bottom
      const near = Math.max(0, 1 - Math.hypot(px - cx, py - cy) / (W * 0.6));
      const head = t && py < t.bottom + 8 && px + G > t.left - 24 && px < t.right + 24 ? 0.12 : 1;
      const k = (0.12 + 0.88 * col) * down * head;
      if (k < 0.04 || h < 0.86 - 0.18 * near * k) continue;
      cells.push({ px, py, h, k, near, d: Math.hypot(px - cx, py - cy) });
    }
    tiles = qr ? mods.map(([x, y, f], i) => ({ x, y, f, sx: qr.x + (rnd() - 0.5) * 700, sy: qr.y + (rnd() - 0.3) * 400, d: (i % 37) / 37 })) : [];
  };

  const draw = (t) => {
    ctx.clearRect(0, 0, W, H);
    const wave = reduce || t < 1.8 ? -1 : ((t - 1.8) % RIPPLE) * 420;
    for (const c of cells) {
      const tw = reduce ? 0.5 : Math.max(0, Math.sin(t * 1.1 + c.h * 40));
      const ring = wave < 0 ? 0 : Math.max(0, 1 - Math.abs(c.d - wave) / 60) * Math.max(0.2, c.near) * c.k;
      ctx.fillStyle = ring > 0.05
        ? `rgba(59,211,122,${(0.04 + 0.2 * ring).toFixed(3)})`
        : `rgba(244,244,245,${((0.025 + 0.045 * tw) * c.k).toFixed(3)})`;
      ctx.fillRect(c.px + 2, c.py + 2, G - 4, G - 4);
    }
    if (!qr) return;
    const k = reduce ? 1 : Math.min(1, t / 1.6), g = qr.g;
    for (const p of tiles) {
      const e = ease(Math.min(1, Math.max(0, (k - p.d * 0.35) / 0.65)));
      const x = p.sx + (qr.x + p.x * g - p.sx) * e, y = p.sy + (qr.y + p.y * g - p.sy) * e;
      ctx.fillStyle = p.f ? `rgba(59,211,122,${(0.2 * e).toFixed(3)})` : `rgba(244,244,245,${(0.09 * e).toFixed(3)})`;
      ctx.fillRect(x + 1, y + 1, g - 2, g - 2);
    }
  };

  const loop = (now) => {
    raf = requestAnimationFrame(loop);
    if (now - last < 33) return; // ~30 fps is plenty for a background
    last = now; if (start === null) start = now;
    draw((now - start) / 1000);
  };
  const run = () => { cancelAnimationFrame(raf); if (!reduce && !document.hidden) raf = requestAnimationFrame(loop); };
  let pending = 0;
  addEventListener('resize', () => {
    cancelAnimationFrame(pending);
    pending = requestAnimationFrame(() => { layout(); draw(reduce ? 99 : start === null ? 0 : (performance.now() - start) / 1000); });
  });
  layout(); draw(reduce ? 99 : 0);
  if (!reduce) {
    document.addEventListener('visibilitychange', run);
    run();
  }
})();
