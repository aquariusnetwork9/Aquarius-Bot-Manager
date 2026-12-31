/* Cam Wall: several bots' textured 3D views (control/view3d.html?wall=1) in a grid, like a security-camera monitor.
 *
 * Each camera is an iframe of the normal 3D view in "wall" mode: it hides its own HUD and buttons, can be frame-rate
 * capped, and posts its position / dimension / health to this page twice a second, which draws the overlays.
 * Cameras are re-arranged with CSS `order` only, never by moving the iframes in the DOM (moving one reloads it).
 * The layout, overlay choices and saved layouts live in this browser's localStorage.
 * The renderer is the same one as the dashboard's POV tab, so blocks look the same: every block uses its blockstate's
 * first model variant (no random texture rotations), and flowers/grass have no random offset.
 */
(function () {
  'use strict';
  var $ = function (id) { return document.getElementById(id); };
  var MAX = 16;                                         // browsers allow ~16 live WebGL contexts per page
  var KEY = 'abm.camwall.v1', LKEY = 'abm.camwall.layouts.v1';
  var OVS = ['name', 'ign', 'coords', 'dim', 'hp', 'status', 'clock'];
  var esc = function (s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); };

  // ------------------------------------------------------------------------------------------- state
  function blankSlots() { var a = []; for (var i = 0; i < MAX; i++) a.push(null); return a; }
  var S = null, firstRun = false;
  try { S = JSON.parse(localStorage.getItem(KEY) || 'null'); } catch (_) { S = null; }
  if (!S || !Array.isArray(S.slots)) {
    firstRun = true;
    S = { cols: 3, rows: 3, slots: blankSlots(), ov: {}, r: 48, fps: 20, ents: true, hideTop: false };
    OVS.forEach(function (k) { S.ov[k] = true; });
  }
  while (S.slots.length < MAX) S.slots.push(null);
  S.slots = S.slots.slice(0, MAX).map(function (s) { return s && s.inst ? { inst: String(s.inst), cam: s.cam || '1st' } : null; });
  S.cols = clamp(S.cols, 1, 4); S.rows = clamp(S.rows, 1, 4);
  function clamp(v, a, b) { v = +v || a; return Math.max(a, Math.min(b, v)); }
  function save() { try { localStorage.setItem(KEY, JSON.stringify(S)); } catch (_) {} }
  function layouts() { try { return JSON.parse(localStorage.getItem(LKEY) || '{}') || {}; } catch (_) { return {}; } }
  function saveLayouts(l) { try { localStorage.setItem(LKEY, JSON.stringify(l)); } catch (_) {} }

  var ROWS = {};          // bot name -> /api/instances row
  var FEED = {};          // bot name -> true once its proxy answered /viewer/blocks with block data
  var tiles = {};         // bot name -> tile record
  var empties = {};       // slot index -> empty-slot element
  var focus = null;       // bot name shown big, or null

  function toast(t) { var e = $('toast'); e.textContent = t; e.style.display = 'block'; clearTimeout(toast.t); toast.t = setTimeout(function () { e.style.display = 'none'; }, 2600); }

  // ------------------------------------------------------------------------------------------- bot list + feed probe
  function loadRows() {
    return fetch('/api/instances', { credentials: 'same-origin', cache: 'no-store' }).then(function (r) {
      if (r.status === 401) { location.href = '/'; throw new Error('login'); }
      return r.json();
    }).then(function (j) {
      var m = {};
      (j.instances || []).forEach(function (row) { if (row && row.name && !row.controller) m[row.name] = row; });
      ROWS = m;
      Object.keys(tiles).forEach(function (n) { paintOverlay(tiles[n]); });
      return m;
    }).catch(function () { return ROWS; });
  }
  function probe(name) {
    if (FEED[name]) return Promise.resolve(true);
    return fetch('/api/instances/' + encodeURIComponent(name) + '/viewer/blocks?r=16&yb=16&ya=16', { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) { var ok = r.ok && (r.headers.get('Content-Type') || '').indexOf('octet-stream') >= 0; if (ok) FEED[name] = true; return ok; })
      .catch(function () { return false; });
  }
  function rowState(row) {
    if (!row) return { k: 'gone', txt: 'Not found', col: 'var(--bad)' };
    if (row.status !== 'running') return { k: 'off', txt: row.status === 'crashed' ? 'Crashed' : 'Stopped', col: 'var(--bad)' };
    var c = row.conn || {};
    if (c.state === 'in-queue') return { k: 'queue', txt: 'In queue' + (c.queue ? ' #' + c.queue : ''), col: 'var(--warn)' };
    if (c.state === 'online') return { k: 'on', txt: 'Online', col: 'var(--ok)' };
    if (c.state === 'offline') return { k: 'disc', txt: 'Not connected', col: '#9aa3ad' };
    return { k: 'other', txt: c.state ? String(c.state).replace(/-/g, ' ') : 'Running', col: 'var(--dim)' };
  }

  // ------------------------------------------------------------------------------------------- tiles
  // 0 = uncapped, and the tile then gets the smooth live stream (see view3d.js feedMode): only the camera shown big,
  // or the only camera on the wall. All others are capped ("Full" = 60) and poll, so they don't use up connections.
  function tileFps(name) { return name === focus || Object.keys(tiles).length === 1 ? 0 : (focus ? 2 : (S.fps || 60)); }
  function camUrl(t) {
    return '/control/view3d.html?wall=1&inst=' + encodeURIComponent(t.name) + '&cam=' + encodeURIComponent(t.slot.cam || '1st') +
      '&r=' + S.r + '&fps=' + tileFps(t.name) + (S.ents ? '' : '&ents=0');
  }
  function send(t, m) {
    if (!t.frame || !t.frame.contentWindow) return;
    m.abmWall = 1;
    try { t.frame.contentWindow.postMessage(m, location.origin); } catch (_) {}
  }
  function pushSettings(t) { send(t, { fps: tileFps(t.name), r: S.r, ents: S.ents, cam: t.slot.cam || '1st' }); }

  function makeTile(name, slot) {
    var el = document.createElement('div');
    el.className = 'tile';
    el.innerHTML =
      '<div class="ov tl"></div><div class="ov tr"></div><div class="ov bl"></div>' +
      '<div class="tools">' +
      '<button class="handle" draggable="true" title="Drag onto another camera to swap places">⠿ Move</button>' +
      '<button data-cam="1st" title="First person">1st</button><button data-cam="3rd" title="Third person">3rd</button>' +
      '<button data-cam="orbit" title="Orbit (or just drag the view)">Orbit</button>' +
      '<button data-act="reset" title="Reset the orbit camera">⟲</button>' +
      '<button data-act="focus" title="Make this camera big (Esc to go back)">⛶</button>' +
      '<button data-act="remove" title="Take this camera off the wall">✕</button>' +
      '</div>';
    var t = { name: name, slot: slot, el: el, frame: null, info: null, probing: false, retry: 0 };
    el.querySelectorAll('.tools [data-cam]').forEach(function (b) {
      b.onclick = function () { t.slot.cam = b.dataset.cam; save(); send(t, { cam: t.slot.cam }); paintTools(t); };
    });
    el.querySelector('[data-act=reset]').onclick = function () { send(t, { reset: 1, cam: 'orbit' }); t.slot.cam = 'orbit'; save(); paintTools(t); };
    el.querySelector('[data-act=focus]').onclick = function () { setFocus(focus === name ? null : name); };
    el.querySelector('[data-act=remove]').onclick = function () {
      var i = S.slots.indexOf(t.slot); if (i >= 0) S.slots[i] = null;
      save(); render();
    };
    wireDrag(el, el.querySelector('.handle'), function () { return S.slots.indexOf(t.slot); });
    tiles[name] = t;
    paintTools(t);
    startFeed(t);
    return t;
  }
  var nextStart = 0;                                  // cameras start ~0.4 s apart, so 9 don't all load the 16 MB models at once
  function startFeed(t) {
    if (t.frame || t.probing) return;
    t.probing = true;
    probe(t.name).then(function (ok) {
      var now = Date.now(), at = Math.max(now, nextStart);
      if (ok) nextStart = at + 400;
      return new Promise(function (res) { setTimeout(function () { res(ok); }, at - now); });
    }).then(function (ok) {
      t.probing = false;
      if (tiles[t.name] !== t) return;                 // removed meanwhile
      if (ok) {
        var f = document.createElement('iframe');
        f.title = t.name + ' camera';
        f.src = camUrl(t);
        f.addEventListener('load', function () { pushSettings(t); t.loadedAt = Date.now(); t.lastMsg = 0; });
        t.el.insertBefore(f, t.el.firstChild);
        t.frame = f;
      } else {
        clearTimeout(t.retry);
        t.retry = setTimeout(function () { if (tiles[t.name] === t) startFeed(t); }, 20000);   // it may just be offline now
      }
      paintOverlay(t);
    });
  }
  function dropTile(t) {
    clearTimeout(t.retry);
    if (t.frame) t.frame.src = 'about:blank';           // stop its world polling + stream before removing
    t.el.remove();
    delete tiles[t.name];
  }
  function paintTools(t) {
    t.el.querySelectorAll('.tools [data-cam]').forEach(function (b) { b.classList.toggle('on', b.dataset.cam === (t.slot.cam || '1st')); });
    t.el.querySelector('[data-act=focus]').classList.toggle('on', focus === t.name);
  }
  function dimTag(d) {
    d = String(d || '').toLowerCase();
    if (!d) return '';
    if (d.indexOf('nether') >= 0) return '<span class="dimtag ne">Nether</span>';
    if (d.indexOf('end') >= 0) return '<span class="dimtag en">End</span>';
    return '<span class="dimtag ow">Overworld</span>';
  }
  function paintOverlay(t) {
    var row = ROWS[t.name], st = rowState(row), info = t.info || {}, ov = S.ov;
    var tl = [];
    if (ov.name) tl.push('<div class="nm">' + esc(t.name) + '</div>');
    if (ov.ign && row && row.mc_user) tl.push('<div class="ign">' + esc(row.mc_user) + '</div>');
    t.el.querySelector('.tl').innerHTML = tl.join('');
    var tr = [];
    if (ov.status) tr.push('<span class="badge"><span class="d" style="background:' + st.col + '"></span>' + esc(st.txt) + '</span>');
    if (ov.clock) tr.push('<div class="clock" data-clock></div>');
    t.el.querySelector('.tr').innerHTML = tr.join('');
    var bl = [];
    if ((ov.coords && info.pos) || (ov.dim && info.dim)) {
      bl.push('<div>' + (ov.coords && info.pos ? '<span class="coordv">' + info.pos.map(function (v) { return Math.floor(v); }).join(' ') + '</span>' : '') + (ov.dim ? dimTag(info.dim) : '') + '</div>');
    }
    if (ov.hp && info.health != null) bl.push('<div class="hpbar"><span>❤ ' + Math.round(+info.health) + '</span>' + (info.food != null ? '<span>🍗 ' + Math.round(+info.food) + '</span>' : '') + '</div>');
    t.el.querySelector('.bl').innerHTML = bl.join('');
    // full-tile shade: why this camera has no live picture
    var shade = '', sub = '';
    if (!t.frame) {
      if (t.probing) { shade = 'CONNECTING'; sub = ''; }
      else if (st.k === 'off' || st.k === 'gone') { shade = 'OFFLINE'; sub = st.k === 'gone' ? 'This bot is no longer in ABM.' : 'The bot is ' + st.txt.toLowerCase() + '.'; }
      else { shade = 'NO 3D FEED'; sub = 'This bot\'s proxy has no textured 3D view. It needs an AquariusProxy build with the 3D viewer.'; }
    } else if (st.k === 'off' || st.k === 'gone') { shade = 'OFFLINE'; sub = 'The bot is ' + st.txt.toLowerCase() + '.'; }
    else if (st.k === 'disc') { shade = 'NOT CONNECTED'; sub = 'The proxy is running, but the bot is not on the server.'; }
    else if (st.k === 'queue') { shade = 'IN QUEUE'; sub = (row.conn && row.conn.queue ? 'Position ' + row.conn.queue : 'Waiting in the server queue'); }
    else if (t.info && !t.info.live && (t.info.err || t.wasLive)) { shade = 'NO SIGNAL'; sub = t.info.err || 'No world data from the bot right now.'; }
    var sh = t.el.querySelector('.shade');
    if (shade) {
      if (!sh) { sh = document.createElement('div'); t.el.insertBefore(sh, t.el.querySelector('.ov')); }
      sh.className = 'shade' + (shade === 'NO SIGNAL' || shade === 'OFFLINE' ? ' nosig' : '');
      sh.innerHTML = '<b>' + esc(shade) + '</b>' + (sub ? '<span>' + esc(sub) + '</span>' : '');
    } else if (sh) sh.remove();
    tickClock();
  }
  function tickClock() {
    var d = new Date(), s = d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) + ' ' + d.toLocaleTimeString(undefined, { hour12: false });
    document.querySelectorAll('[data-clock]').forEach(function (e) { e.textContent = s; });
  }
  setInterval(tickClock, 1000);

  addEventListener('message', function (e) {
    if (e.origin !== location.origin) return;
    var m = e.data;
    if (!m || m.abmCam !== 1) return;
    if (m.key === 'Escape') { if (focus) setFocus(null); return; }
    var names = Object.keys(tiles);
    for (var i = 0; i < names.length; i++) {
      var t = tiles[names[i]];
      if (t.frame && t.frame.contentWindow === e.source) {
        t.info = m; t.lastMsg = Date.now();
        if (m.live) t.wasLive = true;
        if (m.cam && m.cam !== t.slot.cam) { t.slot.cam = m.cam; save(); paintTools(t); }   // dragging switches it to orbit
        paintOverlay(t);
        return;
      }
    }
  });

  // ------------------------------------------------------------------------------------------- empty slots + picker
  function makeEmpty(i) {
    var el = document.createElement('div');
    el.className = 'tile empty';
    el.innerHTML = '<span class="slotno">' + (i + 1) + '</span><button class="add">＋ Add camera</button>';
    el.querySelector('.add').onclick = function (ev) { openPicker(ev.currentTarget, +el.dataset.slot); };
    wireDrag(el, null, function () { return +el.dataset.slot; });
    empties[i] = el;
    return el;
  }
  var pickSlot = -1;
  function openPicker(anchor, slot) {
    pickSlot = slot;
    var p = $('picker'), r = anchor.getBoundingClientRect();
    p.style.left = Math.max(8, Math.min(innerWidth - 310, r.left + r.width / 2 - 150)) + 'px';
    p.style.top = Math.max(52, Math.min(innerHeight - 320, r.bottom + 6)) + 'px';
    p.classList.add('open');
    $('pickQ').value = '';
    paintPicker();
    setTimeout(function () { $('pickQ').focus(); }, 0);
    loadRows().then(function () {
      paintPicker();
      Object.keys(ROWS).forEach(function (n) {
        if (FEED[n] === undefined && ROWS[n].status === 'running') probe(n).then(function (ok) { if (!ok) FEED[n] = false; paintPicker(); });
      });
    });
  }
  function closePicker() { $('picker').classList.remove('open'); pickSlot = -1; }
  function paintPicker() {
    var q = $('pickQ').value.trim().toLowerCase();
    var on = {}; S.slots.forEach(function (s) { if (s) on[s.inst] = 1; });
    var names = Object.keys(ROWS).filter(function (n) {
      return !q || n.toLowerCase().indexOf(q) >= 0 || String(ROWS[n].mc_user || '').toLowerCase().indexOf(q) >= 0;
    });
    var score = function (n) { return on[n] ? 3 : FEED[n] ? 0 : ROWS[n].status === 'running' ? 1 : 2; };
    names.sort(function (a, b) { return score(a) - score(b) || a.localeCompare(b); });
    $('pickList').innerHTML = names.length ? names.map(function (n) {
      var row = ROWS[n], st = rowState(row);
      var note = on[n] ? 'on the wall' : FEED[n] ? '3D ✓' : FEED[n] === false ? 'no 3D feed' : row.status !== 'running' ? st.txt.toLowerCase() : 'checking…';
      return '<div class="it' + (on[n] ? ' dis' : '') + '" data-n="' + esc(n) + '"><span class="d" style="background:' + st.col + '"></span>' +
        '<span>' + esc(n) + (row.mc_user ? ' <span style="color:var(--dim)">' + esc(row.mc_user) + '</span>' : '') + '</span><small>' + esc(note) + '</small></div>';
    }).join('') : '<div class="hint" style="padding:8px">No bots found.</div>';
    $('pickList').querySelectorAll('.it:not(.dis)').forEach(function (it) {
      it.onclick = function () {
        if (pickSlot < 0) return;
        S.slots[pickSlot] = { inst: it.dataset.n, cam: '1st' };
        save(); closePicker(); render();
      };
    });
  }
  $('pickQ').oninput = paintPicker;
  $('pickQ').onkeydown = function (e) {
    if (e.key === 'Escape') closePicker();
    if (e.key === 'Enter') { var f = $('pickList').querySelector('.it:not(.dis)'); if (f) f.click(); }
  };
  document.addEventListener('mousedown', function (e) {
    if (!$('picker').contains(e.target) && !(e.target.classList && e.target.classList.contains('add'))) closePicker();
    document.querySelectorAll('.menu.open').forEach(function (m) { if (!m.parentNode.contains(e.target)) m.classList.remove('open'); });
  });

  // ------------------------------------------------------------------------------------------- re-arranging (drag & drop)
  var dragFrom = -1;
  function wireDrag(el, handle, slotOf) {
    if (handle) {
      handle.addEventListener('dragstart', function (e) {
        dragFrom = slotOf();
        e.dataTransfer.effectAllowed = 'move';
        try { e.dataTransfer.setData('text/plain', String(dragFrom)); e.dataTransfer.setDragImage(el, 40, 20); } catch (_) {}
        document.body.classList.add('dnd');
        el.classList.add('dragging');
      });
      handle.addEventListener('dragend', function () {
        dragFrom = -1; document.body.classList.remove('dnd'); el.classList.remove('dragging');
        document.querySelectorAll('.droptgt').forEach(function (x) { x.classList.remove('droptgt'); });
      });
    }
    el.addEventListener('dragover', function (e) { if (dragFrom < 0) return; e.preventDefault(); e.dataTransfer.dropEffect = 'move'; el.classList.add('droptgt'); });
    el.addEventListener('dragleave', function (e) { if (!el.contains(e.relatedTarget)) el.classList.remove('droptgt'); });
    el.addEventListener('drop', function (e) {
      e.preventDefault(); el.classList.remove('droptgt');
      var to = slotOf(), from = dragFrom;
      if (from < 0 || to < 0 || from === to) return;
      var a = S.slots[from]; S.slots[from] = S.slots[to]; S.slots[to] = a;
      save(); render();
    });
  }
  // while dragging, iframes would swallow the drag events: let them pass through to the tiles
  var dndStyle = document.createElement('style');
  dndStyle.textContent = 'body.dnd .tile iframe,body.dnd .tile .tools button:not(.handle){pointer-events:none}';
  document.head.appendChild(dndStyle);

  // ------------------------------------------------------------------------------------------- layout
  function setFocus(name) {
    focus = name;
    Object.keys(tiles).forEach(function (n) {
      var t = tiles[n];
      t.el.classList.toggle('focus', n === focus);
      send(t, { fps: tileFps(n) });
      paintTools(t);
    });
  }
  function render() {
    var n = S.cols * S.rows, wall = $('wall');
    wall.style.gridTemplateColumns = 'repeat(' + S.cols + ',minmax(0,1fr))';
    wall.style.gridTemplateRows = 'repeat(' + S.rows + ',minmax(0,1fr))';
    var want = {};
    for (var i = 0; i < n; i++) if (S.slots[i]) want[S.slots[i].inst] = S.slots[i];
    Object.keys(tiles).forEach(function (k) { if (!want[k] || tiles[k].slot !== want[k]) { if (!want[k]) dropTile(tiles[k]); else tiles[k].slot = want[k]; } });
    Object.keys(empties).forEach(function (k) { if (+k >= n || S.slots[+k]) { empties[k].remove(); delete empties[k]; } });
    var seen = {};
    for (var j = 0; j < n; j++) {
      var s = S.slots[j], el;
      if (s && !seen[s.inst]) {
        seen[s.inst] = 1;
        var t = tiles[s.inst] || makeTile(s.inst, s);
        el = t.el;
        paintTools(t); paintOverlay(t);
      } else {
        if (s) S.slots[j] = null;                     // the same bot twice: keep the first
        el = empties[j] || makeEmpty(j);
        el.dataset.slot = j;
      }
      el.style.order = j;
      if (el.parentNode !== wall) wall.appendChild(el);
    }
    if (focus && !tiles[focus]) focus = null;
    setFocus(focus);
    var c = Object.keys(tiles).length;
    $('count').textContent = c + (c === 1 ? ' camera' : ' cameras');
  }

  // ------------------------------------------------------------------------------------------- top bar
  function opts(sel, v) { for (var i = 1; i <= 4; i++) sel.insertAdjacentHTML('beforeend', '<option value="' + i + '">' + i + '</option>'); sel.value = v; }
  opts($('cols'), S.cols); opts($('rows'), S.rows);
  function gridChange() {
    var oldN = S.cols * S.rows;
    S.cols = +$('cols').value; S.rows = +$('rows').value;
    var n = S.cols * S.rows;
    if (n < oldN) {                                   // shrinking: slide cameras from the cut slots into free visible ones
      for (var i = n; i < MAX; i++) {
        if (!S.slots[i]) continue;
        var free = S.slots.indexOf(null);
        if (free >= 0 && free < n) { S.slots[free] = S.slots[i]; S.slots[i] = null; }
      }
      var hidden = S.slots.slice(n).filter(Boolean).length;
      if (hidden) toast(hidden + (hidden === 1 ? ' camera is' : ' cameras are') + ' hidden by the smaller grid; make it bigger to get ' + (hidden === 1 ? 'it' : 'them') + ' back.');
    }
    save(); render();
  }
  $('cols').onchange = gridChange; $('rows').onchange = gridChange;

  $('radius').value = String(S.r);
  $('radius').onchange = function () { S.r = +this.value; save(); Object.keys(tiles).forEach(function (k) { send(tiles[k], { r: S.r }); }); };
  $('fps').value = String(S.fps);
  $('fps').onchange = function () { S.fps = +this.value; save(); setFocus(focus); };
  $('ents').checked = !!S.ents;
  $('ents').onchange = function () { S.ents = this.checked; save(); Object.keys(tiles).forEach(function (k) { send(tiles[k], { ents: S.ents }); }); };

  function paintOvMenu() { document.querySelectorAll('[data-ov]').forEach(function (c) { c.checked = !!S.ov[c.dataset.ov]; }); }
  document.querySelectorAll('[data-ov]').forEach(function (c) {
    c.onchange = function () { S.ov[c.dataset.ov] = c.checked; save(); Object.keys(tiles).forEach(function (k) { paintOverlay(tiles[k]); }); };
  });
  function setAllOv(v) { OVS.forEach(function (k) { S.ov[k] = v; }); save(); paintOvMenu(); Object.keys(tiles).forEach(function (k) { paintOverlay(tiles[k]); }); }
  $('ovAll').onclick = function () { setAllOv(true); };
  $('ovNone').onclick = function () { setAllOv(false); };
  paintOvMenu();
  function menu(btn, m) { $(btn).onclick = function () { var o = $(m).classList.contains('open'); document.querySelectorAll('.menu.open').forEach(function (x) { x.classList.remove('open'); }); if (!o) { $(m).classList.add('open'); if (m === 'layoutsMenu') paintLayouts(); } }; }
  menu('ovBtn', 'ovMenu'); menu('layoutsBtn', 'layoutsMenu');

  function paintLayouts() {
    var l = layouts(), names = Object.keys(l).sort();
    $('layoutList').innerHTML = names.length ? names.map(function (n) {
      var c = (l[n].slots || []).filter(Boolean).length;
      return '<div class="row"><button class="btn" data-load="' + esc(n) + '" style="flex:1;text-align:left">' + esc(n) +
        ' <span style="color:var(--dim)">' + l[n].cols + '×' + l[n].rows + ', ' + c + '</span></button><button class="btn" data-del="' + esc(n) + '" title="Delete">✕</button></div>';
    }).join('') : '<div class="hint">No saved layouts yet.</div>';
    $('layoutList').querySelectorAll('[data-load]').forEach(function (b) {
      b.onclick = function () {
        var x = layouts()[b.dataset.load]; if (!x) return;
        S.cols = clamp(x.cols, 1, 4); S.rows = clamp(x.rows, 1, 4);
        S.slots = blankSlots();
        (x.slots || []).slice(0, MAX).forEach(function (s, i) { S.slots[i] = s && s.inst ? { inst: s.inst, cam: s.cam || '1st' } : null; });
        $('cols').value = S.cols; $('rows').value = S.rows;
        save(); render(); $('layoutsMenu').classList.remove('open');
        toast('Loaded “' + b.dataset.load + '”');
      };
    });
    $('layoutList').querySelectorAll('[data-del]').forEach(function (b) {
      b.onclick = function () { var x = layouts(); delete x[b.dataset.del]; saveLayouts(x); paintLayouts(); };
    });
  }
  $('layoutSave').onclick = function () {
    var n = $('layoutName').value.trim();
    if (!n) { $('layoutName').focus(); return; }
    var x = layouts();
    x[n] = { cols: S.cols, rows: S.rows, slots: S.slots.map(function (s) { return s ? { inst: s.inst, cam: s.cam } : null; }) };
    saveLayouts(x); $('layoutName').value = ''; paintLayouts(); toast('Saved “' + n + '”');
  };
  $('layoutName').onkeydown = function (e) { if (e.key === 'Enter') $('layoutSave').click(); };

  function setTopHidden(v) { S.hideTop = v; save(); document.body.classList.toggle('hidetop', v); }
  $('hideTop').onclick = function () { setTopHidden(true); };
  $('showtop').onclick = function () { setTopHidden(false); };
  setTopHidden(!!S.hideTop);
  $('fs').onclick = function () {
    if (document.fullscreenElement) document.exitFullscreen(); else document.documentElement.requestFullscreen().catch(function () {});
  };
  addEventListener('keydown', function (e) {
    if (e.target && /INPUT|SELECT|TEXTAREA/.test(e.target.tagName)) return;
    if (e.key === 'Escape' && focus) setFocus(null);
    var k = +e.key;                                   // 1-9: make that camera big
    if (k >= 1 && k <= 9 && !e.ctrlKey && !e.metaKey && !e.altKey) {
      var s = S.slots[k - 1];
      if (s && tiles[s.inst] && k <= S.cols * S.rows) setFocus(focus === s.inst ? null : s.inst);
    }
  });

  // ------------------------------------------------------------------------------------------- start
  loadRows().then(function () {
    if (firstRun) {                                   // fill the wall with the bots that have a 3D feed
      var names = Object.keys(ROWS).filter(function (n) { return ROWS[n].status === 'running'; }).sort();
      Promise.all(names.map(function (n) { return probe(n).then(function (ok) { return ok ? n : null; }); })).then(function (ok) {
        ok = ok.filter(Boolean).slice(0, 9);
        var c = ok.length;
        S.cols = c <= 1 ? 1 : c <= 4 ? 2 : 3;
        S.rows = c <= 2 ? 1 : c <= 4 ? 2 : c <= 6 ? 2 : 3;
        if (c === 3) { S.cols = 3; S.rows = 1; }
        ok.forEach(function (n, i) { S.slots[i] = { inst: n, cam: '1st' }; });
        $('cols').value = S.cols; $('rows').value = S.rows;
        save(); render();
      });
    } else render();
  });
  render();
  setInterval(loadRows, 10000);
  document.addEventListener('visibilitychange', function () {   // hidden tabs throttle timers: don't count that as quiet
    Object.keys(tiles).forEach(function (k) { if (tiles[k].frame) tiles[k].loadedAt = Date.now(); });
  });
  setInterval(function () {                           // a camera page that never started (its script failed to load): reload it
    if (document.hidden) return;
    Object.keys(tiles).forEach(function (k) {
      var t = tiles[k];
      if (t.frame && t.loadedAt && !t.lastMsg && Date.now() - t.loadedAt > 45000) { t.loadedAt = 0; t.frame.src = camUrl(t); }
    });
  }, 5000);
})();
