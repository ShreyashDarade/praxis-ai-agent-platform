/*
  praxis-sky.js: the hero's one effect (written for this page; no kit effect draws a star dome).

  A thick, filled dome of stars rises over the hero (the upper half of a galaxy): a wide half-ellipse
  centred on the hero's axis, its crest at 10% of the hero's height and its base at 80%, running past
  both screen edges. The stars are densest in a band just under the crest and thin out downward and to
  the sides, but the inside stays filled. About 6,000 stars at 1440 wide (scaled by area, about 2,000 on
  a phone) in a power-law of sizes: most tiny, some medium with a faint halo, a few large with a soft
  glowing halo. Mostly cool blue and blue-white, warm amber mostly among the large ones. Sparse larger
  field stars twinkle over the whole hero. One flare star at the crest: a blue-white core, a soft bloom,
  a long horizontal and a shorter vertical diffraction spike and a faint diagonal pair. The navy ground
  is the hero's CSS (the client's direction for this hero only). Never violet, no green tint.

  - One WebGL context: one batched pass of points with additive blending, plus one quad for the flare;
    a device pixel ratio of 1.5 at most.
  - The pointer: parallax (large and near stars move more than small ones), a gentle pull towards the
    cursor, and the nearest few bright stars linked by thin lines into a small graph (a plan forming)
    that fades when the pointer leaves. On a touch screen the field holds still and answers a drag.
  - Every star twinkles a little, the field drifts very slowly and eases up and dims as the hero
    scrolls away (read once a frame, only while the hero is on screen); it stops off screen and in a
    hidden tab, and carries the kit's pause button (assets/ui/ui.js pausable).
  - Reduced motion: one still frame, no listeners. No WebGL or no script: the canvas stays clear and its
    CSS background, the still poster (media/hero-sky.jpg, media/hero-sky-phone.jpg), shows.

  Markup: <canvas class="layer sky" data-sky aria-hidden="true"> in the hero, and an element with
  [data-sky-pause] (data-ui-pause-host) where the pause button goes.
*/
import ui from '../assets/ui/ui.js';

const canvas = document.querySelector('canvas[data-sky]');
const hero = canvas && canvas.closest('section');

const reducedQ = window.matchMedia('(prefers-reduced-motion: reduce)');
const coarse = () => window.matchMedia('(max-width: 639px), (hover: none), (pointer: coarse)').matches;

function rng(seed) {
  let s = seed >>> 0;
  return () => { s = (s + 0x6D2B79F5) >>> 0; let t = s; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
}
const gauss = r => { let u = 0, v = 0; while (!u) u = r(); while (!v) v = r(); return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v); };
const hex = h => [parseInt(h.slice(1, 3), 16) / 255, parseInt(h.slice(3, 5), 16) / 255, parseInt(h.slice(5, 7), 16) / 255];
const COOL = ['#6fb6ff', '#9fd0ff', '#4f9bff', '#bfe3ff'].map(hex);
const WHITE = hex('#e6f2ff');
const WARM = ['#ffb27a', '#ffc996', '#ff9f6b'].map(hex);
const LINE = hex('#9fd0ff');

// kind: 0 tiny (a core), 1 medium (a core and a faint halo), 2 large (a core and a glowing halo), 3 field star
const VS = `
attribute vec2 a_pos; attribute vec4 a_prop; attribute vec4 a_col;
uniform vec2 u_res; uniform float u_t; uniform vec2 u_mouse; uniform float u_on; uniform vec2 u_par;
uniform float u_scroll; uniform float u_dpr; uniform float u_motion; uniform float u_maxsize; uniform vec2 u_drift;
varying vec4 v_col; varying float v_kind; varying float v_core;
void main() {
  float r = a_prop.x, ph = a_prop.y, depth = a_prop.z, kind = a_prop.w;
  vec2 p = a_pos + u_drift * depth;
  p += vec2(sin(u_t * 0.05 + ph * 6.2831), cos(u_t * 0.04 + ph * 9.1)) * 1.5 * depth * u_motion;
  p += u_par * depth * 18.0;
  p.y -= u_scroll * 80.0 * (0.4 + depth);
  vec2 dv = u_mouse - p; float d = length(dv) + 0.0001;
  float near = smoothstep(170.0, 0.0, d) * u_on;
  p += dv / d * near * min(d * 0.25, 14.0) * depth;
  vec2 c = p / u_res * 2.0 - 1.0;
  gl_Position = vec4(c.x, -c.y, 0.0, 1.0);
  float period = 2.0 + 4.0 * fract(ph * 13.7);
  float tw = sin(u_t * 6.2831 / period + ph * 40.0);
  float amp = kind > 3.5 ? 0.0 : (kind > 2.5 ? 0.45 : (kind > 0.5 ? 0.22 : 0.16));
  tw = 1.0 - amp + amp * tw;
  tw = mix(1.0 - amp * 0.5, tw, u_motion);
  v_col = vec4(a_col.rgb, a_col.a * tw * (1.0 - u_scroll * 0.55) * (1.0 + near * 0.6));
  v_kind = kind;
  float halo = kind > 3.5 ? 1.0 : (kind > 1.5 ? 7.0 : (kind > 0.5 ? 3.6 : 1.7));
  float size = max(1.5, 2.0 * r * halo) * u_dpr;
  v_core = 1.0 / halo;
  gl_PointSize = min(size, u_maxsize);
}`;
const FS = `
precision mediump float;
varying vec4 v_col; varying float v_kind; varying float v_core;
void main() {
  vec2 q = gl_PointCoord * 2.0 - 1.0; float d = length(q);
  if (d > 1.0) discard;
  float k = d / v_core;                         // distance in units of the star's own radius
  float core = v_kind > 3.5 ? 0.0 : exp(-k * k * 1.6);
  float halo = 0.0;
  if (v_kind > 3.5) halo = exp(-d * d * 3.2);
  else if (v_kind > 2.5) halo = exp(-d * d * 4.5) * 0.3;
  else if (v_kind > 1.5) halo = exp(-d * d * 4.5) * 0.42;
  else if (v_kind > 0.5) halo = exp(-d * d * 6.0) * 0.16;
  float a = (core + halo) * v_col.a * (1.0 - smoothstep(0.75, 1.0, d));
  vec3 col = mix(v_col.rgb, vec3(1.0), core * 0.35);
  gl_FragColor = vec4(col * a, a);
}`;
// the flare at the crest: one quad, its spikes and bloom drawn in the fragment shader
const QVS = `attribute vec2 a_q; uniform vec2 u_c; uniform mediump vec2 u_half; uniform vec2 u_res; varying vec2 v_q;
void main() { v_q = a_q; vec2 p = u_c + a_q * u_half; vec2 c = p / u_res * 2.0 - 1.0; gl_Position = vec4(c.x, -c.y, 0.0, 1.0); }`;
const QFS = `precision mediump float; varying vec2 v_q; uniform vec2 u_half; uniform float u_glow;
void main() {
  vec2 px = v_q * u_half;                         // pixels from the centre
  float r = length(px);
  float core = exp(-r * r / 70.0);
  float lim0 = min(u_half.x, u_half.y);
  float fadeR = 1.0 - smoothstep(0.35 * lim0, 0.95 * lim0, r);   // a circular fade, so no box shows
  float bloom = (exp(-r / 26.0) * 0.5 + exp(-pow(r / (0.4 * lim0), 2.0)) * 0.18) * fadeR;
  float sh = exp(-abs(px.y) / 1.1) * pow(max(0.0, 1.0 - abs(v_q.x)), 2.2) * 0.9;
  float sv = exp(-abs(px.x) / 1.1) * pow(max(0.0, 1.0 - abs(v_q.y)), 2.2) * 0.75;
  vec2 dg = vec2(px.x + px.y, px.x - px.y) * 0.7071;
  float lim = min(u_half.x, u_half.y);
  float s45 = (exp(-abs(dg.y) / 0.9) * max(0.0, 1.0 - abs(dg.x) / lim) + exp(-abs(dg.x) / 0.9) * max(0.0, 1.0 - abs(dg.y) / lim)) * 0.12;
  vec3 white = vec3(1.0), blue = vec3(0.624, 0.816, 1.0);
  vec3 col = core * white + bloom * mix(blue, white, 0.25) + (sh + sv) * mix(blue, white, 0.6) + s45 * blue;
  float win = (1.0 - smoothstep(0.8, 1.0, abs(v_q.x))) * (1.0 - smoothstep(0.8, 1.0, abs(v_q.y)));
  float a = clamp(core + bloom + sh + sv + s45, 0.0, 1.0) * win;
  gl_FragColor = vec4(col * win * u_glow, a * u_glow);
}`;
const LVS = `attribute vec2 a_pos; attribute float a_a; uniform vec2 u_res; varying float v_a;
void main() { vec2 c = a_pos / u_res * 2.0 - 1.0; gl_Position = vec4(c.x, -c.y, 0.0, 1.0); v_a = a_a; }`;
const LFS = `precision mediump float; varying float v_a; uniform vec3 u_col; void main() { gl_FragColor = vec4(u_col * v_a, v_a); }`;

function program(gl, vs, fs) {
  const sh = (type, src) => { const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s); if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s)); return s; };
  const p = gl.createProgram();
  gl.attachShader(p, sh(gl.VERTEX_SHADER, vs)); gl.attachShader(p, sh(gl.FRAGMENT_SHADER, fs)); gl.linkProgram(p);
  if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p));
  return p;
}

function start() {
  let gl = null;
  try { gl = canvas.getContext('webgl', { alpha: true, antialias: false, premultipliedAlpha: true, powerPreference: 'low-power' }); } catch { gl = null; }
  if (!gl) { canvas.dataset.sky = 'still'; return; }
  let pts, quad, lines;
  try { pts = program(gl, VS, FS); quad = program(gl, QVS, QFS); lines = program(gl, LVS, LFS); } catch (e) { console.warn('praxis-sky:', e); canvas.dataset.sky = 'still'; return; }
  const maxSize = gl.getParameter(gl.ALIASED_POINT_SIZE_RANGE)[1] || 64;
  const buf = gl.createBuffer(), lbuf = gl.createBuffer(), qbuf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, qbuf); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, -1, 1, 1, -1, 1, 1]), gl.STATIC_DRAW);
  const U = (p, n) => gl.getUniformLocation(p, n);
  const u = { res: U(pts, 'u_res'), t: U(pts, 'u_t'), mouse: U(pts, 'u_mouse'), on: U(pts, 'u_on'), par: U(pts, 'u_par'), scroll: U(pts, 'u_scroll'), dpr: U(pts, 'u_dpr'), motion: U(pts, 'u_motion'), max: U(pts, 'u_maxsize'), drift: U(pts, 'u_drift') };
  const qu = { c: U(quad, 'u_c'), half: U(quad, 'u_half'), res: U(quad, 'u_res'), glow: U(quad, 'u_glow') };
  const lu = { res: U(lines, 'u_res'), col: U(lines, 'u_col') };
  const A = { pos: gl.getAttribLocation(pts, 'a_pos'), prop: gl.getAttribLocation(pts, 'a_prop'), col: gl.getAttribLocation(pts, 'a_col') };
  const QA = gl.getAttribLocation(quad, 'a_q');
  const LA = { pos: gl.getAttribLocation(lines, 'a_pos'), a: gl.getAttribLocation(lines, 'a_a') };

  let W = 0, H = 0, dpr = 1, count = 0, nodes = [], flare = { x: 0, y: 0, hx: 1, hy: 1 };
  const still = () => reducedQ.matches || coarse();

  function build() {
    W = Math.max(1, Math.round(canvas.clientWidth || hero.clientWidth)); H = Math.max(1, Math.round(canvas.clientHeight || hero.clientHeight));
    dpr = Math.min(window.devicePixelRatio || 1, 1.5);
    canvas.width = Math.round(W * dpr); canvas.height = Math.round(H * dpr);
    const rand = rng(20261214);
    const HH = hero.clientHeight, oy = canvas.offsetTop;          // the dome is set in the hero's own frame
    const small = W < 640;
    const N = Math.round(Math.max(1800, Math.min(6500, 6000 * (W * HH) / (1440 * 900))));
    const vis = HH - oy;                                         // the hero below the bar
    const cx = W / 2, crest = 0.10 * vis, base = 0.80 * vis, rx = 0.60 * W * (small ? 1.25 : 1), ry = base - crest;
    // the words under the wordmark stay on a calmer ground; the dome glows behind the wordmark itself
    const hr = hero.getBoundingClientRect();
    const calm = [...hero.querySelectorAll('.hero__lead, .hero__date, .btn-row')].map(el => {
      const r = el.getBoundingClientRect(); return { x0: r.left - hr.left - 24, x1: r.right - hr.left + 24, y0: r.top - hr.top - oy - 16, y1: r.bottom - hr.top - oy + 16 };
    });
    const data = []; nodes = [];
    const pickCol = kind => {
      const w = kind === 2 ? 0.42 : kind === 1 ? 0.14 : 0.105, x = rand();
      if (x < w) return WARM[Math.floor(rand() * WARM.length)];
      if (x < w + 0.22) return WHITE;
      return COOL[Math.floor(rand() * COOL.length)];
    };
    const size = () => {
      const x = rand();
      if (x < 0.85) return [0, 0.25 + rand() * 0.4];        // tiny: 0.5 to 1.3 px across
      if (x < 0.96) return [1, 0.75 + rand() * 0.5];        // medium: 1.5 to 2.5 px
      return [2, 1.5 + rand() * 1.0];                       // large: 3 to 5 px, a halo of 3 to 4 times its radius
    };
    const push = (x, y, r, kind, col, a, depth) => {
      for (const c of calm) if (x > c.x0 && x < c.x1 && y > c.y0 && y < c.y1) { a *= 0.3; break; }
      data.push(x, y, r, rand(), depth, kind, col[0], col[1], col[2], a);
      if ((kind === 1 || kind === 2 || kind === 3) && y > 0 && y < base) nodes.push({ x, y, depth, ph: data[data.length - 7] });
    };
    for (let i = 0; i < N; i++) {
      // the angle round the dome: clustered at the crest, thinning towards the sides
      const th = Math.PI / 2 + Math.max(-1.56, Math.min(1.56, gauss(rand) * 0.72));
      // the radius: half the stars in a band just under the crest line, the rest filling the inside
      const band = rand() < 0.56;
      const rr = band ? 1 - Math.abs(gauss(rand)) * 0.07 - 0.005 : Math.pow(rand(), 0.62) * 0.97;
      const x = cx + Math.cos(th) * rx * rr, y = base - Math.sin(th) * ry * rr;
      const [kind, r] = size();
      const side = Math.pow(Math.sin(th), 1.4), down = 0.4 + 0.6 * Math.pow(rr, 1.8);
      const a = (kind === 0 ? 1.0 : kind === 1 ? 0.95 : 0.85) * (0.6 + 0.4 * rand()) * (0.3 + 0.7 * side) * down * (band ? 1.15 : 1);
      push(x, y, r, kind, pickCol(kind), a, kind === 2 ? 0.9 : kind === 1 ? 0.55 : 0.25 + rand() * 0.2);
    }
    const G = small ? 110 : 260;
    for (let i = 0; i < G; i++) {
      const th = Math.PI / 2 + Math.max(-1.5, Math.min(1.5, gauss(rand) * 0.7));
      const rr = rand() < 0.6 ? 1 - Math.abs(gauss(rand)) * 0.09 : Math.pow(rand(), 0.7) * 0.95;
      const x = cx + Math.cos(th) * rx * rr, y = base - Math.sin(th) * ry * rr;
      const side = Math.pow(Math.sin(th), 1.6), down = 0.2 + 0.8 * Math.pow(rr, 2);
      data.push(x, y, (small ? 10 : 16) + rand() * (small ? 12 : 22), rand(), 0.15, 4, 0.42, 0.66, 1.0, 0.13 * side * down);
    }
    // the field: sparse larger stars over the whole hero, the top corners too
    const F = small ? 70 : 150;
    for (let i = 0; i < F; i++) {
      const x = rand() * W, y = rand() * H * 0.95;
      const r = 0.75 + rand() * 1.25;
      const col = rand() < 0.35 ? WARM[Math.floor(rand() * WARM.length)] : (rand() < 0.4 ? WHITE : COOL[Math.floor(rand() * COOL.length)]);
      push(x, y, r, 3, col, 0.45 + rand() * 0.45, 0.6 + rand() * 0.4);
    }
    const arr = new Float32Array(data); count = data.length / 10;
    gl.bindBuffer(gl.ARRAY_BUFFER, buf); gl.bufferData(gl.ARRAY_BUFFER, arr, gl.STATIC_DRAW);
    flare = { x: cx, y: crest, hx: 0.175 * W, hy: 0.09 * HH };
    gl.viewport(0, 0, canvas.width, canvas.height);
  }

  const m = { x: -9999, y: -9999, tx: -9999, ty: -9999, on: 0, target: 0, px: 0, py: 0, tpx: 0, tpy: 0, drag: false };
  let scroll = 0, t0 = performance.now(), tPaused = 0, pauseAt = 0, paused = false, visible = true, running = false, settleUntil = 0;
  const local = e => { const r = canvas.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  function onMove(e) {
    if (e.pointerType !== 'mouse' && !m.drag) return;
    const [x, y] = local(e);
    m.tx = x; m.ty = y; m.target = 1;
    m.tpx = (x / W - 0.5) * 2; m.tpy = (y / H - 0.5) * 2;
    if (m.x < -999) { m.x = x; m.y = y; }
    kick();
  }
  function onLeave() { m.target = 0; m.tpx = 0; m.tpy = 0; m.drag = false; settleUntil = performance.now() + 1400; kick(); }
  function onDown(e) { if (e.pointerType === 'mouse') return; m.drag = true; onMove(e); }

  const drift = t => [Math.sin(t * 0.021) * 10, Math.cos(t * 0.017) * 4];

  // the plan graph: the nearest bright stars to the pointer, each linked to the nearest one already in it
  const lineData = new Float32Array(64 * 6);
  function graph(t, motion) {
    if (m.on < 0.01 || !nodes.length) return 0;
    const [dx0, dy0] = drift(t);
    const pos = [];
    for (const n of nodes) {
      let x = n.x + dx0 * n.depth + Math.sin(t * 0.05 + n.ph * 6.2831) * 1.5 * n.depth * motion + m.px * n.depth * 18;
      let y = n.y + dy0 * n.depth + Math.cos(t * 0.04 + n.ph * 9.1) * 1.5 * n.depth * motion + m.py * n.depth * 18 - scroll * 80 * (0.4 + n.depth);
      const dx = m.x - x, dy = m.y - y, d = Math.hypot(dx, dy) + 1e-4;
      const k = Math.max(0, Math.min(1, 1 - d / 170)), near = k * k * (3 - 2 * k) * m.on;
      x += dx / d * near * Math.min(d * 0.25, 14) * n.depth; y += dy / d * near * Math.min(d * 0.25, 14) * n.depth;
      const dd = Math.hypot(m.x - x, m.y - y);
      if (dd < 220) pos.push({ x, y, d: dd });
    }
    pos.sort((a, b) => a.d - b.d); pos.length = Math.min(pos.length, 6);
    if (pos.length < 2) return 0;
    let k = 0;
    for (let i = 1; i < pos.length; i++) {
      let best = 0, bd = Infinity;
      for (let j = 0; j < i; j++) { const d = Math.hypot(pos[i].x - pos[j].x, pos[i].y - pos[j].y); if (d < bd) { bd = d; best = j; } }
      const a = m.on * 0.6 * (1 - i / (pos.length + 1));
      lineData.set([pos[best].x, pos[best].y, a, pos[i].x, pos[i].y, a], k); k += 6;
    }
    return k / 3;
  }

  function draw(now) {
    const motion = still() ? 0 : 1;
    const t = ((paused ? pauseAt : now) - t0 - tPaused) / 1000;
    const ease = paused ? 0 : 0.08;
    m.x += (m.tx - m.x) * (m.x < -999 ? 1 : 0.18); m.y += (m.ty - m.y) * (m.y < -999 ? 1 : 0.18);
    m.on += (m.target - m.on) * ease; m.px += (m.tpx - m.px) * ease; m.py += (m.tpy - m.py) * ease;
    const hr = hero.getBoundingClientRect();
    scroll = Math.max(0, Math.min(1, -hr.top / Math.max(1, hr.height)));
    const [dx, dy] = motion ? drift(t) : [0, 0];
    gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT);
    gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE);
    // the stars, one batched pass
    gl.useProgram(pts);
    gl.uniform2f(u.res, W, H); gl.uniform1f(u.t, t); gl.uniform2f(u.mouse, m.x, m.y); gl.uniform1f(u.on, m.on);
    gl.uniform2f(u.par, m.px, m.py); gl.uniform1f(u.scroll, scroll); gl.uniform1f(u.dpr, dpr); gl.uniform1f(u.motion, motion);
    gl.uniform1f(u.max, maxSize); gl.uniform2f(u.drift, dx, dy);
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.enableVertexAttribArray(A.pos); gl.vertexAttribPointer(A.pos, 2, gl.FLOAT, false, 40, 0);
    gl.enableVertexAttribArray(A.prop); gl.vertexAttribPointer(A.prop, 4, gl.FLOAT, false, 40, 8);
    gl.enableVertexAttribArray(A.col); gl.vertexAttribPointer(A.col, 4, gl.FLOAT, false, 40, 24);
    gl.drawArrays(gl.POINTS, 0, count);
    gl.disableVertexAttribArray(A.pos); gl.disableVertexAttribArray(A.prop); gl.disableVertexAttribArray(A.col);
    // the flare
    gl.useProgram(quad);
    gl.uniform2f(qu.c, flare.x + m.px * 4, flare.y + m.py * 3 - scroll * 40); gl.uniform2f(qu.half, flare.hx, flare.hy); gl.uniform2f(qu.res, W, H);
    gl.uniform1f(qu.glow, (motion ? 0.96 + 0.04 * Math.sin(t * 1.1) : 1) * (1 - scroll * 0.5));
    gl.bindBuffer(gl.ARRAY_BUFFER, qbuf); gl.enableVertexAttribArray(QA); gl.vertexAttribPointer(QA, 2, gl.FLOAT, false, 0, 0);
    gl.drawArrays(gl.TRIANGLES, 0, 6); gl.disableVertexAttribArray(QA);
    // the plan graph
    const n = graph(t, motion);
    if (n) {
      gl.useProgram(lines);
      gl.uniform2f(lu.res, W, H); gl.uniform3f(lu.col, LINE[0], LINE[1], LINE[2]);
      gl.bindBuffer(gl.ARRAY_BUFFER, lbuf); gl.bufferData(gl.ARRAY_BUFFER, lineData.subarray(0, n * 3), gl.DYNAMIC_DRAW);
      gl.enableVertexAttribArray(LA.pos); gl.vertexAttribPointer(LA.pos, 2, gl.FLOAT, false, 12, 0);
      gl.enableVertexAttribArray(LA.a); gl.vertexAttribPointer(LA.a, 1, gl.FLOAT, false, 12, 8);
      gl.drawArrays(gl.LINES, 0, n);
      gl.disableVertexAttribArray(LA.pos); gl.disableVertexAttribArray(LA.a);
    }
  }

  function frame(now) {
    running = false;
    if (!visible || document.hidden) return;
    draw(now);
    const live = !reducedQ.matches && !paused && (!coarse() || m.drag || now < settleUntil || Math.abs(m.target - m.on) > 0.01);
    if (live) { running = true; requestAnimationFrame(frame); }
  }
  function kick() { if (!running && !reducedQ.matches) { running = true; requestAnimationFrame(frame); } }

  build();
  draw(performance.now());
  canvas.dataset.sky = 'live';
  new ResizeObserver(() => {
    if (Math.abs(canvas.clientWidth - W) > 1 || Math.abs(canvas.clientHeight - H) > 1) { build(); draw(performance.now()); }
  }).observe(canvas);

  if (reducedQ.matches) {
    window.addEventListener('resize', () => { build(); draw(performance.now()); }, { passive: true });
    return;
  }
  hero.addEventListener('pointermove', onMove, { passive: true });
  hero.addEventListener('pointerdown', onDown, { passive: true });
  hero.addEventListener('pointerup', onLeave, { passive: true });
  hero.addEventListener('pointercancel', onLeave, { passive: true });
  hero.addEventListener('pointerleave', onLeave, { passive: true });
  window.addEventListener('scroll', () => { if (visible && !running && !coarse()) draw(performance.now()); }, { passive: true });
  let rt = 0;
  window.addEventListener('resize', () => { clearTimeout(rt); rt = setTimeout(() => { build(); draw(performance.now()); kick(); }, 120); }, { passive: true });
  new IntersectionObserver(es => { visible = es.some(e => e.isIntersecting); if (visible) kick(); }).observe(hero);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) kick(); });
  reducedQ.addEventListener?.('change', () => { build(); draw(performance.now()); kick(); });

  if (!coarse()) {
    kick();
    const host = hero.querySelector('[data-sky-pause]');
    if (host) ui.pausable(host, {
      pause() { if (paused) return; paused = true; pauseAt = performance.now(); },
      resume() { if (!paused) return; tPaused += performance.now() - pauseAt; paused = false; kick(); },
    });
  }
}

if (canvas && hero) {
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true }); else start();
}
