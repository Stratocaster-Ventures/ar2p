// Landing (/) behavior: the hero clip yields to its paid still under reduced motion, replays of the setup and agent
// calls as they scroll into view, Copiar, and the footer mosaic. Progressive enhancement: without JS the page shows the finished states.
// CSP-safe: no inline handlers, no style attributes; this file only toggles classes and sets text.
document.addEventListener('DOMContentLoaded', () => {
'use strict';
const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
// Runs cb(visible) as an element enters or leaves the viewport, so loops pause off screen.
const watch = (el, cb) => new IntersectionObserver(([e]) => cb(e.isIntersecting), { threshold: 0.2 }).observe(el);
const ease = (p) => (p < 0.5 ? 4 * p * p * p : 1 - Math.pow(-2 * p + 2, 3) / 2);

/* ---------- hero clip: the CSS swaps in the paid still under reduced motion; stop the hidden loop too ---------- */
const clip = document.querySelector('.clip video');
if (clip && reduce) clip.pause();

/* ---------- replays: rows appear one by one when the panel scrolls into view ---------- */
const replay = (box, sel, gap) => {
  const rows = box ? [...box.querySelectorAll(sel)] : [];
  if (!rows.length || reduce) return;
  let timers = [];
  watch(box, (v) => {
    timers.forEach(clearTimeout); timers = [];
    if (!v) { rows.forEach((r) => r.classList.remove('wait')); return; }
    rows.forEach((r) => r.classList.add('wait'));
    rows.forEach((r, k) => timers.push(setTimeout(() => {
      r.classList.remove('wait'); r.classList.add('flash');
      timers.push(setTimeout(() => r.classList.remove('flash'), 700));
    }, 400 + k * gap)));
  });
};
replay(document.querySelector('.setup'), '.cfg li', 600);
replay(document.getElementById('agent'), '.calls li', 600);

/* ---------- copy MCP URL (the URL stays selectable text without JS) ---------- */
const copy = document.getElementById('copy');
if (copy && navigator.clipboard) {
  copy.hidden = false;
  copy.addEventListener('click', async () => {
    const label = copy.querySelector('span');
    try { await navigator.clipboard.writeText(copy.dataset.copy); label.textContent = 'Copiado'; }
    catch { getSelection().selectAllChildren(document.getElementById('mcpUrl')); label.textContent = 'Selecciona y copia'; }
    setTimeout(() => { label.textContent = 'Copiar'; }, 1800);
  });
}
/* ---------- footer mosaic: dim squares across the footer; on screen, the ones over .foot-qr fly into a QR-like
   block (finder squares + seeded modules, no timing or format bits, so it encodes nothing) and a green ripple
   runs out from it now and then. Reduced motion: the finished block, drawn once. ---------- */
const mosaic = document.querySelector('.foot .mosaic');
const slot = document.querySelector('.foot-qr');
if (mosaic && slot) {
  const ctx = mosaic.getContext('2d');
  const N = 21;
  let seed = 7; const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
  const finder = (x, y) => [[0, 0], [N - 7, 0], [0, N - 7]].find(([fx, fy]) => x >= fx && x < fx + 7 && y >= fy && y < fy + 7);
  const on = [];
  for (let y = 0; y < N; y++) for (let x = 0; x < N; x++) {
    const f = finder(x, y);
    if (f) { const dx = x - f[0], dy = y - f[1]; if (Math.max(Math.abs(dx - 3), Math.abs(dy - 3)) !== 2) on.push([x, y]); }
    else if (!finder(x - 1, y) && !finder(x, y - 1) && !finder(x + 1, y) && !finder(x, y + 1) && rnd() < 0.46) on.push([x, y]);
  }
  let W, H, cell, q, tiles, start = null, raf = 0, visible = false;
  const layout = () => {
    const close = document.querySelector('.close'), rise = close ? close.offsetHeight : 0;
    mosaic.style.top = `${-rise}px`; mosaic.style.height = `${mosaic.parentElement.offsetHeight + rise}px`;
    const dpr = Math.min(devicePixelRatio || 1, 2), r = mosaic.getBoundingClientRect(), s = slot.getBoundingClientRect();
    W = r.width; H = r.height; mosaic.width = W * dpr; mosaic.height = H * dpr; ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    cell = s.width / N; q = { x: s.left - r.left, y: s.top - r.top };
    tiles = on.map(([x, y], i) => ({ x, y, sx: q.x + (rnd() - 0.5) * 900, sy: q.y + (rnd() - 0.3) * 500, d: (i % 37) / 37 }));
  };
  const draw = (t) => {
    ctx.clearRect(0, 0, W, H);
    const g = cell, cols = Math.ceil(W / g), rows = Math.ceil(H / g), cx = q.x + g * N / 2, cy = q.y + g * N / 2;
    const wave = ((t - 2.4) % 5) * 520; // ripple radius in px, every 5 s once the block has landed
    for (let j = 0; j < rows; j++) for (let i = 0; i < cols; i++) {
      const h = Math.sin(i * 12.9898 + j * 78.233) * 43758.5453 % 1;
      const px = i * g, py = j * g, dist = Math.hypot(px - cx, py - cy);
      const near = Math.max(0, 1 - dist / (W * 0.55)); // the field thins out away from the QR, so text stays clean
      const fade = Math.min(1, Math.max(0, py / (H * 0.6))) ** 1.6; // transparent at the top, full by the footer
      if (Math.abs(h) < 0.9 - 0.25 * near * fade) continue;
      const twinkle = (0.03 + 0.05 * Math.max(0, Math.sin(t * 1.3 + h * 40))) * (0.3 + near) * fade;
      const ring = t > 2.4 ? Math.max(0, 1 - Math.abs(dist - wave) / 70) * near * fade : 0;
      ctx.fillStyle = ring > 0.05 ? `rgba(59,211,122,${0.06 + 0.4 * ring})` : `rgba(244,244,245,${twinkle})`;
      ctx.fillRect(px + 2, py + 2, g - 4, g - 4);
    }
    const k = Math.min(1, t / 1.6);
    for (const p of tiles) {
      const e = ease(Math.min(1, Math.max(0, (k - p.d * 0.35) / 0.65)));
      const x = p.sx + (q.x + p.x * g - p.sx) * e, y = p.sy + (q.y + p.y * g - p.sy) * e;
      ctx.fillStyle = `rgba(244,244,245,${0.9 * e})`;
      ctx.fillRect(x + 1, y + 1, g - 2, g - 2);
    }
  };
  const loop = (now) => { if (start === null) start = now; draw((now - start) / 1000); if (visible) raf = requestAnimationFrame(loop); };
  layout();
  addEventListener('resize', () => { layout(); if (reduce || !visible) draw(reduce ? 99 : 0); });
  if (reduce) draw(99);
  else { draw(0); watch(mosaic, (v) => { visible = v; if (v) raf = requestAnimationFrame(loop); else cancelAnimationFrame(raf); }); }
}
});

