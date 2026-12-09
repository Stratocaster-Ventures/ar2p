// Landing (/) behavior: isometric illustrations, the hero carousel, scroll reveals, the order-row demo and Copiar.
// Progressive enhancement: the page reads without JS. CSP-safe: no inline handlers, no style attributes in markup
// (the carousel sets CSSOM properties, which style-src 'self' allows).
document.documentElement.classList.add('js');
document.addEventListener('DOMContentLoaded', () => {
'use strict';
/* ---------- isometric hairline illustrations ---------- */
const C30 = 0.866;
function iso(S, ox, oy){
  const P = (x,y,z) => [ox + (x - y) * C30 * S, oy + (x + y) * 0.5 * S - z * S];
  const pts = a => a.map(p => P(...p).map(n => n.toFixed(1)).join(',')).join(' ');
  const poly = (a, fill, stroke, extra='') => `<polygon points="${pts(a)}" fill="${fill}" stroke="${stroke}" ${extra}/>`;
  const line = (a, stroke, extra='') => `<polyline points="${pts(a)}" fill="none" stroke="${stroke}" ${extra}/>`;
  const box = (x,y,z,w,d,h,[top,left,right], s) =>
      poly([[x,y+d,z],[x+w,y+d,z],[x+w,y+d,z+h],[x,y+d,z+h]], left, s)
    + poly([[x+w,y,z],[x+w,y+d,z],[x+w,y+d,z+h],[x+w,y,z+h]], right, s)
    + poly([[x,y,z+h],[x+w,y,z+h],[x+w,y+d,z+h],[x,y+d,z+h]], top, s);
  // circle in a plane: 'z' floor/top, 'x' right-facing wall, 'y' left-facing wall
  const ring = (plane, cx, cy, cz, r, a0=0, a1=Math.PI*2, n=56) => Array.from({length:n+1}, (_, k) => {
    const t = a0 + (a1 - a0) * k / n, c = Math.cos(t) * r, s = Math.sin(t) * r;
    return plane === 'z' ? [cx + c, cy + s, cz] : plane === 'x' ? [cx, cy - c, cz + s] : [cx + c, cy, cz + s];
  });
  return {P, pts, poly, line, box, ring};
}
const SW = 'stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round"';
const svg = (body, vb='0 0 320 172') => `<svg viewBox="${vb}" aria-hidden="true"><g ${SW}>${body}</g></svg>`;
const INK = '#111', B = '#1f45d6', PAPER3 = ['#FFFFFF', '#F1ECE3', '#E6E0D4'];

function artGift(){
  const {poly, box, ring} = iso(17, 160, 76);
  let s = poly(ring('z', 0, 0, 0, 4.1), 'none', B, 'stroke-dasharray="2 5"');
  s += poly(ring('z', 0, 0, 0, 3.1), '#EEE9E0', 'none');
  s += box(-2, -2, 0, 4, 4, 2.5, PAPER3, INK);
  s += box(-2.25, -2.25, 2.5, 4.5, 4.5, 0.65, PAPER3, INK);
  const b = 0.32;
  s += poly([[-2.25,-b,3.15],[2.25,-b,3.15],[2.25,b,3.15],[-2.25,b,3.15]], B, INK);
  s += poly([[-b,-2.25,3.15],[b,-2.25,3.15],[b,2.25,3.15],[-b,2.25,3.15]], B, INK);
  s += poly([[2,-b,0],[2,b,0],[2,b,2.5],[2,-b,2.5]], B, INK);
  s += poly([[2.25,-b,2.5],[2.25,b,2.5],[2.25,b,3.15],[2.25,-b,3.15]], B, INK);
  s += poly([[-b,2,0],[b,2,0],[b,2,2.5],[-b,2,2.5]], B, INK);
  s += poly([[-b,2.25,2.5],[b,2.25,2.5],[b,2.25,3.15],[-b,2.25,3.15]], B, INK);
  s += poly(ring('y', -0.75, 0, 3.75, 0.62), '#FFFFFF', INK);
  s += poly(ring('x', 0, -0.75, 3.75, 0.62), '#FFFFFF', INK);
  s += poly(ring('z', 0, 0, 3.17, 0.38), B, INK);
  return svg(s);
}

function shieldPts(y){
  const out = [];
  for (let k = 0; k <= 12; k++){ const t = k/12; out.push([-1.5, y, 3.9 - 1.5*t]); }
  for (let k = 0; k <= 16; k++){ const t = k/16; out.push([-1.5 + 1.5*t, y, 2.4 - 1.6*Math.sin(t*Math.PI/2)]); }
  for (let k = 0; k <= 16; k++){ const t = k/16; out.push([1.5*t, y, 0.8 + 1.6*(1-Math.cos(t*Math.PI/2))]); }
  out.push([1.5, y, 3.9]);
  for (let k = 0; k <= 12; k++){ const t = k/12; out.push([1.5 - 3*t, y, 3.9 + 0.45*Math.sin(t*Math.PI)]); }
  return out;
}
const BLUE_PAL = {s:'#F7F5F0', plate:['#2b55e6','#1838b0','#1a3cbc'], track:'rgba(247,245,240,.35)', fill:'#F7F5F0', tick:'rgba(247,245,240,.55)', back:'#16309a', front:'#2b55e6', check:'#F7F5F0'};
function artMandate(p = BLUE_PAL, S = 17, vb){
  const {poly, line, box, ring} = iso(S, 160, 70);
  let s = box(-3.2, -3.2, 0, 6.4, 6.4, 0.45, p.plate, p.s);
  s += line(ring('z', 0, 0, 0.45, 2.6), p.track);
  s += line(ring('z', 0, 0, 0.45, 2.6, Math.PI * .5, Math.PI * .5 + Math.PI * 2 * .65), p.fill, 'stroke-width="4"');
  for (let k = 0; k < 20; k++){ const t = Math.PI * .5 + Math.PI * 2 * k / 20; s += line([[Math.cos(t)*2.95, Math.sin(t)*2.95, .45],[Math.cos(t)*3.15, Math.sin(t)*3.15, .45]], p.tick); }
  s += poly(shieldPts(-0.35), p.back, p.s);
  s += poly(shieldPts(0), p.front, p.s);
  s += line([[-0.7, 0, 2.5],[-0.15, 0, 1.95],[0.8, 0, 3.1]], p.check, 'stroke-width="2.2"');
  return svg(s, vb);
}
const shieldPaper = () => artMandate({s:INK, plate:PAPER3, track:'#D5CEC1', fill:B, tick:'#BDB6A8', back:'#E6E0D4', front:'#FFFFFF', check:B}, 19, '0 -28 320 214');

function artPhone(){
  const {poly, line, box, ring} = iso(17, 150, 78);
  let s = poly(ring('z', 0.2, 0, 0, 2.7), '#EEE9E0', 'none');
  s += box(-0.3, -1.25, 0, 0.32, 2.5, 4.7, ['#E6E0D4', '#DDD6C8', '#FFFFFF'], INK);
  s += poly([[0.02,-1.02,0.55],[0.02,1.02,0.55],[0.02,1.02,4.2],[0.02,-1.02,4.2]], '#F4F1EA', INK);
  s += line([[0.02,-0.25,4.42],[0.02,0.25,4.42]], INK);
  s += poly([[0.02,-0.8,0.85],[0.02,0.8,0.85],[0.02,0.8,1.35],[0.02,-0.8,1.35]], INK, INK);
  s += line([[0.02,-0.8,1.85],[0.02,0.4,1.85]], '#BDB6A8');
  s += line([[0.02,-0.8,2.15],[0.02,0.7,2.15]], '#BDB6A8');
  const x = 1.25;
  s += line([[0.02, -0.9, 3.0],[x, -0.9, 3.0]], B, 'stroke-dasharray="2 3"');
  s += poly([[x,-1.55,2.75],[x,1.0,2.75],[x,1.0,3.85],[x,-1.55,3.85]], B, INK);
  s += poly(ring('x', x, 0.55, 3.3, 0.26), '#FFFFFF', 'none');
  s += line([[x,-1.25,3.5],[x,0.05,3.5]], '#FFFFFF');
  s += line([[x,-1.25,3.15],[x,-0.35,3.15]], 'rgba(255,255,255,.6)');
  return svg(s);
}

function artPaid(){
  const G = '#2E7D4F';
  const {poly, line, box, ring} = iso(17, 152, 82);
  let s = poly(ring('z', 0, 0, 0, 3.4), '#EEE9E0', 'none');
  s += box(-2.1, -1.7, 0, 4.2, 3.4, 2.5, ['#F6F1E7', '#EBE4D6', '#DED6C5'], INK);
  s += poly([[-2.1,-0.3,2.5],[2.1,-0.3,2.5],[2.1,0.3,2.5],[-2.1,0.3,2.5]], '#D8CFBC', INK);
  s += poly([[2.1,-0.3,2.5],[2.1,0.3,2.5],[2.1,0.3,1.8],[2.1,-0.3,1.8]], '#D8CFBC', INK);
  s += poly([[-1.5,1.7,0.5],[0.2,1.7,0.5],[0.2,1.7,1.6],[-1.5,1.7,1.6]], '#FFFFFF', INK);
  s += line([[-1.25,1.7,1.3],[-0.1,1.7,1.3]], INK);
  s += line([[-1.25,1.7,0.95],[-0.5,1.7,0.95]], '#BDB6A8');
  s += line([[1.2, -0.6, 2.5],[1.2, -0.6, 3.15]], G, 'stroke-dasharray="2 3"');
  s += poly(ring('x', 1.2, -0.6, 4.15, 1.0), G, INK);
  s += line([[1.2, 0.0, 4.1],[1.2, -0.45, 3.7],[1.2, -1.2, 4.55]], '#FFFFFF', 'stroke-width="2.4"');
  return svg(s);
}

function artBlocked(){
  const W = '#F3F0EA', R = '#b4531a';
  const {poly, line, box} = iso(17, 168, 74);
  let s = box(-3.2, -3.0, 0, 6.4, 6.0, 0.25, ['#202026', '#0c0c0e', '#141418'], '#3a3a42');
  s += box(-2.6, -2.55, 0.25, 5.2, 0.45, 2.7, ['#c9642a', R, '#97430f'], W);
  for (let k = 0; k < 6; k++){ const x0 = -2.4 + k*0.9; s += line([[x0, -2.1, 1.0],[x0+0.6, -2.1, 2.6]], 'rgba(243,240,234,.55)'); }
  s += line([[-0.45,-2.1,1.1],[0.45,-2.1,2.2]], W, 'stroke-width="2.4"');
  s += line([[0.45,-2.1,1.1],[-0.45,-2.1,2.2]], W, 'stroke-width="2.4"');
  const arrow = z => [[-0.45,2.8,z],[0.45,2.8,z],[0.45,-0.6,z],[1.1,-0.6,z],[0,-1.75,z],[-1.1,-0.6,z],[-0.45,-0.6,z]];
  s += poly(arrow(0.25), '#0c0c0e', W);
  s += poly(arrow(0.6), W, '#111');
  return svg(s);
}

function artAgent(){
  const {poly, line, box, ring} = iso(19, 160, 92);
  let s = poly(ring('z', 0, 0.3, 0, 3.6), '#EEE9E0', 'none');
  s += box(-2.8, -1.6, 0, 5.6, 3.6, 0.3, PAPER3, INK);
  for (let r = 0; r < 3; r++) s += line([[-2.3, -0.9 + r*0.75, 0.3],[1.6, -0.9 + r*0.75, 0.3]], '#C9C2B4');
  s += poly([[-0.9,1.25,0.3],[0.9,1.25,0.3],[0.9,1.7,0.3],[-0.9,1.7,0.3]], '#F1ECE3', INK);
  s += box(-2.8, -1.85, 0.3, 5.6, 0.25, 3.6, ['#E6E0D4', '#FFFFFF', '#DDD6C8'], INK);
  const y = -1.6;
  s += poly([[-2.5,y,0.65],[2.5,y,0.65],[2.5,y,3.6],[-2.5,y,3.6]], '#F7F4EE', INK);
  s += poly([[-2.2,y,2.75],[0.3,y,2.75],[0.3,y,3.3],[-2.2,y,3.3]], '#FFFFFF', INK);
  s += poly([[-0.4,y,1.75],[2.2,y,1.75],[2.2,y,2.45],[-0.4,y,2.45]], B, INK);
  s += line([[-0.1,y,2.12],[1.5,y,2.12]], '#FFFFFF');
  s += line([[-2.2,y,1.15],[-1.0,y,1.15]], INK, 'stroke-width="2.4"');
  s += poly([[-0.8,y,0.95],[-0.55,y,0.95],[-0.55,y,1.35],[-0.8,y,1.35]], B, 'none');
  const x = 3.4;
  s += line([[2.8,-0.6,2.1],[x,-0.6,2.1]], B, 'stroke-dasharray="2 3"');
  s += poly([[x,-1.2,1.6],[x,0.4,1.6],[x,0.4,2.6],[x,-1.2,2.6]], '#FFFFFF', INK);
  s += line([[x,-0.9,2.25],[x,0.1,2.25]], INK);
  s += line([[x,-0.9,1.95],[x,-0.3,1.95]], B);
  return svg(s, '0 -34 320 224');
}

function artBank(){
  const {poly, line, box, ring} = iso(19, 160, 100);
  let s = poly(ring('z', 0, 0.2, 0, 3.6), '#EEE9E0', 'none');
  s += box(-3, -2.4, 0, 6, 4.8, 0.35, PAPER3, INK);
  s += box(-2.4, -1.9, 0.35, 4.8, 2.6, 2.3, PAPER3, INK);
  for (const x of [-2.15, -0.95, 0.25, 1.45]) s += box(x, 1.45, 0.35, 0.5, 0.5, 2.3, PAPER3, INK);
  s += box(-2.9, -2.2, 2.65, 5.8, 4.4, 0.4, PAPER3, INK);
  s += poly([[-2.9,2.2,3.05],[2.9,2.2,3.05],[0,2.2,4.15]], '#FFFFFF', INK);
  s += poly([[0,-2.2,4.15],[0,2.2,4.15],[2.9,2.2,3.05],[2.9,-2.2,3.05]], '#E6E0D4', INK);
  s += poly(ring('y', 0, 2.2, 3.45, 0.32), B, INK);
  const x = 3.9;
  s += line([[x, -1.2, 3.2],[x, -1.2, 4.2]], B, 'stroke-dasharray="2 3"');
  s += poly([[x,-2.4,4.2],[x,0.0,4.2],[x,0.0,5.15],[x,-2.4,5.15]], B, INK);
  s += line([[x,-2.1,4.8],[x,-0.9,4.8]], '#FFFFFF');
  s += line([[x,-0.65,4.5],[x,-0.45,4.35],[x,-0.15,4.85]], '#FFFFFF', 'stroke-width="1.8"');
  return svg(s, '0 -40 320 236');
}

const ART = {gift: artGift, mandate: () => artMandate(), phone: artPhone, paid: artPaid, blocked: artBlocked,
  agent: artAgent, shield: shieldPaper, bank: artBank};
document.querySelectorAll('[data-art]').forEach(el => { el.innerHTML = ART[el.dataset.art](); });

/* ---------- carousel (cards are server-rendered in home.html) ---------- */
const ring = document.getElementById('ring');
const cards = [...ring.children];
const labels = cards.map(c => c.querySelector('.hd span:nth-child(2)').textContent);
const N = cards.length;
const pad = n => String(n).padStart(2,'0');

/* progress UI: hero column on desktop, under the deck on mobile */
const mq = matchMedia('(max-width:820px)');
const progHost = () => document.querySelector(mq.matches ? '.mprog' : '.dprog');
progHost().append(document.getElementById('progTpl').content.cloneNode(true));
mq.addEventListener('change', () => { const host = progHost(), other = document.querySelector(mq.matches ? '.dprog' : '.mprog'); while (other.firstChild) host.append(other.firstChild); });
const dots = document.getElementById('dots');
dots.innerHTML = labels.map((l, i) => `<button type="button" role="tab" aria-label="${pad(i+1)} ${l}"></button>`).join('');

const params = new URLSearchParams(location.search);
const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
const fixed = params.has('step') ? Math.min(N, Math.max(1, +params.get('step') || 1)) - 1 : null; // ?step=N freezes on card N
let target = fixed ?? (reduce ? 2 : 0), pos = target;
const auto = fixed === null && !reduce;
if (!auto) document.documentElement.classList.add('no-intro');

const HOLD = 3600;
let held = 0, paused = false, focused = false, dragging = false, last = performance.now();
const wrap = d => { d = ((d % N) + N) % N; return d >= 3.5 ? d - N : d; }; // [-1.5, 3.5)
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));

function place(d){
  if (mq.matches){ // stacked deck
    const f = Math.max(0, d);
    const x = d < 0 ? d * 360 : f * 16, y = d < 0 ? Math.abs(d) * 30 : -f * 22, z = d < 0 ? 40 : -f * 70;
    const op = d < 0 ? clamp(1 + d * 1.4, 0, 1) : clamp(3.2 - f, 0, 1);
    return [`translate3d(${x}px,${y}px,${z}px) rotateZ(${d < 0 ? d * 14 : 0}deg)`, op];
  }
  if (d < 0) return [`translate3d(${d * 300}px,${d * -40}px,${-d * 120}px) rotateY(${-d * 30 - 4}deg)`, clamp(1 + d * 1.6, 0, 1)];
  const x = d * 232 - d * d * 14, y = -d * 26, z = -d * 210, ry = -6 - Math.min(d, 1) * 22 - Math.max(0, d - 1) * 4;
  return [`translate3d(${x}px,${y}px,${z}px) rotateY(${ry}deg)`, clamp(3.4 - d, 0, 1)];
}

// intro: cards are dealt in from the back, staggered (JS so .face keeps preserve-3d)
const t0 = performance.now();
const easeOut = t => 1 - Math.pow(1 - t, 3);
const intro = i => auto ? easeOut(clamp((performance.now() - t0 - 150 - i * 110) / 1000, 0, 1)) : 1;
const curEl = document.getElementById('cur'), momEl = document.getElementById('moment'), timerEl = document.getElementById('timer');
function render(){
  const k = ((Math.round(pos) % N) + N) % N;
  cards.forEach((c, i) => {
    const d = wrap(i - pos), [t, op] = place(d), e = intro(i), r = 1 - e;
    c.style.transform = (r ? `translate3d(${r * 260}px,${r * 40}px,${-r * 420}px) rotateY(${-r * 28}deg) ` : '') + t;
    c.style.opacity = op * e;
    c.style.zIndex = Math.round(100 - Math.abs(d) * 10);
    c.style.pointerEvents = op < .2 ? 'none' : '';
    c.classList.toggle('on', i === k);
    c.setAttribute('aria-hidden', i === k ? 'false' : 'true');
  });
  // Write only on change: render() runs every frame, and rewriting the text would re-announce it.
  if (curEl.textContent !== pad(k + 1)) { curEl.textContent = pad(k + 1); momEl.textContent = labels[k]; }
  [...dots.children].forEach((b, i) => b.setAttribute('aria-current', i === k));
  timerEl.style.transform = `scaleX(${auto ? held / HOLD : 1})`;
}
function go(n){ target = n; held = 0; if (reduce) pos = target; }
const goIndex = i => { const cur = ((Math.round(target) % N) + N) % N; let d = i - cur; if (d > N/2) d -= N; if (d < -N/2) d += N; go(Math.round(target) + d); };

const stage = document.getElementById('stage');
let inView = true;
new IntersectionObserver(([e]) => { inView = e.isIntersecting; }).observe(stage);
function tick(now){
  const dt = Math.min(64, now - last); last = now;
  if (!dragging){
    pos += (target - pos) * (1 - Math.exp(-dt / 140));
    if (Math.abs(target - pos) < 0.0005) pos = target;
  }
  if (auto && !paused && !focused && !dragging && inView && document.visibilityState === 'visible'){
    held += dt;
    if (held >= HOLD) go(target + 1);
  }
  render();
  requestAnimationFrame(tick);
}
render();
if (!reduce) requestAnimationFrame(tick);
const redraw = () => { if (reduce) render(); };

/* ---------- carousel input ---------- */
document.getElementById('prev').addEventListener('click', () => { go(Math.round(target) - 1); redraw(); });
document.getElementById('next').addEventListener('click', () => { go(Math.round(target) + 1); redraw(); });
dots.addEventListener('click', e => { const b = e.target.closest('button'); if (b){ goIndex([...dots.children].indexOf(b)); redraw(); } });
// arrow keys only while the carousel has focus, so they still scroll the page elsewhere
stage.addEventListener('keydown', e => {
  if (e.key === 'ArrowRight'){ go(Math.round(target) + 1); redraw(); e.preventDefault(); }
  if (e.key === 'ArrowLeft'){ go(Math.round(target) - 1); redraw(); e.preventDefault(); }
});
// auto-advance pauses while a keyboard or screen-reader user is in the carousel or its controls
const hero = document.querySelector('.hero');
hero.addEventListener('focusin', e => { focused = !!e.target.closest('.stage,.prog'); });
hero.addEventListener('focusout', () => { focused = false; });
stage.addEventListener('pointerenter', e => { if (e.pointerType === 'mouse') paused = true; });
stage.addEventListener('pointerleave', () => { paused = false; });

let sx = 0, sp = 0, moved = 0, vx = 0, lx = 0, lt = 0;
const unit = () => mq.matches ? 300 : 260;
stage.addEventListener('pointerdown', e => {
  dragging = true; moved = 0; sx = lx = e.clientX; lt = e.timeStamp; sp = pos; vx = 0;
  stage.setPointerCapture(e.pointerId); stage.classList.add('drag');
});
stage.addEventListener('pointermove', e => {
  if (!dragging) return;
  const dx = e.clientX - sx; moved = Math.max(moved, Math.abs(dx));
  vx = (e.clientX - lx) / Math.max(1, e.timeStamp - lt); lx = e.clientX; lt = e.timeStamp;
  pos = sp - dx / unit(); if (reduce) render();
});
const end = e => {
  if (!dragging) return;
  dragging = false; stage.classList.remove('drag');
  if (moved < 6){ // a tap: bring the tapped card forward
    const c = document.elementsFromPoint(e.clientX, e.clientY).map(el => el.closest('.card')).find(Boolean);
    pos = sp;
    if (c) goIndex(+c.dataset.i);
  } else {
    go(Math.round(pos - (Math.abs(vx) > .3 ? Math.sign(vx) : 0)));
  }
  held = 0; redraw();
};
stage.addEventListener('pointerup', end);
stage.addEventListener('pointercancel', end);
// horizontal trackpad swipes only, so vertical scrolling still scrolls the page
let wacc = 0, wlock = 0;
stage.addEventListener('wheel', e => {
  if (Math.abs(e.deltaX) <= Math.abs(e.deltaY)) return;
  e.preventDefault();
  wacc += e.deltaX;
  if (performance.now() < wlock) return;
  if (Math.abs(wacc) > 40){ go(Math.round(target) + Math.sign(wacc)); wacc = 0; wlock = performance.now() + 480; redraw(); }
}, {passive:false});

/* ---------- scroll reveals + order row demo (the paid label comes from the server: simulated or example) ---------- */
const admin = document.getElementById('admin'), st = document.getElementById('st'), ev2 = document.getElementById('ev2');
const setPaid = on => { st.className = 'st ' + (on ? 'ok' : 'pend'); st.textContent = on ? admin.dataset.paid : 'Pendiente'; ev2.classList.toggle('lit', on); };
let orderLoop = null;
function playOrder(){
  if (reduce || fixed !== null || orderLoop) return;
  const cycle = () => { setPaid(false); setTimeout(() => setPaid(true), 1400); };
  cycle(); orderLoop = setInterval(cycle, 5200);
}
const rvs = document.querySelectorAll('.rv');
if (reduce || !('IntersectionObserver' in window)){
  rvs.forEach(el => el.classList.add('in'));
} else {
  const io = new IntersectionObserver(es => es.forEach(e => {
    if (!e.isIntersecting) return;
    e.target.classList.add('in'); io.unobserve(e.target);
    if (e.target === admin) playOrder();
  }), {rootMargin:'0px 0px -8% 0px'});
  rvs.forEach(el => io.observe(el));
}

/* ---------- copy MCP URL (the URL stays selectable text without JS) ---------- */
const copy = document.getElementById('copy');
if (navigator.clipboard){
  copy.hidden = false;
  copy.addEventListener('click', async () => {
    const label = copy.querySelector('span');
    try { await navigator.clipboard.writeText(copy.dataset.copy); label.textContent = 'Copiado'; }
    catch { getSelection().selectAllChildren(document.getElementById('mcpUrl')); label.textContent = 'Selecciona y copia'; }
    setTimeout(() => { label.textContent = 'Copiar'; }, 1800);
  });
}
});
