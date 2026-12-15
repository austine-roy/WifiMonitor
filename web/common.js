// Shared helpers for CareHub pages (no external libraries, works offline on the LAN).
const CH = (() => {
  const t = (s, v) => (window.CHI18N ? CHI18N.t(s, v) : (v ? s.replace(/\{(\w+)\}/g, (m, k) => v[k] ?? m) : s));
  const store = {
    get(k, d) { try { const v = localStorage.getItem('carehub.' + k); return v === null ? d : v; } catch { return d; } },
    set(k, v) { try { localStorage.setItem('carehub.' + k, v); } catch {} },
  };

  async function api(path, opts = {}) {
    const headers = Object.assign({ 'Content-Type': 'application/json' }, opts.headers || {});
    // screens set up before v1.6 kept the kiosk token in localStorage: move it into the HttpOnly cookie once
    const legacy = store.get('token', '');
    if (legacy) { store.set('token', ''); try { localStorage.removeItem('carehub.token'); } catch { }
      await fetch('/api/kiosk', { method: 'POST', headers: { 'Content-Type': 'application/json' }, credentials: 'same-origin', body: JSON.stringify({ token: legacy }) }); }
    const res = await fetch(path, { method: opts.method || 'GET', headers, credentials: 'same-origin',
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined });
    if (res.status === 401 && !opts.noRedirect) {
      location.href = '/login?next=' + encodeURIComponent(location.pathname + location.search + location.hash);
      throw new Error('login required');
    }
    const ct = res.headers.get('Content-Type') || '';
    const data = ct.includes('json') ? await res.json() : await res.text();
    if (path === '/api/summary' && data && data.night && window.CHTheme) CHTheme.setNight(data.night.start, data.night.end);
    if (!res.ok) { const e = new Error((data && data.error) || res.statusText); e.status = res.status; throw e; }
    return data;
  }

  // Ask "who are you?" on shared screens (username + PIN). Resolves {username, pin} or null.
  let staffList = null;
  async function identify(reason) {
    if (!staffList) { try { staffList = await api('/api/staff', { noRedirect: true }); } catch { staffList = []; } }
    return new Promise(resolve => {
      const ov = document.createElement('div');
      ov.style.cssText = 'position:fixed;inset:0;background:rgba(13,36,51,.55);z-index:100;display:flex;align-items:center;justify-content:center';
      ov.innerHTML = `<form class="panel" style="padding:20px;width:min(340px,92vw)"><div style="font-weight:700;font-size:16px;margin-bottom:4px">${t('Who is responding?')}</div>
        <div class="muted" style="margin-bottom:12px">${esc(reason || 'Enter your name and PIN')}</div>
        <label>${t('Name')}</label>${staffList.length
          ? `<select name="u" style="width:100%;margin-bottom:10px">${staffList.map(x => `<option value="${esc(x.username)}">${esc(x.name)}</option>`).join('')}</select>`
          : `<input name="u" autocomplete="username" placeholder="${t('your username')}" style="width:100%;margin-bottom:10px" required>`}
        <label>${t('PIN')}</label><input name="p" type="password" inputmode="numeric" style="width:100%;margin-bottom:14px" required>
        <div class="row"><button class="primary" type="submit">${t('Confirm')}</button><button type="button" data-c>${t('Cancel')}</button></div></form>`;
      document.body.appendChild(ov);
      const f = ov.querySelector('form');
      try { const l = localStorage.getItem('carehub.lastuser'); if (l) f.u.value = l; } catch { }
      (staffList.length ? f.p : f.u).focus();
      f.onsubmit = e => { e.preventDefault(); const r = { username: f.u.value, pin: f.p.value }; try { localStorage.setItem('carehub.lastuser', r.username); } catch { } ov.remove(); resolve(r); };
      ov.querySelector('[data-c]').onclick = () => { ov.remove(); resolve(null); };
    });
  }

  // alert text in the screen's language: the translated alert type (+ the measured value in English digits)
  function alertText(a) {
    if (!window.CHI18N || CHI18N.lang === 'en' || !a) return (a && (a.message || a.label)) || '';
    const num = String(a.message || '').match(/\d+(\.\d+)?\s*(bpm|\/min)?/);
    return CHI18N.kind(a.kind, a.label || a.message) + (num && /hr_|br_/.test(a.kind || '') ? ` (${num[0]})` : '');
  }

  // Friendly "close alert" dialog: one-tap reasons for the common outcomes + optional details. Resolves note or null.
  const REASONS = {
    fall: ['Helped up – no injury', 'Minor injury – treated', 'Injury – doctor / family informed', 'False alarm – resident was fine'],
    suspected_fall: ['Resident was fine – no fall', 'Helped up – no injury', 'Injury – doctor informed'],
    fall_no_movement: ['Helped up – no injury', 'Injury – doctor informed', 'False alarm'],
    call_button: ['Helped with toilet / comfort', 'Pressed by mistake', 'Needed medication / nurse', 'Resident fine – reassured'],
    apnea: ['Breathing normal on check', 'Resident woke up – fine', 'Doctor informed', 'Sensor false alarm'],
    getting_up: ['Helped to the toilet – back in bed', 'Settled back to sleep', 'Was fine – no help needed', 'Fell – incident report'],
    reposition_due: ['Repositioned', 'Resident turned by themselves', 'Resident declined – will try again'],
    out_of_room_night: ['Back in bed – escorted', 'Was in bathroom', 'With staff / visiting'],
    _: ['Checked – resident is fine', 'Sensor false alarm', 'Doctor / family informed', 'Handled – see shift notes'],
  };
  function closeDialog(a) {
    return new Promise(resolve => {
      const ov = document.createElement('div');
      ov.style.cssText = 'position:fixed;inset:0;background:rgba(13,36,51,.55);z-index:100;display:flex;align-items:center;justify-content:center';
      const opts = REASONS[a.kind] || REASONS._;
      ov.innerHTML = `<form class="panel" style="padding:18px;width:min(440px,94vw)">
        <div style="font-weight:700;font-size:16px">${t('Close this alert')}</div>
        <div class="muted" style="margin:2px 0 12px">${t('Room {room}', { room: esc(a.room_id) })}${a.resident ? ' · ' + esc(a.resident) : ''} – ${esc(alertText(a))}</div>
        <div style="font-weight:600;font-size:13px;margin-bottom:6px">${t('What happened?')}</div>
        <div style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:10px">${opts.map(o => `<button type="button" class="small" data-r="${esc(o)}">${esc(t(o))}</button>`).join('')}</div>
        <label>${t('Details (optional)')}</label><textarea name="n" rows="2" style="width:100%;margin-bottom:12px"></textarea>
        <div class="row"><button class="primary" type="submit">✔ ${t('Close alert')}</button><button type="button" data-c>${t('Cancel')}</button></div></form>`;
      document.body.appendChild(ov);
      const f = ov.querySelector('form');
      let picked = '';
      ov.querySelectorAll('[data-r]').forEach(b => b.onclick = () => {
        picked = b.dataset.r; ov.querySelectorAll('[data-r]').forEach(x => x.classList.toggle('primary', x === b)); f.n.focus(); });
      f.onsubmit = e => { e.preventDefault(); const note = [picked, f.n.value.trim()].filter(Boolean).join(' – ');
        if (!note) { toast(t('Pick what happened or write a short note'), true, 3000); return; } ov.remove(); resolve(note); };
      ov.querySelector('[data-c]').onclick = () => { ov.remove(); resolve(null); };
    });
  }

  // POST an alert action; on a shared screen asks for name + PIN and retries.
  async function alertAction(id, action, extra = {}) {
    try { return await api(`/api/alerts/${id}/${action}`, { method: 'POST', body: extra }); }
    catch (e) {
      if (e.status !== 428 && e.status !== 403) throw e;
      const who = await identify(e.status === 403 ? e.message : 'This is a shared screen – confirm who you are.');
      if (!who) return null;
      return api(`/api/alerts/${id}/${action}`, { method: 'POST', body: Object.assign({}, extra, who) });
    }
  }

  // value -> JavaScript string literal that is safe inside an inline on*="..." handler.
  // (esc() alone is NOT enough there: the browser decodes &#39; back to ' before running the handler.)
  const js = v => esc(JSON.stringify(String(v ?? '')));
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const fmtTime = ts => ts ? new Date(ts * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '–';
  const fmtDT = ts => ts ? new Date(ts * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '–';
  const fmtNum = (v, d = 0) => (v === null || v === undefined || isNaN(v)) ? '–' : Number(v).toFixed(d);
  const ago = ts => {
    if (!ts) return '';
    const s = Math.max(0, Date.now() / 1000 - ts);
    if (s < 60) return t('{n}s ago', { n: Math.round(s) });
    if (s < 3600) return t('{n} min ago', { n: Math.round(s / 60) });
    if (s < 86400) return t('{n} h ago', { n: (s / 3600).toFixed(1) });
    return t('{n} d ago', { n: Math.round(s / 86400) });
  };
  const dur = s => s == null ? '–' : s < 60 ? Math.round(s) + 's' : s < 3600 ? (s / 60).toFixed(1) + ' min' : (s / 3600).toFixed(1) + ' h';

  let me = null;
  function header(active, facility, who) {
    me = who || null;
    const isAdmin = !me || me.role === 'admin';
    const h = document.createElement('header');
    h.className = 'top';
    h.innerHTML = `<div><h1>CareHub</h1><div class="sub" id="facName">${esc(facility || '')}</div></div>
      <nav>
        ${[['/', 'dash', '📺', 'Live monitor'], ['/live', 'live', '🧍', 'Live 3D'], ['/report', 'report', '📋', 'Handover'], ['/analytics', 'analytics', '📊', 'Analytics']]
          .concat(isAdmin ? [['/admin', 'admin', '⚙️', 'Admin']] : [])
          .map(([h, k, ic, l]) => `<a href="${h}" class="${active === k ? 'on' : ''}"><span class="ic">${ic}</span><span class="nl">${t(l)}</span></a>`).join('')}
      </nav>
      <div class="right"><span id="hdrExtra"></span>${me && me.kind === 'user' ? '<span class="usermenu"><button class="small" id="dutyBtn" title="Your shift: alerts go to the staff on duty"></button><div class="um" id="dutyMenu"></div></span>' : ''}${window.CHI18N ? `<select id="langSel" title="${t('Language')}" style="background:transparent;color:#dbe7ef;border-color:#2e4a5e;padding:3px 4px;font-size:12px">${Object.entries(CHI18N.LANGS).map(([k, l]) => `<option value="${k}" ${CHI18N.lang === k ? 'selected' : ''} style="color:#000">🌐 ${l}</option>`).join('')}</select>` : ''}<a class="btn small" href="/help" title="Help – how CareHub works" style="background:transparent;color:#dbe7ef;border-color:#2e4a5e">❓<span class="lb"> ${t('Help')}</span></a><button class="small" id="themeBtn" title="Night mode: auto (dark during night hours) / dark / light"></button><span class="clock" id="clock"></span>
        ${me ? `<span class="usermenu"><button class="small" id="umBtn">👤 ${esc(me.name)}</button>
          <div class="um" id="um"><div class="muted" style="padding:6px 10px">${esc(me.role)}${me.kind === 'token' ? ' · shared screen' : ''}</div>
          ${me.kind === 'user' ? `<a href="#" id="umPin">${t('Change PIN')}</a>` : ''}<a href="/login?switch=1">${t('Switch user')}</a><a href="#" id="umOut">${t('Sign out')}</a></div></span>` : ''}</div>`;
    document.body.prepend(h);
    const ls = document.getElementById('langSel');
    if (ls) ls.onchange = () => CHI18N.set(ls.value);
    if (me && me.weak_password) setTimeout(() => toast('🔒 Your admin password is too short – change it in the 👤 menu → Change PIN. Admin is locked until then.', true, 15000), 600);
    if (me && me.kind === 'user') setupDuty();
    const tb = document.getElementById('themeBtn');
    const showTheme = () => { if (!window.CHTheme) { tb.style.display = 'none'; return; } const m = CHTheme.mode();
      tb.innerHTML = { auto: `🌓<span class="lb"> ${t('Auto')}</span>`, dark: `🌙<span class="lb"> ${t('Night')}</span>`, light: `☀️<span class="lb"> ${t('Day')}</span>` }[m]; };
    showTheme();
    tb.onclick = () => { const r = CHTheme.cycle(); showTheme(); toast(`Display: ${{ auto: 'automatic (dark at night)', dark: 'night mode', light: 'day mode' }[r.mode]}`, false, 2500); };
    const tick = () => { document.getElementById('clock').textContent = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }); };
    tick(); setInterval(tick, 1000);
    if (me) {
      const um = document.getElementById('um');
      document.getElementById('umBtn').onclick = e => { e.stopPropagation(); um.classList.toggle('on'); };
      document.addEventListener('click', () => um.classList.remove('on'));
      document.getElementById('umOut').onclick = async e => { e.preventDefault(); store.set('token', ''); await fetch('/api/logout', { method: 'POST' }); location.href = '/login'; };
      const pin = document.getElementById('umPin');
      if (pin) pin.onclick = async e => {
        e.preventDefault();
        const old = prompt('Current PIN:'); if (old === null) return;
        const nw = prompt(me.role === 'admin' ? 'New password (admins: 8+ characters):' : 'New PIN (4+ characters):'); if (!nw) return;
        if (prompt('Repeat new PIN:') !== nw) return toast('PINs do not match', true);
        try { await api('/api/me/pin', { method: 'POST', body: { old, new: nw } }); toast('PIN changed – please sign in again'); setTimeout(() => location.href = '/login', 1500); }
        catch (err) { toast(err.message, true); }
      };
    }
  }

  // ---- my shift: Start shift / End shift (alerts and push go to the staff on duty) ----------------------------
  let duty = null;
  async function setupDuty() {
    const btn = document.getElementById('dutyBtn'), menu = document.getElementById('dutyMenu');
    try { duty = await api('/api/duty'); } catch { btn.style.display = 'none'; return; }
    const mine = duty.on_duty.find(d => d.username === duty.me);
    btn.innerHTML = mine ? `🟢<span class="lb"> ${t('On duty')}${mine.floor ? ' · ' + t('Floor {f}', { f: esc(mine.floor) }) : ''}</span>` : `⚪<span class="lb"> ${t('Start shift')}</span>`;
    btn.title = mine ? `On duty since ${fmtTime(mine.start_ts)} – tap to end your shift` : 'Start your shift so alerts reach your phone';
    menu.innerHTML = (mine ? `<a href="#" data-end>⏹ ${t('End my shift')}</a><div class="muted" style="padding:4px 12px">${t('Switch floor:')}</div>` : `<div class="muted" style="padding:6px 12px">${t('Start my shift on…')}</div>`) +
      duty.floors.map(f => `<a href="#" data-f="${esc(f)}">${t('Floor {f}', { f: esc(f) })}</a>`).join('') + `<a href="#" data-f="">${t('All floors')}</a>`;
    btn.onclick = e => { e.stopPropagation(); menu.classList.toggle('on'); };
    document.addEventListener('click', () => menu.classList.remove('on'));
    menu.onclick = async e => {
      e.preventDefault(); const a = e.target.closest('a'); if (!a) return;
      try {
        if (a.hasAttribute('data-end')) { await api('/api/duty/end', { method: 'POST' }); toast(t('Shift ended – alerts no longer come to you (unless nobody answers)')); }
        else { await api('/api/duty/start', { method: 'POST', body: { floor: a.dataset.f } }); toast(t('Shift started – alerts will reach you')); }
      } catch (err) { toast(err.message, true); }
      menu.classList.remove('on'); setupDuty(); window.dispatchEvent(new Event('carehub-duty'));
    };
  }

  function toast(text, crit = false, ms = 6000) {
    let w = document.querySelector('.toast-wrap');
    if (!w) { w = document.createElement('div'); w.className = 'toast-wrap'; document.body.appendChild(w); }
    const t = document.createElement('div');
    t.className = 'toast' + (crit ? ' crit' : '');
    t.textContent = text;
    w.appendChild(t);
    setTimeout(() => { t.classList.add('out'); setTimeout(() => t.remove(), 320); }, ms);
  }

  // ---- minimal canvas charts -------------------------------------------------
  function setup(canvas, h) {
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth || canvas.parentElement.clientWidth || 600;
    canvas.width = w * dpr; canvas.height = h * dpr; canvas.style.height = h + 'px';
    const ctx = canvas.getContext('2d'); ctx.scale(dpr, dpr);
    ctx.font = '11px -apple-system,Segoe UI,Roboto,sans-serif';
    return { ctx, w, h };
  }

  // series: [{name, color, points:[[x,y],...]}]; bands: [{from,to,color}] on y; xfmt for labels
  const cssv = (n, d) => (getComputedStyle(document.documentElement).getPropertyValue(n) || '').trim() || d;
  function lineChart(canvas, series, o = {}) {
    const { ctx, w, h } = setup(canvas, o.height || 160);
    const pad = { l: 36, r: 10, t: 10, b: 20 };
    const pts = series.flatMap(s => s.points.filter(p => p[1] !== null && p[1] !== undefined));
    if (!pts.length) { ctx.fillStyle = cssv('--axis', '#98a2b3'); ctx.fillText('No data yet', w / 2 - 30, h / 2); return; }
    const xs = pts.map(p => p[0]), ys = pts.map(p => p[1]);
    let x0 = o.xmin ?? Math.min(...xs), x1 = o.xmax ?? Math.max(...xs);
    let y0 = o.ymin ?? Math.min(...ys), y1 = o.ymax ?? Math.max(...ys);
    if (x1 === x0) x1 = x0 + 1;
    if (y1 - y0 < 4) { y0 -= 2; y1 += 2; }
    const X = x => pad.l + (x - x0) / (x1 - x0) * (w - pad.l - pad.r);
    const Y = y => h - pad.b - (y - y0) / (y1 - y0) * (h - pad.t - pad.b);
    (o.bands || []).forEach(b => {
      const a = Y(Math.min(b.to, y1)), c = Y(Math.max(b.from, y0));
      if (c > a) { ctx.fillStyle = b.color; ctx.fillRect(pad.l, a, w - pad.l - pad.r, c - a); }
    });
    ctx.strokeStyle = cssv('--grid', '#eef0f3'); ctx.fillStyle = cssv('--axis', '#98a2b3'); ctx.lineWidth = 1;
    for (let i = 0; i <= 4; i++) {
      const v = y0 + (y1 - y0) * i / 4, y = Y(v);
      ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
      ctx.fillText(v.toFixed(0), 4, y + 3);
    }
    const xf = o.xfmt || (x => new Date(x * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }));
    for (let i = 0; i <= 4; i++) { const v = x0 + (x1 - x0) * i / 4; const t = xf(v); ctx.fillText(t, Math.min(X(v) - 14, w - 60), h - 5); }
    series.forEach(s => {
      ctx.strokeStyle = s.color; ctx.lineWidth = 1.6; ctx.beginPath();
      let pen = false, last = null;
      s.points.forEach(([x, y]) => {
        if (y === null || y === undefined || (last !== null && x - last > (o.gap || 120))) { pen = false; }
        if (y === null || y === undefined) { last = x; return; }
        if (!pen) { ctx.moveTo(X(x), Y(y)); pen = true; } else ctx.lineTo(X(x), Y(y));
        last = x;
      });
      ctx.stroke();
    });
    if (series.length > 1 || o.legend) {
      let lx = pad.l + 6;
      series.forEach(s => { ctx.fillStyle = s.color; ctx.fillRect(lx, pad.t + 2, 10, 3); ctx.fillStyle = cssv('--legend', '#475467'); ctx.fillText(s.name, lx + 14, pad.t + 7); lx += ctx.measureText(s.name).width + 30; });
    }
  }

  // stacked bars: labels[], stacks: [{name,color,values[]}]
  function barChart(canvas, labels, stacks, o = {}) {
    const { ctx, w, h } = setup(canvas, o.height || 180);
    const pad = { l: 30, r: 8, t: 18, b: 34 };
    const totals = labels.map((_, i) => stacks.reduce((a, s) => a + (s.values[i] || 0), 0));
    const max = Math.max(1, ...totals);
    if (!labels.length) { ctx.fillStyle = cssv('--axis', '#98a2b3'); ctx.fillText('No data for this period', w / 2 - 50, h / 2); return; }
    const bw = (w - pad.l - pad.r) / labels.length;
    ctx.fillStyle = cssv('--axis', '#98a2b3');
    for (let i = 0; i <= 3; i++) { const v = max * i / 3, y = h - pad.b - v / max * (h - pad.t - pad.b); ctx.fillText(Math.round(v), 4, y + 3); ctx.strokeStyle = cssv('--grid', '#eef0f3'); ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke(); }
    labels.forEach((lab, i) => {
      let base = h - pad.b;
      stacks.forEach(s => {
        const v = s.values[i] || 0, bh = v / max * (h - pad.t - pad.b);
        ctx.fillStyle = s.color; ctx.fillRect(pad.l + i * bw + bw * .15, base - bh, bw * .7, bh); base -= bh;
      });
      ctx.save(); ctx.fillStyle = cssv('--axis', '#667085'); ctx.translate(pad.l + i * bw + bw / 2, h - pad.b + 6); ctx.rotate(labels.length > 12 ? -0.6 : 0);
      ctx.textAlign = labels.length > 12 ? 'right' : 'center'; ctx.fillText(String(lab).slice(0, 18), 0, 8); ctx.restore();
    });
    let lx = pad.l;
    stacks.forEach(s => { ctx.fillStyle = s.color; ctx.fillRect(lx, 4, 10, 8); ctx.fillStyle = cssv('--legend', '#475467'); ctx.fillText(s.name, lx + 14, 12); lx += ctx.measureText(s.name).width + 30; });
  }

  // ---- installable app + notifications ---------------------------------------
  if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => { });
  async function notify(title, body, url = '/', urgent = false) {
    if (!('Notification' in window) || Notification.permission !== 'granted') return;
    const opts = { body, tag: title, renotify: true, requireInteraction: urgent, icon: '/icon-192.png', badge: '/icon-192.png',
      vibrate: urgent ? [400, 150, 400, 150, 400] : [200], data: { url } };
    try { const reg = await navigator.serviceWorker.ready; await reg.showNotification(title, opts); }
    catch { try { new Notification(title, opts); } catch { } }
  }

  // ---- Web Push: alerts while the app is closed (needs HTTPS; iPhone: only from the home-screen app) ----------
  // service worker can be missing/slow (private mode, some in-app browsers): never wait for it forever
  const swReady = (ms = 4000) => Promise.race([navigator.serviceWorker.ready, new Promise((_, rej) => setTimeout(() => rej(new Error('Service worker not available in this browser')), ms))]);
  const pushSupported = () => 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window && window.isSecureContext;
  async function pushState() {
    if (!pushSupported()) return 'unsupported';
    let info; try { info = await api('/api/push'); } catch { return 'unavailable'; }
    if (!info.available) return 'unavailable';
    let reg; try { reg = await swReady(); } catch { return 'unsupported'; }
    const sub = await reg.pushManager.getSubscription();
    return sub && Notification.permission === 'granted' ? 'on' : 'off';
  }
  async function enablePush() {
    if (!pushSupported()) throw new Error(window.isSecureContext ? 'This browser cannot receive push alerts' +
      (/iPhone|iPad/.test(navigator.userAgent) ? ' – on iPhone add CareHub to the Home Screen first and open it from there' : '')
      : 'Push alerts need HTTPS – open CareHub via https://');
    if (await Notification.requestPermission() !== 'granted') throw new Error('Notifications blocked – allow them in the browser settings');
    const info = await api('/api/push');
    if (!info.available) throw new Error('Web Push is not available on this server');
    const key = Uint8Array.from(atob(info.public_key.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - info.public_key.length % 4) % 4)), c => c.charCodeAt(0));
    const reg = await swReady(8000);
    let sub = await reg.pushManager.getSubscription();
    if (sub && sub.options && sub.options.applicationServerKey &&
        btoa(String.fromCharCode(...new Uint8Array(sub.options.applicationServerKey))) !== btoa(String.fromCharCode(...key))) { await sub.unsubscribe(); sub = null; }
    sub = sub || await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
    await api('/api/push/subscribe', { method: 'POST', body: sub.toJSON() });
    return api('/api/push/test', { method: 'POST', body: { endpoint: sub.endpoint } });
  }

  // resident photos: staff-only image URL (cookie auth, same origin) and on-device resize before upload
  const photoUrl = (roomId, v) => `/api/rooms/${encodeURIComponent(roomId)}/photo?v=${encodeURIComponent(v || '')}`;
  function avatar(r, size = 30) {
    return r && r.photo ? `<img class="avatar" src="${photoUrl(r.id, r.photo)}" alt="" width="${size}" height="${size}" loading="lazy" style="width:${size}px;height:${size}px">` : '';
  }
  function resizePhoto(file, px = 320) {          // centre square crop -> small JPEG data URL (~20-40 kB)
    return new Promise((resolve, reject) => {
      const img = new Image(), url = URL.createObjectURL(file);
      img.onload = () => {
        const s = Math.min(img.width, img.height), c = document.createElement('canvas');
        c.width = c.height = px;
        c.getContext('2d').drawImage(img, (img.width - s) / 2, (img.height - s) / 2, s, s, 0, 0, px, px);
        URL.revokeObjectURL(url); resolve(c.toDataURL('image/jpeg', 0.82));
      };
      img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('That file is not a picture')); };
      img.src = url;
    });
  }

  return { api, identify, notify, alertAction, pushState, enablePush, closeDialog, t, alertText, photoUrl, avatar, resizePhoto, get me() { return me; }, store, esc, js, fmtTime, fmtDT, fmtNum, ago, dur, header, toast, lineChart, barChart };
})();
