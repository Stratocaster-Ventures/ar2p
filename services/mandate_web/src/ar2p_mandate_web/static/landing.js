// Landing (/) behavior: the hero story (a QR assembles on the shopper's phone → CoDi request → Aprobar → Aprobado,
// with the Shopify order flipping to Pagado on the same beat), replays of the setup, webhook log and agent calls
// as they scroll into view, and Copiar. Progressive enhancement: without JS the page shows the finished states.
// CSP-safe: no inline handlers, no style attributes; this file only toggles classes and sets text.
document.addEventListener('DOMContentLoaded', () => {
'use strict';
const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
const wide = () => innerWidth > 1020;
// Runs cb(visible) as an element enters or leaves the viewport, so loops pause off screen.
const watch = (el, cb) => new IntersectionObserver(([e]) => cb(e.isIntersecting), { threshold: 0.2 }).observe(el);
const ease = (p) => (p < 0.5 ? 4 * p * p * p : 1 - Math.pow(-2 * p + 2, 3) / 2);

/* ---------- hero: phone + order, one clock ---------- */
const phone = document.getElementById('phone');
const st = document.getElementById('orderSt');
const cv = document.querySelector('.hero .field');
const Order = {
  pending(text) { st.classList.remove('ok'); st.textContent = text; },
  paid() { st.classList.add('ok'); st.textContent = st.dataset.paid; },
};

// QR on a canvas: squares gather into a QR-shaped block over the phone's screen, then sink into it.
// fly(done) runs done() when the squares land, or after a short beat when there is no QR (narrow screens).
const Field = { gather() {}, fly(done) { return setTimeout(done, 700); }, stop() {} };
if (cv && phone && !reduce) {
  const ctx = cv.getContext('2d');
  const Q = 21, MOD = 7, GATHER = 1.8, FLY = 0.9;
  const qr = []; // three finder squares, timing rows, random modules; it encodes nothing
  for (let y = 0; y < Q; y++) for (let x = 0; x < Q; x++) {
    const f = [[0, 0], [Q - 7, 0], [0, Q - 7]].find(([fx, fy]) => x >= fx && x < fx + 7 && y >= fy && y < fy + 7);
    let dark;
    if (f) dark = Math.max(Math.abs(x - f[0] - 3), Math.abs(y - f[1] - 3)) !== 2;
    else if ((x < 8 && y < 8) || (x > Q - 9 && y < 8) || (x < 8 && y > Q - 9)) dark = false;
    else if (x === 6 || y === 6) dark = (x + y) % 2 === 0;
    else dark = Math.random() < 0.48;
    if (dark) qr.push([x, y]);
  }
  let phase = 0, pt = 0, parts = [], target = { x: 0, y: 0 }, queued = null, raf = 0, prev = 0;
  const size = () => {
    const r = cv.getBoundingClientRect(), d = Math.min(devicePixelRatio || 1, 2);
    cv.width = r.width * d; cv.height = r.height * d; ctx.setTransform(d, 0, 0, d, 0, 0);
  };
  const draw = (ms) => {
    const dt = prev ? Math.min((ms - prev) / 1000, 0.1) : 0;
    prev = ms; pt += dt;
    ctx.clearRect(0, 0, cv.clientWidth, cv.clientHeight);
    if (phase === 1 && pt > GATHER) { phase = 2; pt = 0; }
    if (phase === 2 && ((queued && pt > 0.8) || pt > 5)) { phase = 3; pt = 0; } // never hold forever
    if (phase === 3 && pt > FLY) { phase = 0; parts = []; prev = 0; const q = queued; queued = null; if (q) q(); return; }
    for (const p of parts) {
      let x = p.tx, y = p.ty, s = MOD - 1, a = 0.9;
      if (phase === 1) {
        const k = ease(Math.min(Math.max((pt - p.d) / (GATHER - 0.5), 0), 1));
        x = p.sx + (p.tx - p.sx) * k; y = p.sy + (p.ty - p.sy) * k; s = 2 + (MOD - 3) * k; a = 0.3 + 0.6 * k;
      } else if (phase === 3) {
        const k = ease(Math.min(pt / FLY, 1));
        x = p.tx + (target.x - p.tx) * k; y = p.ty + (target.y - p.ty) * k; s = (MOD - 1) * (1 - k * 0.8); a = 0.9 * (1 - k);
      }
      ctx.fillStyle = `rgba(59,211,122,${a})`;
      ctx.fillRect(x, y, s, s);
    }
    raf = requestAnimationFrame(draw);
  };
  Field.gather = () => {
    if (!wide()) return;
    size();
    const a = phone.getBoundingClientRect(), c = cv.getBoundingClientRect(), n = Q * MOD;
    const px = a.left - c.left, py = a.top - c.top;
    const ox = px + (a.width - n) / 2, oy = py + a.height * 0.2;
    target = { x: px + a.width / 2, y: py + a.height * 0.3 };
    // squares start near the phone, so they never cross the copy
    parts = qr.map(([x, y]) => ({
      sx: px - 80 + Math.random() * (a.width + 160), sy: py + Math.random() * a.height,
      tx: ox + x * MOD, ty: oy + y * MOD, d: Math.random() * 0.5,
    }));
    phase = 1; pt = 0; prev = 0; cancelAnimationFrame(raf); raf = requestAnimationFrame(draw);
  };
  Field.fly = (done) => {
    if (phase === 1 || phase === 2) { queued = done; return 0; }
    return setTimeout(done, 700);
  };
  Field.stop = () => { cancelAnimationFrame(raf); phase = 0; parts = []; queued = null; ctx.clearRect(0, 0, cv.clientWidth, cv.clientHeight); };
  addEventListener('resize', size);
}

if (phone && st && !reduce) {
  let timers = [], on = false;
  const at = (ms, fn) => timers.push(setTimeout(fn, ms));
  const play = () => {
    phone.className = 'phone'; Order.pending('Pendiente');
    at(500, () => { if (wide()) phone.className = 'phone scan'; Field.gather(); }); // the QR takes the idle row's place
    at(2300, () => timers.push(Field.fly(() => {
      phone.className = 'phone req'; Order.pending('Esperando aprobación');
      at(1200, () => phone.classList.add('tap'));
      // approval: the phone and the order change on the same beat
      at(2100, () => { phone.className = 'phone done'; Order.paid(); });
      at(6000, () => on && play());
    })));
  };
  watch(phone, (v) => {
    if (v && !on) { on = true; play(); }
    else if (!v && on) {
      on = false; timers.forEach(clearTimeout); timers = []; Field.stop();
      phone.className = 'phone done'; Order.paid();
    }
  });
}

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
replay(document.getElementById('console'), '.deliv li', 650);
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
/* ---------- demo loop: plays muted only while on screen, never under reduced motion (poster + controls stay) ---------- */
const reel = document.getElementById('reel');
if (reel && !reduce) watch(reel, (on) => { if (on) reel.play().catch(() => {}); else reel.pause(); });
});

