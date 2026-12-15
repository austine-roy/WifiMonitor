// CareHub live room renderer: lightweight 3D (orthographic) canvas engine, no libraries.
// World units are metres. Plan: x = width (right), y = depth (towards door), z = up.
const Scene3D = (() => {
  const TAU = Math.PI * 2;
  const COL = {
    bed: '#6f86a6', mattress: '#d9e3f0', pillow: '#ffffff', blanket: '#7fa6d6', bedside: '#7a6450', chair: '#3f7fa0',
    sofa: '#4f6aa0', table: '#7a6450', wardrobe: '#6b5642', bathroom: '#9cc8ff', door: '#9a7448', window: '#8fd8ff',
    tv: '#1d232b', wheelchair: '#8a96a8', commode: '#b7c0cc', sensor: '#4fd1a5', router: '#f0b54a', radar: '#c77dff',
  };
  const PCOL = { ok: '#5ee6ff', info: '#5ee6ff', warning: '#ffb547', critical: '#ff4d5e' };

  // ---------- colour helpers ----------
  function shade(hex, f, a = 1) {
    const n = parseInt(hex.slice(1), 16);
    const r = Math.min(255, ((n >> 16) & 255) * f), g = Math.min(255, ((n >> 8) & 255) * f), b = Math.min(255, (n & 255) * f);
    return `rgba(${r | 0},${g | 0},${b | 0},${a})`;
  }

  // ---------- camera ----------
  class View {
    constructor(canvas, o = {}) {
      this.c = canvas; this.ctx = canvas.getContext('2d');
      this.yaw = o.yaw ?? -0.62; this.el = o.el ?? 0.62; this.glow = o.glow ?? true; this.labels = o.labels ?? false;
      this.padding = o.padding ?? 18; this.zoom = 1;
    }
    resize() {
      const dpr = window.devicePixelRatio || 1, w = this.c.clientWidth, h = this.c.clientHeight;
      if (this.c.width !== Math.round(w * dpr) || this.c.height !== Math.round(h * dpr)) { this.c.width = Math.round(w * dpr); this.c.height = Math.round(h * dpr); }
      this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0); this.W = w; this.H = h;
    }
    raw(x, y, z) {
      const dx = x - this.cx, dy = y - this.cy, cs = Math.cos(this.yaw), sn = Math.sin(this.yaw);
      const u = dx * cs - dy * sn, w = dx * sn + dy * cs;
      return [u, w * Math.sin(this.el) - z * Math.cos(this.el), w];
    }
    fit(lay) {
      this.cx = lay.width / 2; this.cy = lay.depth / 2;
      let mnx = 1e9, mxx = -1e9, mny = 1e9, mxy = -1e9;
      for (const x of [0, lay.width]) for (const y of [0, lay.depth]) for (const z of [0, Math.cos(this.el) > 0.05 ? lay.height * 0.75 : 0]) {
        const [u, v] = this.raw(x, y, z); mnx = Math.min(mnx, u); mxx = Math.max(mxx, u); mny = Math.min(mny, v); mxy = Math.max(mxy, v);
      }
      this.s = Math.min((this.W - 2 * this.padding) / (mxx - mnx), (this.H - 2 * this.padding) / (mxy - mny)) * this.zoom;
      this.ox = this.W / 2 - (mnx + mxx) / 2 * this.s; this.oy = this.H / 2 - (mny + mxy) / 2 * this.s;
    }
    p(x, y, z = 0) { const [u, v, w] = this.raw(x, y, z); return [this.ox + u * this.s, this.oy + v * this.s, w]; }
    // inverse for top-down editing (el = 90°)
    unproject(sx, sy) {
      const u = (sx - this.ox) / this.s, w = (sy - this.oy) / this.s / Math.sin(this.el);
      const cs = Math.cos(this.yaw), sn = Math.sin(this.yaw);
      return [this.cx + u * cs + w * sn, this.cy - u * sn + w * cs];
    }
    facing(nx, ny) { return nx * Math.sin(this.yaw) + ny * Math.cos(this.yaw); }   // >0 = towards viewer
  }

  // ---------- objects -> boxes ----------
  const rot2 = (x, y, a) => [x * Math.cos(a) - y * Math.sin(a), x * Math.sin(a) + y * Math.cos(a)];
  function parts(o, OT) {
    const t = o.type, base = OT[t] || { h: 0.5, z: 0 }, a = (o.rot || 0) * Math.PI / 180;
    const H = o.h ?? base.h, Z = o.z ?? base.z, c = COL[t] || '#888';
    const P = (lx, ly, w, d, z, h, col, alpha = 1, extra = {}) => { const [rx, ry] = rot2(lx, ly, a); return { x: o.x + rx, y: o.y + ry, w, d, rot: a, z, h, col, alpha, ...extra }; };
    const long = o.d >= o.w;
    switch (t) {
      case 'bed': {
        const headSign = -1;                      // head at local -y (or -x when wider than deep)
        const L = long ? o.d : o.w, Wd = long ? o.w : o.d;
        const off = (v) => long ? [0, v] : [v, 0];
        const out = [P(0, 0, o.w, o.d, 0, 0.36, c), P(0, 0, o.w - 0.06, o.d - 0.06, 0.36, 0.16, COL.mattress)];
        const [px, py] = off(headSign * (L / 2 - 0.25));
        out.push(P(px, py, long ? Wd * 0.7 : 0.32, long ? 0.32 : Wd * 0.7, 0.52, 0.08, COL.pillow));
        const [bx, by] = off(L * 0.16);
        out.push(P(bx, by, long ? o.w - 0.02 : L * 0.62, long ? L * 0.62 : o.d - 0.02, 0.52, 0.03, COL.blanket));
        const [hx, hy] = off(headSign * (L / 2 - 0.03));
        out.push(P(hx, hy, long ? o.w : 0.06, long ? 0.06 : o.d, 0, 0.95, c));
        return out;
      }
      case 'chair': case 'wheelchair': case 'sofa':
        return [P(0, 0, o.w, o.d, 0, 0.45, c), P(0, -o.d / 2 + 0.05, o.w, 0.1, 0.45, H - 0.45, c),
                P(-o.w / 2 + 0.04, 0, 0.08, o.d, 0.45, 0.2, c), P(o.w / 2 - 0.04, 0, 0.08, o.d, 0.45, 0.2, c)];
      case 'table':
        return [P(0, 0, o.w, o.d, H - 0.05, 0.05, c), ...[[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([i, j]) => P(i * (o.w / 2 - 0.05), j * (o.d / 2 - 0.05), 0.05, 0.05, 0, H - 0.05, c))];
      case 'bathroom':
        return [{ x: o.x, y: o.y, w: o.w, d: o.d, rot: a, z: 0, h: H, col: c, alpha: 0.13, room: true }];
      case 'window':
        return [P(0, 0, o.w, Math.max(o.d, 0.04), Z, H, c, 0.45, { flat: true })];
      case 'door':
        return [P(0, 0, o.w, Math.max(o.d, 0.05), 0, H, c, 0.95)];
      case 'sensor': case 'router': case 'radar':
        return [P(0, 0, o.w, o.d, Z, H, c, 1, { device: t })];
      default:
        return [P(0, 0, o.w, o.d, Z, H, c)];
    }
  }

  function drawBox(v, b, ctx) {
    const hw = b.w / 2, hd = b.d / 2, loc = [[-hw, -hd], [hw, -hd], [hw, hd], [-hw, hd]];
    const pts = [];
    for (const z of [b.z, b.z + b.h]) for (const [lx, ly] of loc) { const [rx, ry] = rot2(lx, ly, b.rot); pts.push(v.p(b.x + rx, b.y + ry, z)); }
    const face = (idx, fill, stroke) => { ctx.beginPath(); idx.forEach((i, k) => k ? ctx.lineTo(pts[i][0], pts[i][1]) : ctx.moveTo(pts[i][0], pts[i][1])); ctx.closePath(); ctx.fillStyle = fill; ctx.fill(); if (stroke) { ctx.strokeStyle = stroke; ctx.stroke(); } };
    const sides = [[[0, 1, 5, 4], [0, -1]], [[1, 2, 6, 5], [1, 0]], [[2, 3, 7, 6], [0, 1]], [[3, 0, 4, 7], [-1, 0]]];
    ctx.lineWidth = 0.7;
    if (b.room) {                                // translucent enclosure (bathroom)
      for (const [idx] of sides) face(idx, shade(b.col, 1, b.alpha), shade(b.col, 1, 0.35));
      face([0, 1, 2, 3], shade(b.col, 1, 0.07));
      return;
    }
    const top = b.h > 0.001 && Math.sin(v.el) > 0.2;
    if (Math.cos(v.el) > 0.02) {
      for (const [idx, n] of sides) {
        const [nx, ny] = rot2(n[0], n[1], b.rot);
        if (v.facing(nx, ny) <= 0) continue;
        const sh = 0.62 + 0.22 * Math.abs(nx * Math.cos(v.yaw) - ny * Math.sin(v.yaw));
        face(idx, shade(b.col, sh, b.alpha), shade(b.col, 0.45, b.alpha));
      }
    }
    face([4, 5, 6, 7], shade(b.col, top ? 1.08 : 1, b.alpha), shade(b.col, 0.55, b.alpha));
  }

  // ---------- skeleton (COCO-17 keypoints) ----------
  // local frame: x forward, y left, z up; standing origin = between the feet
  const BASE = {
    standing: [[0.08, 0, 1.6], , , , , [0, 0.19, 1.42], [0, -0.19, 1.42], [0, 0.23, 1.13], [0, -0.23, 1.13], [0.06, 0.24, 0.86], [0.06, -0.24, 0.86],
      [0, 0.11, 0.95], [0, -0.11, 0.95], [0.02, 0.11, 0.52], [0.02, -0.11, 0.52], [0, 0.11, 0.07], [0, -0.11, 0.07]],
    sitting: [[-0.01, 0, 1.2], , , , , [-0.08, 0.19, 0.99], [-0.08, -0.19, 0.99], [-0.02, 0.24, 0.73], [-0.02, -0.24, 0.73], [0.22, 0.2, 0.63], [0.22, -0.2, 0.63],
      [-0.08, 0.11, 0.49], [-0.08, -0.11, 0.49], [0.36, 0.12, 0.51], [0.36, -0.12, 0.51], [0.4, 0.12, 0.07], [0.4, -0.12, 0.07]],
    lying: [[0.82, 0, 0.67], , , , , [0.6, 0.19, 0.62], [0.6, -0.19, 0.62], [0.33, 0.25, 0.6], [0.33, -0.25, 0.6], [0.08, 0.24, 0.6], [0.08, -0.24, 0.6],
      [0.02, 0.11, 0.6], [0.02, -0.11, 0.6], [-0.42, 0.12, 0.61], [-0.42, -0.12, 0.61], [-0.86, 0.11, 0.6], [-0.86, -0.11, 0.6]],
    fallen: [[0.85, 0.1, 0.11], , , , , [0.62, 0.22, 0.1], [0.6, -0.17, 0.1], [0.55, 0.5, 0.08], [0.4, -0.38, 0.08], [0.75, 0.66, 0.06], [0.2, -0.46, 0.06],
      [0.05, 0.12, 0.1], [0.02, -0.1, 0.1], [-0.3, 0.3, 0.26], [-0.42, -0.12, 0.08], [-0.62, 0.42, 0.06], [-0.85, -0.15, 0.06]],
  };
  const BONES = [[5, 6], [5, 7], [7, 9], [6, 8], [8, 10], [5, 11], [6, 12], [11, 12], [11, 13], [13, 15], [12, 14], [14, 16]];

  function pose(posture, t, br, phase) {
    const src = BASE[posture === 'walking' ? 'standing' : posture] || BASE.standing;
    const k = src.map(p => p ? p.slice() : null);
    const b = Math.sin(TAU * ((br || 14) / 60) * t);                    // breathing cycle
    if (posture === 'lying' || posture === 'fallen') { for (const i of [5, 6]) k[i][2] += 0.014 * b; k[0][2] += 0.004 * b; }
    else { for (const i of [5, 6]) { k[i][2] += 0.006 * b; k[i][0] += 0.006 * b; } }
    if (posture === 'walking') {
      const s = Math.sin(phase), c = Math.abs(Math.cos(phase));
      k[13][0] += 0.12 * s; k[14][0] -= 0.12 * s; k[15][0] += 0.26 * s; k[16][0] -= 0.26 * s;
      k[15][2] += 0.07 * Math.max(0, -Math.cos(phase)); k[16][2] += 0.07 * Math.max(0, Math.cos(phase));
      k[7][0] -= 0.07 * s; k[8][0] += 0.07 * s; k[9][0] -= 0.17 * s; k[10][0] += 0.17 * s;
      for (const i of [0, 5, 6, 7, 8, 9, 10, 11, 12]) k[i][2] += 0.02 * c;
    }
    for (let i = 1; i <= 4; i++) k[i] = k[0].slice();
    return k;
  }

  function drawPerson(v, ctx, per, t) {
    const col = PCOL[per.level] || PCOL.ok;
    const crit = per.level === 'critical', blink = crit ? 0.55 + 0.45 * Math.sin(t * 6) : 1;
    const kp = pose(per.posture, t, per.breathing_bpm, per.phase || 0).map(([x, y, z]) => { const [rx, ry] = rot2(x, y, per.heading || 0); return v.p(per.x + rx, per.y + ry, z); });
    // breathing / presence ring on the floor (or bed surface)
    const b = Math.sin(TAU * ((per.breathing_bpm || 14) / 60) * t), rz = per.posture === 'lying' ? 0.55 : 0.01;
    const [cx, cy] = per.posture === 'lying' || per.posture === 'fallen' ? rot2(0.0, 0, per.heading || 0) : [0, 0];
    ctx.beginPath();
    for (let i = 0; i <= 28; i++) { const a = i / 28 * TAU, r = (per.posture === 'lying' || per.posture === 'fallen' ? 0.62 : 0.38) + 0.05 * b; const [px, py] = v.p(per.x + cx + Math.cos(a) * r, per.y + cy + Math.sin(a) * r * (per.posture === 'lying' ? 0.6 : 1), rz); i ? ctx.lineTo(px, py) : ctx.moveTo(px, py); }
    ctx.fillStyle = shade(col, 1, 0.10 * blink); ctx.fill(); ctx.strokeStyle = shade(col, 1, 0.45 * blink); ctx.lineWidth = 1.2; ctx.stroke();
    // bones
    const lw = Math.max(1.6, v.s * 0.045);
    ctx.lineCap = 'round';
    if (v.glow) { ctx.shadowColor = col; ctx.shadowBlur = crit ? 18 * blink : 10; }
    ctx.strokeStyle = shade(col, 1, 0.95 * blink); ctx.lineWidth = lw;
    ctx.beginPath();
    for (const [a, c] of BONES) { ctx.moveTo(kp[a][0], kp[a][1]); ctx.lineTo(kp[c][0], kp[c][1]); }
    const nx = (kp[5][0] + kp[6][0]) / 2, ny = (kp[5][1] + kp[6][1]) / 2;
    ctx.moveTo(nx, ny); ctx.lineTo(kp[0][0], kp[0][1]);
    ctx.stroke();
    ctx.fillStyle = shade(col, 1, blink);
    for (const i of [5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16]) { ctx.beginPath(); ctx.arc(kp[i][0], kp[i][1], lw * 0.62, 0, TAU); ctx.fill(); }
    ctx.beginPath(); ctx.arc(kp[0][0], kp[0][1], Math.max(3, v.s * 0.1), 0, TAU); ctx.fillStyle = shade(col, 0.35, 0.9); ctx.fill(); ctx.strokeStyle = col; ctx.lineWidth = lw * 0.8; ctx.stroke();
    ctx.shadowBlur = 0;
    return kp[0];
  }

  // ---------- WiFi signal paths between router and sensor ----------
  function drawRays(v, ctx, lay, t, motion, persons) {
    const R = lay.objects.find(o => o.type === 'router'), S = lay.objects.find(o => o.type === 'sensor');
    if (!R || !S) return;
    const a = [R.x, R.y, 2.2], b = [S.x, S.y, 1.3];
    const dx = b[0] - a[0], dy = b[1] - a[1], len = Math.hypot(dx, dy) || 1, nx = -dy / len, ny = dx / len;
    const amp = 0.02 + Math.min(1, (motion || 0) / 60) * 0.18;
    ctx.save(); ctx.globalCompositeOperation = 'lighter';
    for (let i = -3; i <= 3; i++) {
      ctx.beginPath();
      for (let s = 0; s <= 40; s++) {
        const f = s / 40, bow = Math.sin(f * Math.PI) * i * 0.32;
        let x = a[0] + dx * f + nx * bow, y = a[1] + dy * f + ny * bow, z = a[2] + (b[2] - a[2]) * f - Math.sin(f * Math.PI) * Math.abs(i) * 0.15;
        let wob = Math.sin(t * 4 + f * 18 + i) * amp * Math.sin(f * Math.PI);
        for (const p of persons) { const d = Math.hypot(x - p.x, y - p.y); if (d < 0.8) wob += Math.sin(t * 9 + f * 30) * 0.05 * (1 - d / 0.8); }
        x += nx * wob; y += ny * wob;
        const [px, py] = v.p(x, y, z); s ? ctx.lineTo(px, py) : ctx.moveTo(px, py);
      }
      ctx.strokeStyle = `rgba(94,230,255,${0.07 + 0.05 * (3 - Math.abs(i)) / 3})`; ctx.lineWidth = 1.2; ctx.stroke();
      // packets travelling along the path
      const f = ((t * 0.35 + (i + 3) / 7) % 1), bow = Math.sin(f * Math.PI) * i * 0.32;
      const [px, py] = v.p(a[0] + dx * f + nx * bow, a[1] + dy * f + ny * bow, a[2] + (b[2] - a[2]) * f - Math.sin(f * Math.PI) * Math.abs(i) * 0.15);
      ctx.beginPath(); ctx.arc(px, py, 1.8, 0, TAU); ctx.fillStyle = 'rgba(150,240,255,.8)'; ctx.fill();
    }
    ctx.restore();
  }

  // ---------- full room ----------
  function draw(v, room, t, OT, opts = {}) {
    const ctx = v.ctx, lay = room.scene.layout;
    v.resize(); v.fit(lay);
    ctx.clearRect(0, 0, v.W, v.H);
    const W = lay.width, D = lay.depth, Hh = lay.height || 2.6;
    // floor + grid
    const poly = (pts, fill, stroke, lw = 1) => { ctx.beginPath(); pts.forEach((p, i) => { const q = v.p(...p); i ? ctx.lineTo(q[0], q[1]) : ctx.moveTo(q[0], q[1]); }); ctx.closePath(); if (fill) { ctx.fillStyle = fill; ctx.fill(); } if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = lw; ctx.stroke(); } };
    poly([[0, 0, 0], [W, 0, 0], [W, D, 0], [0, D, 0]], opts.offline ? '#1a1d22' : '#13263b', '#2d4a69', 1.2);
    ctx.strokeStyle = 'rgba(80,130,180,.14)'; ctx.lineWidth = 1;
    ctx.beginPath();
    for (let x = 0.5; x < W; x += 0.5) { const a = v.p(x, 0, 0), b = v.p(x, D, 0); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); }
    for (let y = 0.5; y < D; y += 0.5) { const a = v.p(0, y, 0), b = v.p(W, y, 0); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); }
    ctx.stroke();
    // sensing field: where people disturb the WiFi field (brighter with movement, pulsing with breathing)
    if (opts.field !== false && !opts.offline && (room.persons || []).length) {
      const cell = 0.25, mo = Math.min(1, (opts.motion || 0) / 50);
      for (let x = 0; x < W - 1e-6; x += cell) for (let y = 0; y < D - 1e-6; y += cell) {
        let e = 0;
        for (const p of room.persons) {
          const d2 = (x + cell / 2 - p.x) ** 2 + (y + cell / 2 - p.y) ** 2;
          const br = Math.sin(TAU * ((p.breathing_bpm || 14) / 60) * t);
          e += Math.exp(-d2 / (0.35 + 0.5 * mo)) * (0.45 + 0.35 * mo + 0.12 * br);
        }
        if (e < 0.04) continue;
        const crit = room.persons.some(p => p.level === 'critical');
        const c = crit ? [255, 77, 94] : [64, 220, 255];
        poly([[x, y, 0.005], [x + cell, y, 0.005], [x + cell, y + cell, 0.005], [x, y + cell, 0.005]], `rgba(${c[0]},${c[1]},${c[2]},${Math.min(0.42, e * 0.42)})`);
      }
    }
    // mmWave radar coverage (LD2450: about ±60°, up to 6 m)
    for (const o of lay.objects) if (o.type === 'radar' && opts.fov !== false) {
      const a = (o.rot || 0) * Math.PI / 180, pts = [[o.x, o.y, 0.006]];
      for (let k = -60; k <= 60; k += 6) { const r = 6, ang = k * Math.PI / 180; let lx = Math.sin(ang) * r, ly = Math.cos(ang) * r; const [rx, ry] = rot2(lx, ly, a); pts.push([Math.min(Math.max(o.x + rx, 0), W), Math.min(Math.max(o.y + ry, 0), D), 0.006]); }
      poly(pts, 'rgba(199,125,255,.07)', 'rgba(199,125,255,.25)');
    }
    // walking trail
    for (const tr of opts.trails || []) {
      tr.forEach((pt, i) => { if (i === 0) return; const a = v.p(tr[i - 1][0], tr[i - 1][1], 0.01), b = v.p(pt[0], pt[1], 0.01); ctx.strokeStyle = `rgba(94,230,255,${0.5 * i / tr.length})`; ctx.lineWidth = 2; ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke(); });
    }
    // soft shadows under people
    for (const p of room.persons || []) {
      if (p.posture === 'lying') continue;
      ctx.beginPath();
      for (let i = 0; i <= 20; i++) { const a = i / 20 * TAU, [rx, ry] = rot2(Math.cos(a) * (p.posture === 'fallen' ? 0.9 : 0.28), Math.sin(a) * (p.posture === 'fallen' ? 0.35 : 0.2), p.heading || 0); const q = v.p(p.x + rx, p.y + ry, 0.004); i ? ctx.lineTo(q[0], q[1]) : ctx.moveTo(q[0], q[1]); }
      ctx.fillStyle = 'rgba(0,0,0,.28)'; ctx.fill();
    }
    // back walls (translucent) – those whose outward normal points away from the viewer
    if (Math.cos(v.el) > 0.05) {
      const walls = [[[0, 0], [W, 0], [0, -1]], [[W, 0], [W, D], [1, 0]], [[W, D], [0, D], [0, 1]], [[0, D], [0, 0], [-1, 0]]];
      for (const [p1, p2, n] of walls) {
        if (v.facing(n[0], n[1]) < 0) poly([[...p1, 0], [...p2, 0], [...p2, Hh], [...p1, Hh]], 'rgba(120,170,230,.07)', 'rgba(120,170,230,.22)');
      }
    }
    // objects + people, painter-sorted by depth
    const items = [];
    for (const o of lay.objects) parts(o, OT).forEach((b, i) => items.push({ d: v.raw(b.x, b.y, 0)[2] + (b.flat ? -5 : 0) + (b.room ? -0.6 : 0), b, o, first: i === 0 }));
    for (const per of room.persons || []) items.push({ d: v.raw(per.x, per.y, 0)[2] + 0.7, per });
    items.sort((a, b) => a.d - b.d);
    const heads = [];
    for (const it of items) {
      if (it.b) {
        drawBox(v, it.b, ctx);
        if (it.b.device) {   // pulsing glow on the sensor / router
          const [px, py] = v.p(it.b.x, it.b.y, it.b.z + it.b.h);
          const r = 5 + 3 * Math.sin(t * 3 + (it.b.device === 'router' ? 1 : 0));
          ctx.beginPath(); ctx.arc(px, py, r, 0, TAU); ctx.fillStyle = shade(it.b.col, 1, 0.25); ctx.fill();
        }
        if (v.labels && it.first) {
          const [px, py] = v.p(it.o.x, it.o.y, (it.o.h ?? (OT[it.o.type] || {}).h ?? 0.5) + ((OT[it.o.type] || {}).z || 0) + 0.12);
          ctx.font = '11px -apple-system,Segoe UI,sans-serif'; ctx.fillStyle = 'rgba(190,210,235,.75)'; ctx.textAlign = 'center';
          ctx.fillText(it.o.label || (OT[it.o.type] || {}).label || it.o.type, px, py);
        }
      } else heads.push([drawPerson(v, ctx, it.per, t), it.per]);
    }
    if (opts.rays !== false && !opts.offline) drawRays(v, ctx, lay, t, opts.motion, room.persons || []);
    // tags above heads
    if (opts.tags !== false) for (const [h, per] of heads) {
      const txt = (per.label || per.posture.toUpperCase()) + (per.estimated === 'inferred' && opts.estimatedMark !== false ? ' · est.' : '');
      ctx.font = `600 ${Math.max(10, Math.min(13, v.s * 0.28))}px -apple-system,Segoe UI,sans-serif`;
      const w = ctx.measureText(txt).width + 12, x = h[0] - w / 2, y = h[1] - Math.max(16, v.s * 0.42);
      ctx.fillStyle = per.level === 'critical' ? 'rgba(255,77,94,.92)' : per.level === 'warning' ? 'rgba(255,181,71,.92)' : 'rgba(10,30,48,.82)';
      ctx.beginPath(); ctx.roundRect ? ctx.roundRect(x, y - 13, w, 18, 5) : ctx.rect(x, y - 13, w, 18); ctx.fill();
      ctx.fillStyle = per.level === 'ok' || !per.level ? '#bff4ff' : '#1a0b0d'; ctx.textAlign = 'center'; ctx.fillText(txt, h[0], y);
    }
    // emergency beacon (visible even on small tiles) and "Zz" for sleepers
    for (const [h, per] of heads) {
      if (per.level === 'critical') {
        const pulse = 0.5 + 0.5 * Math.sin(t * 6), [bx, by] = v.p(per.x, per.y, 0), [tx, ty] = v.p(per.x, per.y, 2.3);
        const g = ctx.createLinearGradient(bx, by, tx, ty); g.addColorStop(0, `rgba(255,77,94,${0.55 * pulse})`); g.addColorStop(1, 'rgba(255,77,94,0)');
        ctx.strokeStyle = g; ctx.lineWidth = Math.max(4, v.s * 0.12); ctx.beginPath(); ctx.moveTo(bx, by); ctx.lineTo(tx, ty); ctx.stroke();
        ctx.beginPath(); ctx.arc(bx, by, (0.5 + 0.6 * pulse) * v.s * 0.6, 0, TAU); ctx.strokeStyle = `rgba(255,77,94,${0.8 - 0.6 * pulse})`; ctx.lineWidth = 2; ctx.stroke();
      }
      if (per.posture === 'lying' && per.asleep) {
        ctx.font = `700 ${Math.max(10, v.s * 0.22)}px -apple-system,Segoe UI,sans-serif`; ctx.textAlign = 'left';
        for (let i = 0; i < 3; i++) { const ph = ((t * 0.4 + i / 3) % 1); ctx.fillStyle = `rgba(196,184,255,${(1 - ph) * 0.9})`; ctx.fillText('z', h[0] + 8 + ph * v.s * 0.35 + i * 3, h[1] - 6 - ph * v.s * 0.6); }
      }
    }
    if (opts.night) { ctx.fillStyle = 'rgba(8,10,40,.28)'; ctx.fillRect(0, 0, v.W, v.H); }
    // front walls (outline only, so the room stays visible)
    if (Math.cos(v.el) > 0.05) {
      ctx.strokeStyle = 'rgba(120,170,230,.22)'; ctx.lineWidth = 1;
      for (const [x, y] of [[0, 0], [W, 0], [W, D], [0, D]]) { const a = v.p(x, y, 0), b = v.p(x, y, Hh); ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke(); }
    }
  }

  // ---------- client-side motion: walking between places, smooth transitions ----------
  // ---------- path-finding: 8-connected A* on a 10 cm grid, furniture inflated by body radius ----------
  const SOLID = new Set(['bed', 'bedside', 'table', 'wardrobe', 'sofa', 'commode', 'tv']);
  const gridCache = new Map();
  function grid(lay) {
    const key = JSON.stringify(lay);
    if (gridCache.has(key)) return gridCache.get(key);
    const c = 0.1, nx = Math.max(1, Math.round(lay.width / c)), ny = Math.max(1, Math.round(lay.depth / c)), b = new Uint8Array(nx * ny);
    for (let i = 0; i < nx; i++) for (let j = 0; j < ny; j++) {
      const x = (i + 0.5) * c, y = (j + 0.5) * c;
      if (x < 0.2 || y < 0.2 || x > lay.width - 0.2 || y > lay.depth - 0.2) { b[j * nx + i] = 1; continue; }
      for (const o of lay.objects) {
        if (!SOLID.has(o.type)) continue;
        const a = -(o.rot || 0) * Math.PI / 180, dx = x - o.x, dy = y - o.y;
        const lx = dx * Math.cos(a) - dy * Math.sin(a), ly = dx * Math.sin(a) + dy * Math.cos(a);
        if (Math.abs(lx) <= o.w / 2 + 0.2 && Math.abs(ly) <= o.d / 2 + 0.2) { b[j * nx + i] = 1; break; }
      }
    }
    const g = { c, nx, ny, b }; gridCache.set(key, g); if (gridCache.size > 60) gridCache.delete(gridCache.keys().next().value);
    return g;
  }
  function nearestFree(g, i, j) {
    if (!g.b[j * g.nx + i]) return [i, j];
    for (let r = 1; r < 40; r++) for (let di = -r; di <= r; di++) for (const dj of [-r, r]) {
      for (const [a, bb] of [[i + di, j + dj], [i + dj, j + di]]) if (a >= 0 && bb >= 0 && a < g.nx && bb < g.ny && !g.b[bb * g.nx + a]) return [a, bb];
    }
    return [i, j];
  }
  function findPath(lay, from, to) {
    const g = grid(lay), cl = v => Math.max(0, Math.min(v, 1e9));
    const s = nearestFree(g, Math.min(g.nx - 1, cl(Math.floor(from[0] / g.c))), Math.min(g.ny - 1, cl(Math.floor(from[1] / g.c))));
    const e = nearestFree(g, Math.min(g.nx - 1, cl(Math.floor(to[0] / g.c))), Math.min(g.ny - 1, cl(Math.floor(to[1] / g.c))));
    const N = g.nx * g.ny, gs = new Float32Array(N).fill(Infinity), came = new Int32Array(N).fill(-1), closed = new Uint8Array(N);
    const sid = s[1] * g.nx + s[0], eid = e[1] * g.nx + e[0], open = [[0, sid]];
    gs[sid] = 0;
    const h = id => Math.hypot(id % g.nx - e[0], (id / g.nx | 0) - e[1]);
    let guard = 0;
    while (open.length && guard++ < 20000) {
      let bi = 0; for (let k = 1; k < open.length; k++) if (open[k][0] < open[bi][0]) bi = k;
      const [, cur] = open.splice(bi, 1)[0];
      if (cur === eid) break;
      if (closed[cur]) continue; closed[cur] = 1;
      const ci = cur % g.nx, cj = cur / g.nx | 0;
      for (let di = -1; di <= 1; di++) for (let dj = -1; dj <= 1; dj++) {
        if (!di && !dj) continue;
        const ni = ci + di, nj = cj + dj; if (ni < 0 || nj < 0 || ni >= g.nx || nj >= g.ny) continue;
        const nid = nj * g.nx + ni; if (g.b[nid] || closed[nid]) continue;
        if (di && dj && (g.b[cj * g.nx + ni] || g.b[nj * g.nx + ci])) continue;     // no corner cutting
        const ng = gs[cur] + (di && dj ? 1.414 : 1);
        if (ng < gs[nid]) { gs[nid] = ng; came[nid] = cur; open.push([ng + h(nid), nid]); }
      }
    }
    if (came[eid] < 0 && eid !== sid) return [to];
    const cells = []; for (let id = eid; id >= 0 && id !== sid; id = came[id]) cells.push(id); cells.reverse();
    const pts = cells.map(id => [(id % g.nx + 0.5) * g.c, ((id / g.nx | 0) + 0.5) * g.c]);
    // string-pull: keep only turning points that are needed for line of sight
    const free = (a, b) => { const n = Math.ceil(Math.hypot(b[0] - a[0], b[1] - a[1]) / (g.c / 2)); for (let k = 1; k < n; k++) { const x = a[0] + (b[0] - a[0]) * k / n, y = a[1] + (b[1] - a[1]) * k / n; if (g.b[Math.floor(y / g.c) * g.nx + Math.floor(x / g.c)]) return false; } return true; };
    const out = []; let anchor = [from[0], from[1]];
    for (let k = 0; k < pts.length; k++) { if (k === pts.length - 1 || !free(anchor, pts[k + 1])) { out.push(pts[k]); anchor = pts[k]; } }
    out.push([to[0], to[1]]);
    return out;
  }

  class Animator {
    constructor() { this.st = {}; }
    step(roomId, persons, anchors, dt, lay) {
      const out = [];
      const places = Object.values(anchors || {}).filter(Boolean);
      for (const p of persons) {
        const key = roomId + ':' + p.id;
        let s = this.st[key];
        if (!s) s = this.st[key] = { x: p.x, y: p.y, h: p.heading || 0, phase: 0, target: null };
        if (p.posture === 'walking' && p.estimated !== 'sensor' && places.length) {
          if (!s.target || Math.hypot(s.target[0] - s.x, s.target[1] - s.y) < 0.15) {
            let next; do { next = places[Math.floor(Math.random() * places.length)]; } while (places.length > 1 && s.goal && next[0] === s.goal[0] && next[1] === s.goal[1]);
            if (!s.path || !s.path.length) { s.goal = next; s.path = lay ? findPath(lay, [s.x, s.y], next) : [next]; }
            s.target = s.path.shift();
          }
          const dx = s.target[0] - s.x, dy = s.target[1] - s.y, d = Math.hypot(dx, dy) || 1, sp = Math.min(d, 0.55 * dt);
          s.x += dx / d * sp; s.y += dy / d * sp;
          const want = Math.atan2(dy, dx); let dh = want - s.h; while (dh > Math.PI) dh -= 2 * Math.PI; while (dh < -Math.PI) dh += 2 * Math.PI;
          s.h += dh * Math.min(1, dt * 5); s.phase += dt * 6.5;
        } else {
          const k = Math.min(1, dt * 2.5);
          s.x += (p.x - s.x) * k; s.y += (p.y - s.y) * k;
          let dh = (p.heading || 0) - s.h; while (dh > Math.PI) dh -= 2 * Math.PI; while (dh < -Math.PI) dh += 2 * Math.PI;
          s.h += dh * k; s.target = null; s.path = null;
        }
        s.trail = s.trail || [];
        if (p.posture === 'walking') { const l = s.trail[s.trail.length - 1]; if (!l || Math.hypot(l[0] - s.x, l[1] - s.y) > 0.08) { s.trail.push([s.x, s.y]); if (s.trail.length > 45) s.trail.shift(); } }
        else if (s.trail.length) s.trail.shift();
        out.push({ ...p, x: s.x, y: s.y, heading: s.h, phase: s.phase, trail: s.trail });
      }
      return out;
    }
  }

  return { View, draw, Animator, parts, COL, findPath };
})();
