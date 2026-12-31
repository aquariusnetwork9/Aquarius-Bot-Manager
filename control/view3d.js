/* Textured 3D bot view (test).
 *
 * Data:  /api/instances/<bot>/viewer/blocks  (AquariusProxy /viewer/blocks: raw block-state ids around the bot,
 *        section-aligned, deflated, 204 when unchanged)          — polled ~1 s
 *        /api/instances/<bot>/viewer/stream  (SSE ~20 Hz pose + entities)
 *        /mcassets/<ver>/models.json, textures.json              — baked from that version's client jar; <ver> is
 *        ?ver=, else the bot's own Minecraft version (/viewer/mcver), else 1.21.4
 * Meshing runs in a worker, one mesh per 16^3 section; only sections whose blocks (or border) changed are rebuilt.
 * Plain WebGL1, no external libraries.
 */
(function () {
  'use strict';
  var INST = new URLSearchParams(location.search).get('inst') || '';
  var SCHEM = new URLSearchParams(location.search).get('schem') || '';
  var VER = new URLSearchParams(location.search).get('ver') || '1.21.4';
  var VER_GIVEN = !!new URLSearchParams(location.search).get('ver');
  var ATLAS = 2048, SLOT = 16, PER_ROW = 64, WHITE_SLOT = PER_ROW * PER_ROW - 1;   // block slots: top-left 1024 px
  var $ = function (id) { return document.getElementById(id); };
  document.title = SCHEM ? SCHEM + ' — 3D preview' : INST + ' — textured 3D';
  if (SCHEM) document.body.classList.add('schem');
  var EMBED = new URLSearchParams(location.search).get('embed') === '1';
  // Cam Wall tile (control/camwall.html): no HUD/buttons/crosshair (the wall draws its own overlays), an optional
  // frame-rate cap (?fps=N) so many tiles share one GPU, and a postMessage link to the wall page (see wallLink below).
  var WALL = !SCHEM && new URLSearchParams(location.search).get('wall') === '1';
  if (WALL) { EMBED = true; document.body.classList.add('wall'); }
  if (EMBED) {
    document.body.classList.add('embed');
    $('full').onclick = function () {
      window.open('/control/view3d.html?inst=' + encodeURIComponent(INST) + (SCHEM ? '&schem=' + encodeURIComponent(SCHEM) + '&ver=' + encodeURIComponent(VER) : ''), '_blank', 'noopener');
    };
  }
  if (!INST) { $('msg').textContent = 'Missing ?inst=<bot name>'; return; }

  // ------------------------------------------------------------------------------------------- worker (mesher)
  function workerMain() {
    var ATLAS = 2048, SLOT = 16, PER_ROW = 64;
    var BEK = null;              // state id -> 1 when the block is drawn as a block entity (chest...)
    var M = null, STATE = null, FLAGS = null, TINT = null, MODELS = null, WATER_T = 0, LAVA_T = 0;
    var box = null;              // {ox,oy,oz,sx,sy,sz,st:Int32Array (state per block)}
    var GHOST = null;            // schematic being built: {ox,oy,oz,sx,sy,sz,st} in this bundle's state ids
    var BLK = null, AIRB = {};   // state id -> block index (block name), and the air-like block indexes
    var sigs = {};               // section key -> signature
    // dirs: 0 down 1 up 2 north 3 south 4 west 5 east
    var DIR = [[0, -1, 0], [0, 1, 0], [0, 0, -1], [0, 0, 1], [-1, 0, 0], [1, 0, 0]];
    var AO = [0.42, 0.62, 0.82, 1.0];

    function at(x, y, z) {       // world coords -> state id (0 outside the box)
      var b = box, lx = x - b.ox, ly = y - b.oy, lz = z - b.oz;
      if (lx < 0 || ly < 0 || lz < 0 || lx >= b.sx || ly >= b.sy || lz >= b.sz) return 0;
      return b.st[(ly * b.sz + lz) * b.sx + lx];
    }
    function occ(x, y, z) { var s = at(x, y, z); return s && (FLAGS[s] & 1) ? 1 : 0; }
    function uvx(t, u) { return ((t % PER_ROW) * SLOT + Math.min(Math.max(u, 0.002), 0.998) * SLOT) / ATLAS; }
    function uvy(t, v) { return ((Math.floor(t / PER_ROW)) * SLOT + Math.min(Math.max(v, 0.002), 0.998) * SLOT) / ATLAS; }

    function Buf() { this.a = new Float32Array(4096); this.n = 0; }
    Buf.prototype.push8 = function (x, y, z, u, v, r, g, b) {
      if (this.n + 8 > this.a.length) { var na = new Float32Array(this.a.length * 2); na.set(this.a); this.a = na; }
      var a = this.a, n = this.n;
      a[n] = x; a[n + 1] = y; a[n + 2] = z; a[n + 3] = u; a[n + 4] = v; a[n + 5] = r; a[n + 6] = g; a[n + 7] = b;
      this.n = n + 8;
    };
    Buf.prototype.out = function () { return this.a.slice(0, this.n); };

    function emitQuad(buf, P, U, V, C, flip) {  // P: 4 xyz, U/V: 4 atlas uv, C: 4 rgb
      var order = flip ? [1, 2, 3, 1, 3, 0] : [0, 1, 2, 0, 2, 3];
      for (var i = 0; i < 6; i++) {
        var k = order[i];
        buf.push8(P[k * 3], P[k * 3 + 1], P[k * 3 + 2], U[k], V[k], C[k * 3], C[k * 3 + 1], C[k * 3 + 2]);
      }
    }

    function meshSection(wx, wy, wz) {
      var solid = new Buf(), trans = new Buf(), be = [];
      var P = new Array(12), U = new Array(4), V = new Array(4), C = new Array(12);
      for (var y = 0; y < 16; y++) for (var z = 0; z < 16; z++) for (var x = 0; x < 16; x++) {
        var X = wx + x, Y = wy + y, Z = wz + z, s = at(X, Y, Z);
        if (!s) continue;
        var f = FLAGS[s], mi = STATE[s];
        if (BEK[s]) be.push(x, y, z, s);
        if (f & 12) fluid(X, Y, Z, x, y, z, f, P, U, V, C, f & 8 ? solid : trans);
        if (mi < 0) continue;
        var quads = MODELS[mi], target = (f & 2) ? trans : solid, tint = TINT[s];
        var tr = 1, tg = 1, tb = 1;
        if (tint >= 0) { tr = ((tint >> 16) & 255) / 255; tg = ((tint >> 8) & 255) / 255; tb = (tint & 255) / 255; }
        for (var qi = 0; qi < quads.length; qi++) {
          var q = quads[qi], cull = q[21];
          if (cull >= 0) {
            var d = DIR[cull], ns = at(X + d[0], Y + d[1], Z + d[2]);
            if (ns && ((FLAGS[ns] & 1) || (ns === s && !(f & 1)))) continue;
          }
          // face shade from the quad normal (vanilla: up 1, down .5, N/S .8, E/W .6)
          var ax = q[5] - q[0], ay = q[6] - q[1], az = q[7] - q[2], bx = q[10] - q[0], by = q[11] - q[1], bz = q[12] - q[2];
          var nx = ay * bz - az * by, ny = az * bx - ax * bz, nz = ax * by - ay * bx, nl = Math.hypot(nx, ny, nz) || 1;
          nx /= nl; ny /= nl; nz /= nl;
          if (cull < 0 && (f & 2)) {    // translucent sheet (portal, glass pane...) inside a block of the same kind
            var ad = Math.abs(nx) > 0.99 ? (nx > 0 ? 5 : 4) : Math.abs(ny) > 0.99 ? (ny > 0 ? 1 : 0) : Math.abs(nz) > 0.99 ? (nz > 0 ? 3 : 2) : -1;
            if (ad >= 0) { var dn = DIR[ad]; if (at(X + dn[0], Y + dn[1], Z + dn[2]) === s) continue; }
          }
          var sh = q[22] ? Math.min(1, Math.abs(nx) * 0.6 + (ny > 0 ? ny : -ny * 0.5) + Math.abs(nz) * 0.8) : 1;
          var ti = q[20], useT = q[23] >= 0;
          var ao = [1, 1, 1, 1], doAO = cull >= 0 && !(f & 16);
          if (doAO) {
            var dd = DIR[cull], fx = X + dd[0], fy = Y + dd[1], fz = Z + dd[2];
            var axes = cull < 2 ? [0, 2] : (cull < 4 ? [0, 1] : [1, 2]);
            for (var k = 0; k < 4; k++) {
              var o1 = [0, 0, 0], o2 = [0, 0, 0];
              o1[axes[0]] = q[k * 5 + axes[0]] > 0.5 ? 1 : -1;
              o2[axes[1]] = q[k * 5 + axes[1]] > 0.5 ? 1 : -1;
              var e1 = occ(fx + o1[0], fy + o1[1], fz + o1[2]), e2 = occ(fx + o2[0], fy + o2[1], fz + o2[2]);
              var ec = occ(fx + o1[0] + o2[0], fy + o1[1] + o2[1], fz + o1[2] + o2[2]);
              ao[k] = AO[(e1 && e2) ? 0 : 3 - (e1 + e2 + ec)];
            }
          }
          for (var v = 0; v < 4; v++) {
            P[v * 3] = x + q[v * 5]; P[v * 3 + 1] = y + q[v * 5 + 1]; P[v * 3 + 2] = z + q[v * 5 + 2];
            U[v] = uvx(ti, q[v * 5 + 3]); V[v] = uvy(ti, q[v * 5 + 4]);
            var m = sh * ao[v];
            C[v * 3] = m * (useT ? tr : 1); C[v * 3 + 1] = m * (useT ? tg : 1); C[v * 3 + 2] = m * (useT ? tb : 1);
          }
          emitQuad(target, P, U, V, C, doAO && (ao[0] + ao[2] < ao[1] + ao[3]));
        }
      }
      var gh = GHOST ? ghostSection(wx, wy, wz, P, U, V, C) : null;
      return { solid: solid.out(), trans: trans.out(), be: be, ghost: gh ? gh.buf.out() : new Float32Array(0), gm: gh ? gh.m : 0, gw: gh ? gh.w : 0 };
    }

    function gAt(X, Y, Z) {
      var G = GHOST, lx = X - G.ox, ly = Y - G.oy, lz = Z - G.oz;
      if (lx < 0 || ly < 0 || lz < 0 || lx >= G.sx || ly >= G.sy || lz >= G.sz) return 0;
      return G.st[(ly * G.sz + lz) * G.sx + lx];
    }
    function ghostTodo(X, Y, Z) {      // 0 done/nothing, 1 still to place, 2 something else is there
      var g = gAt(X, Y, Z);
      if (!g) return 0;
      var s = at(X, Y, Z);
      if (s && BLK[s] === BLK[g]) return 0;
      if (!s || AIRB[BLK[s]] || (FLAGS[s] & 12 && STATE[s] < 0)) return 1;
      return 2;
    }
    function ghostSection(wx, wy, wz, P, U, V, C) {
      var G = GHOST, buf = new Buf(), m = 0, w = 0;
      var x0 = Math.max(wx, G.ox), x1 = Math.min(wx + 16, G.ox + G.sx);
      var y0 = Math.max(wy, G.oy), y1 = Math.min(wy + 16, G.oy + G.sy);
      var z0 = Math.max(wz, G.oz), z1 = Math.min(wz + 16, G.oz + G.sz);
      for (var Y = y0; Y < y1; Y++) for (var Z = z0; Z < z1; Z++) for (var X = x0; X < x1; X++) {
        var k = ghostTodo(X, Y, Z);
        if (!k) continue;
        if (k === 1) m++; else w++;
        var g = gAt(X, Y, Z), mi = STATE[g];
        if (mi < 0) continue;
        var col = k === 1 ? [0.55, 0.82, 1.0] : [1.0, 0.36, 0.36];
        var quads = MODELS[mi];
        for (var qi = 0; qi < quads.length; qi++) {
          var q = quads[qi], cull = q[21];
          if (cull >= 0) {
            var d = DIR[cull], ns = at(X + d[0], Y + d[1], Z + d[2]);
            if (ns && (FLAGS[ns] & 1)) continue;
            var gn = gAt(X + d[0], Y + d[1], Z + d[2]);
            if (gn && (FLAGS[gn] & 1) && FLAGS[g] & 1 && ghostTodo(X + d[0], Y + d[1], Z + d[2])) continue;
          }
          var ax = q[5] - q[0], ay = q[6] - q[1], az = q[7] - q[2], bx = q[10] - q[0], by = q[11] - q[1], bz = q[12] - q[2];
          var nx = ay * bz - az * by, ny = az * bx - ax * bz, nz = ax * by - ay * bx, nl = Math.hypot(nx, ny, nz) || 1;
          var sh = Math.min(1, Math.abs(nx / nl) * 0.6 + (ny > 0 ? ny / nl : -ny / nl * 0.5) + Math.abs(nz / nl) * 0.8);
          for (var v = 0; v < 4; v++) {
            P[v * 3] = X - wx + q[v * 5]; P[v * 3 + 1] = Y - wy + q[v * 5 + 1]; P[v * 3 + 2] = Z - wz + q[v * 5 + 2];
            U[v] = uvx(q[20], q[v * 5 + 3]); V[v] = uvy(q[20], q[v * 5 + 4]);
            C[v * 3] = col[0] * sh; C[v * 3 + 1] = col[1] * sh; C[v * 3 + 2] = col[2] * sh;
          }
          emitQuad(buf, P, U, V, C, false);
        }
      }
      return { buf: buf, m: m, w: w };
    }

    function isFluid(s, lava) { return s && (FLAGS[s] & (lava ? 8 : 4)); }
    function fluid(X, Y, Z, x, y, z, f, P, U, V, C, buf) {
      var lava = !!(f & 8), t = lava ? LAVA_T : WATER_T;
      var r = lava ? 1 : 0x3F / 255, g = lava ? 1 : 0x76 / 255, b = lava ? 1 : 0xE4 / 255;
      var lvl = (f >> 8) & 15, above = isFluid(at(X, Y + 1, Z), lava);
      var h = above ? 1 : (lvl >= 8 ? 0.9 : (lvl === 0 ? 0.889 : Math.max(0.12, (8 - lvl) / 9)));
      var faces = [
        [1, [0, h, 0, 0, h, 1, 1, h, 1, 1, h, 0], 1.0],
        [0, [0, 0, 1, 0, 0, 0, 1, 0, 0, 1, 0, 1], 0.5],
        [2, [1, h, 0, 1, 0, 0, 0, 0, 0, 0, h, 0], 0.8],
        [3, [0, h, 1, 0, 0, 1, 1, 0, 1, 1, h, 1], 0.8],
        [4, [0, h, 0, 0, 0, 0, 0, 0, 1, 0, h, 1], 0.6],
        [5, [1, h, 1, 1, 0, 1, 1, 0, 0, 1, h, 0], 0.6]
      ];
      for (var i = 0; i < 6; i++) {
        var d = DIR[faces[i][0]], ns = at(X + d[0], Y + d[1], Z + d[2]);
        if (isFluid(ns, lava)) continue;
        if (ns && (FLAGS[ns] & 1) && faces[i][0] !== 1) continue;
        if (faces[i][0] === 1 && above) continue;
        var c = faces[i][1], sh = faces[i][2];
        for (var v = 0; v < 4; v++) {
          P[v * 3] = x + c[v * 3]; P[v * 3 + 1] = y + c[v * 3 + 1]; P[v * 3 + 2] = z + c[v * 3 + 2];
          var uu = (v === 2 || v === 3) ? 1 : 0, vv = (v === 1 || v === 2) ? 1 : 0;
          U[v] = uvx(t, uu); V[v] = uvy(t, vv);
          C[v * 3] = r * sh; C[v * 3 + 1] = g * sh; C[v * 3 + 2] = b * sh;
        }
        emitQuad(buf, P, U, V, C, false);
      }
    }

    function signature(wx, wy, wz) {   // FNV-1a over the section plus its 1-block border (faces depend on it)
      var h = 2166136261 | 0, any = 0;
      for (var y = -1; y < 17; y++) for (var z = -1; z < 17; z++) for (var x = -1; x < 17; x++) {
        var s = at(wx + x, wy + y, wz + z);
        if (s && x >= 0 && y >= 0 && z >= 0 && x < 16 && y < 16 && z < 16) any = 1;
        h = Math.imul(h ^ s, 16777619);
      }
      return any ? (h >>> 0) : 0;
    }

    function onBox(buf) {
      var dv = new DataView(buf), o = 0;
      var ox = dv.getInt32(0), oy = dv.getInt32(4), oz = dv.getInt32(8);
      var sx = dv.getUint16(12), sy = dv.getUint16(14), sz = dv.getUint16(16), np = dv.getUint16(18);
      o = 20;
      var pal = new Int32Array(np);
      for (var i = 0; i < np; i++) { pal[i] = dv.getInt32(o); o += 4; }
      var n = sx * sy * sz, st = new Int32Array(n);
      for (var j = 0; j < n; j++) { st[j] = pal[dv.getUint16(o)]; o += 2; }
      box = { ox: ox, oy: oy, oz: oz, sx: sx, sy: sy, sz: sz, st: st };
      remesh();
    }
    function parseBox(buf) {
      var dv = new DataView(buf), o = 20;
      var sx = dv.getUint16(12), sy = dv.getUint16(14), sz = dv.getUint16(16), np = dv.getUint16(18);
      var pal = new Int32Array(np);
      for (var i = 0; i < np; i++) { pal[i] = dv.getInt32(o); o += 4; }
      var n = sx * sy * sz, st = new Int32Array(n);
      for (var j = 0; j < n; j++) { st[j] = pal[dv.getUint16(o)]; o += 2; }
      return { ox: dv.getInt32(0), oy: dv.getInt32(4), oz: dv.getInt32(8), sx: sx, sy: sy, sz: sz, st: st };
    }
    function remesh() {
      var ox = box.ox, oy = box.oy, oz = box.oz, sx = box.sx, sy = box.sy, sz = box.sz;
      var add = [], transfer = [], seen = {};
      for (var y = 0; y < sy; y += 16) for (var z = 0; z < sz; z += 16) for (var x = 0; x < sx; x += 16) {
        var wx = ox + x, wy = oy + y, wz = oz + z, key = wx + ',' + wy + ',' + wz;
        // skip the outer ring: its border faces would be wrong (no neighbour data)
        var edge = !box.whole && (x === 0 || z === 0 || x + 16 >= sx || z + 16 >= sz);
        if (edge && sigs[key] !== undefined) { seen[key] = 1; continue; }
        var sg = signature(wx, wy, wz);
        seen[key] = 1;
        if (sigs[key] === sg) continue;
        sigs[key] = sg;
        var m = sg || GHOST ? meshSection(wx, wy, wz) : { solid: new Float32Array(0), trans: new Float32Array(0), be: [], ghost: new Float32Array(0), gm: 0, gw: 0 };
        add.push({ k: key, x: wx, y: wy, z: wz, solid: m.solid, trans: m.trans, be: m.be, ghost: m.ghost, gm: m.gm, gw: m.gw });
        transfer.push(m.solid.buffer, m.trans.buffer, m.ghost.buffer);
      }
      var del = [];
      for (var k2 in sigs) {        // forget sections far outside the current box
        if (seen[k2]) continue;
        var p = k2.split(',').map(Number);
        if (p[0] < ox - 64 || p[0] > ox + sx + 48 || p[2] < oz - 64 || p[2] > oz + sz + 48 || p[1] < oy - 64 || p[1] > oy + sy + 48) {
          del.push(k2); delete sigs[k2];
        }
      }
      postMessage({ t: 'mesh', add: add, del: del }, transfer);
    }

    onmessage = function (ev) {
      var d = ev.data;
      if (d.t === 'init') {
        fetch(d.url, { credentials: 'same-origin' }).then(function (r) {
          if (!r.ok) throw new Error('models.json HTTP ' + r.status);
          return r.json();
        }).then(function (j) {
          M = j; STATE = Int32Array.from(j.state); FLAGS = Int32Array.from(j.flags); TINT = Int32Array.from(j.tint);
          MODELS = j.models;
          BEK = new Uint8Array(STATE.length);
          for (var bk in (j.be || {})) BEK[+bk] = 1;
          WATER_T = j.tex.indexOf('block/water_still'); LAVA_T = j.tex.indexOf('block/lava_still');
          BLK = new Int32Array(STATE.length);
          var bi = 0;
          for (var bn in (j.blocks || {})) {
            var e = j.blocks[bn], cnt = 1;
            e[1].forEach(function (pv) { cnt *= pv[1].length; });
            for (var c = 0; c < cnt && e[0] + c < BLK.length; c++) BLK[e[0] + c] = bi;
            if (bn === 'air' || bn === 'cave_air' || bn === 'void_air') AIRB[bi] = 1;
            bi++;
          }
          postMessage({ t: 'ready', tex: j.tex, items: j.items || {}, be: j.be || {}, ent: j.ent || [], blocks: j.blocks || {} });
        }).catch(function (e) { postMessage({ t: 'err', e: String(e) }); });
      } else if (d.t === 'box') {
        try { onBox(d.buf); if (d.whole) box.whole = 1; } catch (e) { postMessage({ t: 'err', e: 'mesh: ' + e }); }
      } else if (d.t === 'schem') {
        try { box = parseBox(d.buf); box.whole = 1; remesh(); } catch (e) { postMessage({ t: 'err', e: 'mesh: ' + e }); }
      } else if (d.t === 'ghost') {
        try {
          if (d.buf) { GHOST = parseBox(d.buf); GHOST.ox = d.ox; GHOST.oy = d.oy; GHOST.oz = d.oz; } else GHOST = null;
          sigs = {};
          if (box) remesh(); else postMessage({ t: 'mesh', add: [], del: [] });
        } catch (e) { postMessage({ t: 'err', e: 'ghost: ' + e }); }
      } else if (d.t === 'pick') {
        var ph = null;
        if (box) for (var pt = 0.05; pt <= d.d; pt += 0.05) {
          var px = Math.floor(d.p[0] + d.v[0] * pt), py = Math.floor(d.p[1] + d.v[1] * pt), pz = Math.floor(d.p[2] + d.v[2] * pt);
          var ps = at(px, py, pz);
          if (ps && !AIRB[BLK[ps]]) { ph = [px, py, pz, ps]; break; }
        }
        postMessage({ t: 'pick', h: ph });
      } else if (d.t === 'ray') {       // camera collision: distance along v from p to the first full block
        var hit = d.d;
        if (box) for (var tt = 0.1; tt <= d.d; tt += 0.1) {
          var rs = at(Math.floor(d.p[0] + d.v[0] * tt), Math.floor(d.p[1] + d.v[1] * tt), Math.floor(d.p[2] + d.v[2] * tt));
          if (rs && (FLAGS[rs] & 1)) { hit = tt; break; }
        }
        postMessage({ t: 'ray', d: hit, k: d.k });
      } else if (d.t === 'item') {      // a block-shaped item's model as unit-cube triangles: x,y,z,u,v,shade
        var q = MODELS[d.i] || [], o = [];
        for (var qi = 0; qi < q.length; qi++) {
          var a = q[qi], ax = a[5] - a[0], ay = a[6] - a[1], az = a[7] - a[2], bx = a[10] - a[0], by = a[11] - a[1], bz = a[12] - a[2];
          var nx = ay * bz - az * by, ny = az * bx - ax * bz, nz = ax * by - ay * bx, nl = Math.hypot(nx, ny, nz) || 1;
          nx /= nl; ny /= nl; nz /= nl;
          var sh = Math.min(1, Math.abs(nx) * 0.6 + (ny > 0 ? ny : -ny * 0.5) + Math.abs(nz) * 0.8);
          [0, 1, 2, 0, 2, 3].forEach(function (k) { o.push(a[k * 5], a[k * 5 + 1], a[k * 5 + 2], uvx(a[20], a[k * 5 + 3]), uvy(a[20], a[k * 5 + 4]), sh); });
        }
        postMessage({ t: 'item', i: d.i, v: new Float32Array(o) });
      }
    };
  }

  // ------------------------------------------------------------------------------------------- GL setup
  var cv = $('cv');
  var gl = cv.getContext('webgl', { antialias: true }) || cv.getContext('experimental-webgl');
  if (!gl) { $('msg').textContent = 'WebGL is not available in this browser.'; return; }
  function sh(type, src) {
    var s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
    return s;
  }
  var prog = gl.createProgram();
  gl.attachShader(prog, sh(gl.VERTEX_SHADER,
    'attribute vec3 aP;attribute vec2 aT;attribute vec3 aC;uniform mat4 uM;uniform vec3 uO;' +
    'varying vec2 vT;varying vec3 vC;varying float vD;' +
    'void main(){vec3 p=aP+uO;vT=aT;vC=aC;vD=length(p);gl_Position=uM*vec4(p,1.0);}'));
  gl.attachShader(prog, sh(gl.FRAGMENT_SHADER,
    'precision mediump float;uniform sampler2D uS;uniform vec3 uF;uniform vec2 uR;uniform float uA;uniform float uG;' +
    'varying vec2 vT;varying vec3 vC;varying float vD;' +
    'void main(){vec4 t=texture2D(uS,vT);if(t.a<uA)discard;' +
    'float f=clamp((vD-uR.x)/(uR.y-uR.x),0.0,1.0);gl_FragColor=vec4(mix(t.rgb*vC,uF,f),(uA>0.0?1.0:t.a)*uG);}'));
  gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) { $('msg').textContent = gl.getProgramInfoLog(prog); return; }
  gl.useProgram(prog);
  var L = {
    P: gl.getAttribLocation(prog, 'aP'), T: gl.getAttribLocation(prog, 'aT'), C: gl.getAttribLocation(prog, 'aC'),
    M: gl.getUniformLocation(prog, 'uM'), O: gl.getUniformLocation(prog, 'uO'), F: gl.getUniformLocation(prog, 'uF'),
    R: gl.getUniformLocation(prog, 'uR'), A: gl.getUniformLocation(prog, 'uA'), S: gl.getUniformLocation(prog, 'uS'),
    G: gl.getUniformLocation(prog, 'uG')
  };
  gl.enableVertexAttribArray(L.P); gl.enableVertexAttribArray(L.T); gl.enableVertexAttribArray(L.C);
  gl.enable(gl.DEPTH_TEST);

  var tex = gl.createTexture();
  var atlas = document.createElement('canvas'); atlas.width = atlas.height = ATLAS;
  var actx = atlas.getContext('2d');
  actx.fillStyle = '#fff';
  actx.fillRect((WHITE_SLOT % PER_ROW) * SLOT, Math.floor(WHITE_SLOT / PER_ROW) * SLOT, SLOT, SLOT);
  var animated = [];      // {slot, img, frames, w}
  function uploadAtlas() {
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, atlas);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  }
  uploadAtlas();

  function buildAtlas(names, ent) {
    return fetch('/mcassets/' + VER + '/textures.json?v=4', { credentials: 'same-origin' }).then(function (r) {
      if (!r.ok) throw new Error('textures.json HTTP ' + r.status);
      return r.json();
    }).then(function (pngs) {
      return Promise.all(names.map(function (n, i) {
        return new Promise(function (res) {
          if (!pngs[n]) return res();
          var im = new Image();
          im.onload = function () {
            var w = im.width, sx = (i % PER_ROW) * SLOT, sy = Math.floor(i / PER_ROW) * SLOT;
            actx.imageSmoothingEnabled = false;
            actx.drawImage(im, 0, 0, w, w, sx, sy, SLOT, SLOT);
            if (im.height > w) animated.push({ slot: i, img: im, frames: Math.floor(im.height / w), w: w });
            res();
          };
          im.onerror = function () { res(); };
          im.src = 'data:image/png;base64,' + pngs[n];
        });
      }).concat([new Promise(function (res) {     // entity textures: decode all, then pack tallest first
        var imgs = {}, left = ent.length;
        if (!left) return res();
        ent.forEach(function (n) {
          var im = new Image();
          im.onload = im.onerror = function () { if (im.width) imgs[n] = im; if (--left === 0) done(); };
          im.src = 'data:image/png;base64,' + pngs[n];
        });
        function done() {
          Object.keys(imgs).sort(function (a, b) { return imgs[b].height - imgs[a].height || imgs[b].width - imgs[a].width; }).forEach(function (n) {
            var im = imgs[n], at = entAlloc(im.width, im.height);
            if (!at) return;
            actx.imageSmoothingEnabled = false;
            actx.clearRect(at[0], at[1], im.width, im.height);
            actx.drawImage(im, at[0], at[1]);
            ENT_AT[n] = at;
          });
          res();
        }
      })]));
    }).then(uploadAtlas);
  }
  var frameCv = document.createElement('canvas'); frameCv.width = frameCv.height = SLOT;
  var fctx = frameCv.getContext('2d'); fctx.imageSmoothingEnabled = false;
  setInterval(function () {      // animated textures (water, lava, fire, portals...) ~10 fps
    if (!animated.length) return;
    var tick = Math.floor(performance.now() / 100);
    gl.bindTexture(gl.TEXTURE_2D, tex);
    for (var i = 0; i < animated.length; i++) {
      var a = animated[i], fr = tick % a.frames;
      fctx.clearRect(0, 0, SLOT, SLOT);
      fctx.drawImage(a.img, 0, fr * a.w, a.w, a.w, 0, 0, SLOT, SLOT);
      gl.texSubImage2D(gl.TEXTURE_2D, 0, (a.slot % PER_ROW) * SLOT, Math.floor(a.slot / PER_ROW) * SLOT, gl.RGBA, gl.UNSIGNED_BYTE, frameCv);
    }
  }, 100);

  // ------------------------------------------------------------------------------------------- sections
  var sections = {};      // key -> {x,y,z, sb, sn, tb, tn}
  var origin = null;      // integer world origin all GPU coords are relative to (keeps floats small)
  var stats = { sections: 0, tris: 0, lastBox: 0, boxes: 0, bytes: 0 };
  function setBuf(old, data) {
    if (old) gl.deleteBuffer(old);
    if (!data.length) return null;
    var b = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, b); gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
    return b;
  }
  var worker = new Worker(URL.createObjectURL(new Blob(['(' + workerMain.toString() + ')()'], { type: 'text/javascript' })));
  var workerBusy = true, ready = false;
  worker.onmessage = function (ev) {
    var d = ev.data;
    if (d.t === 'ready') {
      $('msg').textContent = 'Loading textures…';
      ITEMS = d.items; BEDEF = d.be; TEXN = d.tex; blockNames(d.blocks);
      buildAtlas(d.tex, d.ent).then(function () {
        ready = true; workerBusy = false;
        if (SCHEM) { $('msg').textContent = 'Loading schematic…'; loadSchem(); }
        else { $('msg').textContent = 'Waiting for world data…'; pollBlocks(); ghostCheck(); }
      })
        .catch(function (e) { $('msg').textContent = 'Texture load failed: ' + e; });
    } else if (d.t === 'err') {
      $('msg').textContent = 'Error: ' + d.e; workerBusy = false;
    } else if (d.t === 'mesh') {
      for (var i = 0; i < d.add.length; i++) {
        var a = d.add[i], s = sections[a.k] || (sections[a.k] = { x: a.x, y: a.y, z: a.z });
        s.sb = setBuf(s.sb, a.solid); s.sn = a.solid.length / 8;
        s.tb = setBuf(s.tb, a.trans); s.tn = a.trans.length / 8;
        var bev = a.be && a.be.length ? buildBE(a.be) : null;
        s.eb = setBuf(s.eb, bev || new Float32Array(0)); s.en = bev ? bev.length / 8 : 0;
        s.gb = setBuf(s.gb, a.ghost || new Float32Array(0)); s.gn = a.ghost ? a.ghost.length / 8 : 0; s.gm = a.gm || 0; s.gw = a.gw || 0;
      }
      for (var j = 0; j < d.del.length; j++) {
        var o = sections[d.del[j]];
        if (o) { if (o.sb) gl.deleteBuffer(o.sb); if (o.tb) gl.deleteBuffer(o.tb); if (o.eb) gl.deleteBuffer(o.eb); if (o.gb) gl.deleteBuffer(o.gb); delete sections[d.del[j]]; }
      }
      workerBusy = false;
      $('msg').style.display = 'none';
    } else if (d.t === 'item') {
      ITEMQ[d.i] = d.v;
    } else if (d.t === 'ray') {
      camRay = { k: d.k, d: d.d };
    } else if (d.t === 'pick') {
      picked = d.h; hud(curPose());
    }
  };
  function initWorker() { worker.postMessage({ t: 'init', url: location.origin + '/mcassets/' + VER + '/models.json?v=4' }); }
  // a live view opened without ?ver (Cam Wall tiles, the pop-out window) asks ABM which textures this bot's version needs
  if (SCHEM || VER_GIVEN) initWorker();
  else fetch('/api/instances/' + encodeURIComponent(INST) + '/viewer/mcver', { credentials: 'same-origin', cache: 'no-store' })
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (j) {
      if (j && j.assets) VER = j.assets;
      if (j && j.built === false) {
        $('msg').style.display = 'flex';
        $('msg').textContent = 'This bot runs Minecraft ' + VER + '. Its textures aren\u2019t built on this ABM yet: the owner can build them from the bot\u2019s live view (POV tab).';
        return;
      }
      initWorker();
    }, initWorker);

  // ------------------------------------------------------------------------------------------- world feed
  var radius = ({ 32: 1, 48: 1, 64: 1, 96: 1 })[new URLSearchParams(location.search).get('r')] ? +new URLSearchParams(location.search).get('r') : 48;
  var hash = '', polling = false;
  function pollBlocks() {
    if (SCHEM || !ready || polling || workerBusy) return;
    polling = true;
    var url = '/api/instances/' + encodeURIComponent(INST) + '/viewer/blocks?r=' + radius + '&yb=32&ya=32&h=' + hash;
    fetch(url, { credentials: 'same-origin', cache: 'no-store' }).then(function (r) {
      if (r.status === 204) return null;
      if (!r.ok) throw new Error('blocks HTTP ' + r.status);
      var ct = r.headers.get('Content-Type') || '';
      if (ct.indexOf('json') >= 0) return r.json().then(function (j) { throw new Error(j.offline ? 'viewer offline (bot not running / viewer off)' : (j.error || 'no data')); });
      hash = r.headers.get('X-Hash') || '';
      var enc = r.headers.get('X-Encoding') || '';
      return r.arrayBuffer().then(function (b) {
        stats.bytes = b.byteLength;
        if (enc !== 'deflate') return b;
        return new Response(new Blob([b]).stream().pipeThrough(new DecompressionStream('deflate'))).arrayBuffer();
      });
    }).then(function (buf) {
      if (buf) {
        var dv = new DataView(buf);
        if (!origin) origin = [dv.getInt32(0), dv.getInt32(4), dv.getInt32(8)];
        workerBusy = true;
        worker.postMessage({ t: 'box', buf: buf }, [buf]);
        stats.boxes++;
      }
      stats.lastBox = Date.now(); feedErr = '';
    }).catch(function (e) { feedErr = String(e.message || e); if (!stats.boxes) { $('msg').style.display = 'flex'; $('msg').textContent = feedErr; } })
      .then(function () { polling = false; });
  }
  var feedErr = '';
  setInterval(pollBlocks, 1000);

  // ------------------------------------------------------------------------------------------- block names
  var BFIRST = [], BNAME = [], BPROPS = [];
  function blockNames(t) {
    var rows = Object.keys(t || {}).map(function (n) { return [t[n][0], n, t[n][1]]; }).sort(function (a, b) { return a[0] - b[0]; });
    BFIRST = rows.map(function (r) { return r[0]; }); BNAME = rows.map(function (r) { return r[1]; }); BPROPS = rows.map(function (r) { return r[2]; });
  }
  function stateName(id) {
    var lo = 0, hi = BFIRST.length - 1;
    if (hi < 0) return '#' + id;
    while (lo < hi) { var mid = (lo + hi + 1) >> 1; if (BFIRST[mid] <= id) lo = mid; else hi = mid - 1; }
    var off = id - BFIRST[lo], pl = BPROPS[lo], parts = [];
    for (var i = pl.length - 1; i >= 0; i--) { var n = pl[i][1].length; parts.unshift(pl[i][0] + '=' + pl[i][1][off % n]); off = Math.floor(off / n); }
    return BNAME[lo] + (parts.length ? '[' + parts.join(',') + ']' : '');
  }

  // ------------------------------------------------------------------------------------------- schematic preview
  var schem = null, picked = null, layer = 0, layerMode = 'upto';
  function inflate(b) { return new Response(new Blob([b]).stream().pipeThrough(new DecompressionStream('deflate'))).arrayBuffer(); }
  function loadSchem() {
    fetch('/api/instances/' + encodeURIComponent(INST) + '/schematics/box?file=' + encodeURIComponent(SCHEM) + '&ver=' + encodeURIComponent(VER),
      { credentials: 'same-origin', cache: 'no-store' }).then(function (r) {
      if (!r.ok) return r.json().then(function (j) { throw new Error(j.error || ('HTTP ' + r.status)); });
      return r.arrayBuffer();
    }).then(inflate).then(function (buf) {
      var dv = new DataView(buf), np = dv.getUint16(18);
      schem = { buf: buf, sx: dv.getUint16(12), sy: dv.getUint16(14), sz: dv.getUint16(16), cells: 20 + np * 4, n: 0 };
      for (var i = 0, o = schem.cells; i < schem.sx * schem.sy * schem.sz; i++, o += 2) if (dv.getUint16(o)) schem.n++;
      origin = [0, 0, 0];
      pose = { x: schem.sx / 2, y: schem.sy / 2 - 1.02 + 0.6, z: schem.sz / 2, yaw: 0, pitch: 0 }; prev = null;
      cam = 'orbit'; showEnts = false; orbit.dist = Math.max(8, Math.max(schem.sx, schem.sy, schem.sz) * 1.15); orbit.pitch = 30; orbit.yaw = 35;
      layer = schem.sy;
      var sl = $('layer'); if (sl) { sl.max = schem.sy; sl.value = schem.sy; }
      sendLayer();
    }).catch(function (e) { $('msg').style.display = 'flex'; $('msg').textContent = 'Can\'t show this schematic: ' + (e.message || e); });
  }
  function sendLayer() {
    if (!schem) return;
    var b = schem.buf.slice(0), row = schem.sx * schem.sz * 2, u = new Uint8Array(b);
    if (layer < schem.sy) u.fill(0, schem.cells + layer * row);
    if (layerMode === 'only' && layer > 1) u.fill(0, schem.cells, schem.cells + (layer - 1) * row);
    workerBusy = true;
    worker.postMessage({ t: 'schem', buf: b }, [b]);
    var lb = $('layerLbl'); if (lb) lb.textContent = layer >= schem.sy ? 'all ' + schem.sy + ' layers' : (layerMode === 'only' ? 'layer ' : 'up to layer ') + layer + ' / ' + schem.sy;
    hud(curPose());
  }
  if (SCHEM) {
    var bar = $('bar');
    bar.innerHTML = '<span id="layerLbl" style="align-self:center;background:rgba(0,0,0,.6);padding:4px 8px;border-radius:7px">…</span>' +
      '<button id="layDown" title="One layer down">▼</button><input id="layer" type="range" min="1" max="1" value="1" style="width:140px">' +
      '<button id="layUp" title="One layer up">▲</button><button id="layAll">All</button><button id="layOnly" title="Show only the chosen layer">Only</button>' +
      '<button id="full" title="Open in its own tab">⛶</button>';
    $('full').onclick = function () { window.open('/control/view3d.html?inst=' + encodeURIComponent(INST) + '&schem=' + encodeURIComponent(SCHEM) + '&ver=' + encodeURIComponent(VER), '_blank', 'noopener'); };
    var setL = function (y) { if (!schem) return; layer = Math.max(1, Math.min(schem.sy, y)); $('layer').value = layer; sendLayer(); };
    $('layer').oninput = function () { setL(+this.value); };
    $('layDown').onclick = function () { setL(layer - 1); };
    $('layUp').onclick = function () { setL(layer + 1); };
    $('layAll').onclick = function () { layerMode = 'upto'; $('layOnly').classList.remove('on'); setL(schem ? schem.sy : 1); };
    $('layOnly').onclick = function () { layerMode = layerMode === 'only' ? 'upto' : 'only'; this.classList.toggle('on', layerMode === 'only'); if (schem && layer >= schem.sy && layerMode === 'only') layer = 1; setL(layer); };
    $('cross').style.display = 'none';
    addEventListener('message', function (ev) {
      if (ev.origin !== location.origin || !ev.data || ev.data.t !== 'layer') return;
      if (ev.data.mode) { layerMode = ev.data.mode; $('layOnly').classList.toggle('on', layerMode === 'only'); }
      setL(ev.data.y >= 1 ? ev.data.y : (schem ? schem.sy : 1));
    });
  }

  // ------------------------------------------------------------------------------------------- build ghost (live)
  var ghostKey = '', ghostOn = localStorage.getItem('abm3dGhost') !== '0', ghostInfo = null;
  function ghostCheck() {
    if (SCHEM) return;
    fetch('/api/instances/' + encodeURIComponent(INST) + '/control/config', { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; }).then(function (j) {
        var lit = j && j.client && j.client.extra && j.client.extra.litematica;
        var key = lit && lit.schematicFile && lit.originSet ? lit.schematicFile + '@' + lit.originX + ',' + lit.originY + ',' + lit.originZ : '';
        ghostInfo = key ? { file: lit.schematicFile, o: [lit.originX, lit.originY, lit.originZ] } : null;
        var gb = $('ghostBtn');
        if (!gb && key) {
          gb = document.createElement('button'); gb.id = 'ghostBtn'; gb.title = 'Show the schematic being built: blue = still to place, red = wrong block';
          gb.textContent = 'Ghost'; gb.onclick = function () { ghostOn = !ghostOn; localStorage.setItem('abm3dGhost', ghostOn ? '1' : '0'); ghostKey = '#'; ghostCheck(); };
          $('bar').insertBefore(gb, $('full'));
        }
        if (gb) { gb.style.display = key ? '' : 'none'; gb.classList.toggle('on', ghostOn && !!key); }
        var want = ghostOn ? key : '';
        if (want === ghostKey) return;
        ghostKey = want;
        if (!want) { worker.postMessage({ t: 'ghost' }); return; }
        return fetch('/api/instances/' + encodeURIComponent(INST) + '/schematics/box?file=' + encodeURIComponent(ghostInfo.file) + '&ver=' + encodeURIComponent(VER),
          { credentials: 'same-origin', cache: 'no-store' }).then(function (r) { if (!r.ok) throw new Error('ghost HTTP ' + r.status); return r.arrayBuffer(); })
          .then(inflate).then(function (buf) { worker.postMessage({ t: 'ghost', buf: buf, ox: ghostInfo.o[0], oy: ghostInfo.o[1], oz: ghostInfo.o[2] }, [buf]); });
      }).catch(function () { ghostKey = ''; });
  }
  if (!SCHEM) setInterval(ghostCheck, 10000);

  // ------------------------------------------------------------------------------------------- signs + map art
  // Each sign's text and each framed map is a small texture of its own, drawn as a quad on the sign board / frame.
  // Signs come from /viewer/signs (polled with a fingerprint, so an unchanged world costs a 204); maps from
  // /viewer/mapimg?id= once per map id. Both need AquariusProxy 5.14.2+; older bots answer 404 and we back off.
  var signs = [], signHash = '', signBusy = false, signBackoff = 0, signDecals = [];
  var MAPS = {};          // map id -> {tex, state: 'loading'|'ok'|'fail', at}
  function glTexFrom(src) {
    var t = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, t);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, src);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.bindTexture(gl.TEXTURE_2D, tex);
    return t;
  }
  function pollSigns() {
    if (SCHEM) return;
    if (!ready || signBusy || Date.now() < signBackoff || !origin) return;
    signBusy = true;
    fetch('/api/instances/' + encodeURIComponent(INST) + '/viewer/signs?r=' + radius + '&h=' + signHash, { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) {
        if (r.status === 204) return null;
        if (!r.ok) throw new Error('signs ' + r.status);
        return r.json();
      }).then(function (d) {
        if (!d) return;
        if (!d.signs) throw new Error('no signs feed');
        signHash = d.h || ''; signs = d.signs; buildSignDecals();
      }).catch(function () { signBackoff = Date.now() + 60000; })        // older proxy / offline: try again in a minute
      .then(function () { signBusy = false; });
  }
  setInterval(pollSigns, 3000);
  // vanilla sign text colours (DyeColor text colour); plain text is drawn at 40 % brightness, glowing at full + outline
  var DYE = { white: 0xffffff, orange: 0xff681f, magenta: 0xff00ff, light_blue: 0x9ac0cd, yellow: 0xffff00, lime: 0xbfff00, pink: 0xff69b4,
    gray: 0x808080, light_gray: 0xd3d3d3, cyan: 0x00ffff, purple: 0xa020f0, blue: 0x0000ff, brown: 0x8b4513, green: 0x00ff00, red: 0xff0000, black: 0x000000 };
  function rgbHex(c, k) { var r = ((c >> 16) & 255) * k, g = ((c >> 8) & 255) * k, b = (c & 255) * k; return 'rgb(' + (r | 0) + ',' + (g | 0) + ',' + (b | 0) + ')'; }
  function signCanvas(lines, color, glow) {
    var c = document.createElement('canvas'); c.width = 256; c.height = 128;
    var x = c.getContext('2d'), col = DYE[color] != null ? DYE[color] : 0;
    x.textAlign = 'center'; x.textBaseline = 'middle';
    var fs = 26; x.font = 'bold ' + fs + 'px monospace';
    var widest = 0; lines.forEach(function (l) { widest = Math.max(widest, x.measureText(l).width); });
    if (widest > 244) { fs = Math.max(12, Math.floor(fs * 244 / widest)); x.font = 'bold ' + fs + 'px monospace'; }
    for (var i = 0; i < 4; i++) {
      var t = lines[i] || '', y = 16 + i * 32;
      if (!t) continue;
      if (glow) {
        x.lineWidth = 5; x.strokeStyle = col === 0 ? 'rgb(240,235,204)' : rgbHex(col, 0.4);
        x.strokeText(t, 128, y); x.fillStyle = col === 0 ? 'rgb(240,235,204)' : rgbHex(col, 1);
      } else x.fillStyle = rgbHex(col, col === 0 ? 1 : 0.4);
      x.fillText(t, 128, y);
    }
    return c;
  }
  // sign board geometry, matching buildBE's 'sign' transform (2/3-scale model, wall signs pushed against the block)
  function signFace(sg, back) {
    var d = BEDEF[sg.s];
    if (!d || d[0] !== 'sign') return null;
    var wall = d[3] === 1, deg = wall ? -F4YROT[d[2]] : -d[2] * 22.5;
    if (back) deg += 180;
    var zf = 0.0417 + 0.002, yOff = wall ? -0.3125 : 0, zOff = wall ? -0.4375 : 0;
    if (back) zOff = -zOff;
    var pts = [[-0.45, 0.555], [-0.45, 0.111], [0.45, 0.111], [0.45, 0.555]];   // board face, inset a little
    return pts.map(function (q) {
      var r = rotY(q[0], zf + zOff, deg);
      return [sg.x + 0.5 + r[0] - origin[0], sg.y + 0.5 + q[1] + yOff - origin[1], sg.z + 0.5 + r[1] - origin[2]];
    });
  }
  function quadVerts(c, uv) {        // 4 corners (TL, BL, BR, TR) + their uv -> two triangles, pos/uv/colour
    var o = [], ord = [0, 1, 2, 0, 2, 3];
    for (var i = 0; i < 6; i++) { var k = ord[i]; o.push(c[k][0], c[k][1], c[k][2], uv[k][0], uv[k][1], 1, 1, 1); }
    return new Float32Array(o);
  }
  var UVQ = [[0, 0], [0, 1], [1, 1], [1, 0]];
  function buildSignDecals() {
    signDecals.forEach(function (dc) { gl.deleteTexture(dc.tex); gl.deleteBuffer(dc.buf); });
    signDecals = [];
    signs.forEach(function (sg) {
      [[sg.f, sg.fc, sg.fg, false], [sg.b, sg.bc, sg.bg, true]].forEach(function (side) {
        if (!side[0] || !side[0].some(function (l) { return l; })) return;
        var c = signFace(sg, side[3]);
        if (!c) return;
        var buf = gl.createBuffer();
        gl.bindBuffer(gl.ARRAY_BUFFER, buf); gl.bufferData(gl.ARRAY_BUFFER, quadVerts(c, UVQ), gl.STATIC_DRAW);
        signDecals.push({ tex: glTexFrom(signCanvas(side[0], side[1], side[2])), buf: buf });
      });
    });
  }
  function mapTex(id) {
    var m = MAPS[id];
    if (m && (m.state !== 'fail' || Date.now() - m.at < 30000)) return m.state === 'ok' ? m.tex : null;
    m = MAPS[id] = { tex: m && m.tex, state: 'loading', at: Date.now() };
    var img = new Image();
    img.onload = function () { if (m.tex) gl.deleteTexture(m.tex); m.tex = glTexFrom(img); m.state = 'ok'; m.at = Date.now(); };
    img.onerror = function () { m.state = 'fail'; m.at = Date.now(); };
    img.src = '/api/instances/' + encodeURIComponent(INST) + '/viewer/mapimg?id=' + id;
    return null;
  }
  setInterval(function () {             // maps can change (an explorer map filling in): refresh each one every 2 min
    var now = Date.now();
    Object.keys(MAPS).forEach(function (id) { if (MAPS[id].state === 'ok' && now - MAPS[id].at > 120000) { MAPS[id].state = 'fail'; MAPS[id].at = 0; } });
  }, 30000);
  // a framed map fills the whole block face, just in front of the frame; rot (0..7) turns it in 90° steps
  function frameMapVerts(en, ep) {
    var fy = (ep.yaw || 0) * Math.PI / 180, fp = (ep.pitch || 0) * Math.PI / 180;
    var nrm = [-Math.sin(fy) * Math.cos(fp), -Math.sin(fp), Math.cos(fy) * Math.cos(fp)], rt, upv;
    if (Math.abs(nrm[1]) > 0.9) { rt = [Math.cos(fy), 0, Math.sin(fy)]; upv = [-Math.sin(fy) * nrm[1], 0, Math.cos(fy) * nrm[1]]; }
    else { rt = [nrm[2], 0, -nrm[0]]; var rl = Math.hypot(rt[0], rt[2]) || 1; rt = [rt[0] / rl, 0, rt[2] / rl]; upv = [nrm[1] * rt[2] - nrm[2] * rt[1], nrm[2] * rt[0] - nrm[0] * rt[2], nrm[0] * rt[1] - nrm[1] * rt[0]]; }
    var cx = ep.x - origin[0], cy = ep.y - origin[1], cz = ep.z - origin[2], dz = -0.025;
    var at = function (a, b) { return [cx + rt[0] * a + upv[0] * b + nrm[0] * dz, cy + rt[1] * a + upv[1] * b + nrm[1] * dz, cz + rt[2] * a + upv[2] * b + nrm[2] * dz]; };
    var c = [at(-0.5, 0.5), at(-0.5, -0.5), at(0.5, -0.5), at(0.5, 0.5)];
    var k = ((en.rot || 0) % 4 + 4) % 4, uv = [];
    for (var i = 0; i < 4; i++) uv.push(UVQ[(i + k) % 4]);
    return quadVerts(c, uv);
  }
  var decalBuf = null;
  function drawDecals(eye) {
    var any = signDecals.length;
    if (!any && !showEnts) return;
    gl.uniform3f(L.O, -eye[0], -eye[1], -eye[2]);
    gl.uniform1f(L.A, 0.5);
    for (var i = 0; i < signDecals.length; i++) {
      gl.bindTexture(gl.TEXTURE_2D, signDecals[i].tex); bindVerts(signDecals[i].buf); gl.drawArrays(gl.TRIANGLES, 0, 6);
    }
    if (showEnts) {
      var nowT = performance.now();
      for (i = 0; i < ents.length; i++) {
        var en = ents[i];
        if (en.map == null || (en.type !== 'ITEM_FRAME' && en.type !== 'GLOW_ITEM_FRAME')) continue;
        var t = mapTex(en.map);
        if (!t) continue;
        var tk = track[en.id], ep = tk ? entPose(tk, nowT) : en;
        if (!decalBuf) decalBuf = gl.createBuffer();
        gl.bindTexture(gl.TEXTURE_2D, t);
        bindVerts(decalBuf); gl.bufferData(gl.ARRAY_BUFFER, frameMapVerts(en, ep), gl.DYNAMIC_DRAW);
        gl.drawArrays(gl.TRIANGLES, 0, 6);
      }
    }
    gl.bindTexture(gl.TEXTURE_2D, tex);
  }

  // ------------------------------------------------------------------------------------------- pose stream
  var pose = null, prev = null, poseAt = 0, ents = [], dim = '';
  function applyState(d) {
    if (!d || d.offline || d.x === undefined) return;
    prev = pose ? curPose() : null;
    pose = { x: +d.x, y: +d.y, z: +d.z, yaw: +d.yaw || 0, pitch: +d.pitch || 0 };
    poseAt = performance.now();
    ents = d.entities || [];
    trackEntities(ents);
    dim = d.dimension || '';
    lastState = d;
  }
  var lastState = null;
  // fallbacks for proxies that don't report the bot's own skin / gear in the stream (older AquariusProxy builds):
  // the account's skin from Mojang (via ABM) and the armor + hands from the proxy's inventory feed
  var selfSkin = null, invEquip = null;
  function loadSelfSkin() {
    if (SCHEM) return;
    fetch('/api/instances/' + encodeURIComponent(INST) + '/viewer/skin', { credentials: 'same-origin' })
      .then(function (r) { return r.ok ? r.json() : null; }).then(function (j) { if (j && j.skin) selfSkin = j; }).catch(function () {});
  }
  loadSelfSkin(); setInterval(loadSelfSkin, 30 * 60 * 1000);
  function pollInventory() {
    if (SCHEM || (lastState && lastState.equip)) return;          // the stream already carries it
    fetch('/api/instances/' + encodeURIComponent(INST) + '/viewer/inventory', { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; }).then(function (j) {
        if (!j || j.offline) return;
        var a = j.armor || {}, n = function (it) { return it && it.name ? it.name : undefined; }, e = {};
        e.HELMET = n(a.helmet); e.CHESTPLATE = n(a.chestplate); e.LEGGINGS = n(a.leggings); e.BOOTS = n(a.boots);
        e.MAIN_HAND = n(j.mainHand); e.OFF_HAND = n(j.offHand);
        invEquip = e;
      }).catch(function () {});
  }
  setInterval(pollInventory, 5000); setTimeout(pollInventory, 1500);
  function curPose() {
    if (!pose) return null;
    if (!prev) return pose;
    var t = Math.min(1, (performance.now() - poseAt) / poseSpan);
    var dy = ((pose.yaw - prev.yaw + 540) % 360) - 180;
    return { x: prev.x + (pose.x - prev.x) * t, y: prev.y + (pose.y - prev.y) * t, z: prev.z + (pose.z - prev.z) * t,
             yaw: prev.yaw + dy * t, pitch: prev.pitch + (pose.pitch - prev.pitch) * t };
  }
  var poseSpan = 50;           // ms to glide between two poses: one SSE tick (~20 Hz), or one poll in Cam Wall mode
  var es = null, esRetry = 0;
  function openStream() {
    if (SCHEM || es) return;
    es = new EventSource('/api/instances/' + encodeURIComponent(INST) + '/viewer/stream');
    es.onmessage = function (ev) { try { applyState(JSON.parse(ev.data)); } catch (_) {} };
    es.onerror = function () { if (es) es.close(); es = null; clearTimeout(esRetry); esRetry = setTimeout(feedMode, 3000); };
  }
  // A browser keeps only ~6 connections open per server (HTTP/1.1, e.g. http://127.0.0.1:8765), and every SSE stream
  // holds one for good. A Cam Wall with many tiles would use them all up and nothing else could load, so wall tiles
  // poll the bot's state 4x a second instead; only the camera shown big (uncapped) gets the smooth live stream.
  var statePoll = 0, statePolling = false;
  function pollState() {
    if (statePolling) return;
    statePolling = true;
    fetch('/api/instances/' + encodeURIComponent(INST) + '/viewer/state', { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; }).then(function (d) { if (d) applyState(d); })
      .catch(function () {}).then(function () { statePolling = false; });
  }
  function feedMode() {
    if (SCHEM) return;
    if (!WALL || !maxFps) {
      if (statePoll) { clearInterval(statePoll); statePoll = 0; }
      poseSpan = 50; openStream();
    } else {
      if (es) { es.close(); es = null; } clearTimeout(esRetry);
      poseSpan = 250;
      if (!statePoll) { statePoll = setInterval(pollState, 250); pollState(); }
    }
  }

  // ------------------------------------------------------------------------------------------- camera + input
  var QS = new URLSearchParams(location.search);
  var cam = ({ '1st': 1, '3rd': 1, orbit: 1 })[QS.get('cam')] ? QS.get('cam') : '1st', drag = null, showEnts = true;
  var orbit = { yaw: +QS.get('oy') || 30, pitch: +QS.get('op') || 25, dist: +QS.get('od') || 12 };
  document.querySelectorAll('#bar button[data-cam]').forEach(function (o) { o.classList.toggle('on', o.dataset.cam === cam); });
  if (QS.get('ents') === '0') { showEnts = false; $('ents').classList.remove('on'); }
  document.querySelectorAll('#bar button[data-cam]').forEach(function (b) {
    b.onclick = function () { cam = b.dataset.cam; document.querySelectorAll('#bar button[data-cam]').forEach(function (o) { o.classList.toggle('on', o === b); }); };
  });
  document.querySelectorAll('#bar button[data-r]').forEach(function (b) {
    b.onclick = function () { radius = +b.dataset.r; hash = ''; document.querySelectorAll('#bar button[data-r]').forEach(function (o) { o.classList.toggle('on', o === b); }); };
  });
  if ($('ents')) $('ents').onclick = function () { showEnts = !showEnts; this.classList.toggle('on', showEnts); };
  var down = null, pan = [0, 0, 0], lastCam = null;
  cv.addEventListener('contextmenu', function (e) { if (SCHEM) e.preventDefault(); });
  cv.addEventListener('mousedown', function (e) { drag = { x: e.clientX, y: e.clientY, pan: SCHEM && (e.button === 2 || e.shiftKey) }; down = { x: e.clientX, y: e.clientY }; cv.classList.add('drag'); });
  addEventListener('mouseup', function (e) {
    if (SCHEM && down && Math.abs(e.clientX - down.x) + Math.abs(e.clientY - down.y) < 4 && e.target === cv && lastCam) {
      var r = cv.getBoundingClientRect(), nx = ((e.clientX - r.left) / r.width) * 2 - 1, ny = 1 - ((e.clientY - r.top) / r.height) * 2;
      var f = lastCam.f, rt = lastCam.r, up = lastCam.u, t = Math.tan(35 * Math.PI / 180), asp = r.width / r.height;
      var dx = f[0] + rt[0] * nx * t * asp + up[0] * ny * t, dy = f[1] + rt[1] * nx * t * asp + up[1] * ny * t, dz = f[2] + rt[2] * nx * t * asp + up[2] * ny * t;
      var dl = Math.hypot(dx, dy, dz);
      worker.postMessage({ t: 'pick', p: [lastCam.e[0] + origin[0], lastCam.e[1] + origin[1], lastCam.e[2] + origin[2]], v: [dx / dl, dy / dl, dz / dl], d: 4000 });
    }
    drag = null; down = null; cv.classList.remove('drag');
  });
  addEventListener('mousemove', function (e) {
    if (!drag) return;
    if (drag.pan && lastCam) {
      var k = orbit.dist / 600, rt2 = lastCam.r, up2 = lastCam.u, mx = -(e.clientX - drag.x) * k, my = (e.clientY - drag.y) * k;
      pan[0] += rt2[0] * mx + up2[0] * my; pan[1] += rt2[1] * mx + up2[1] * my; pan[2] += rt2[2] * mx + up2[2] * my;
      drag.x = e.clientX; drag.y = e.clientY; return;
    }
    if (cam !== 'orbit') { cam = 'orbit'; document.querySelectorAll('#bar button[data-cam]').forEach(function (o) { o.classList.toggle('on', o.dataset.cam === 'orbit'); }); }
    orbit.yaw += (e.clientX - drag.x) * 0.3; orbit.pitch = Math.max(-89, Math.min(89, orbit.pitch + (e.clientY - drag.y) * 0.3));
    drag = { x: e.clientX, y: e.clientY };
  });
  cv.addEventListener('wheel', function (e) { e.preventDefault(); orbit.dist = Math.max(2, Math.min(SCHEM ? 4000 : 120, orbit.dist * (e.deltaY > 0 ? 1.12 : 0.89))); }, { passive: false });

  // Cam Wall link: the wall page (same origin, our parent) sends {abmWall:1, cam, fps, r, ents, reset} and gets this
  // tile's position / dimension / health back twice a second for its overlays.
  if (WALL && window.parent !== window) {
    addEventListener('message', function (e) {
      var m = e.data;
      if (e.origin !== location.origin || !m || m.abmWall !== 1) return;
      if (m.cam && ({ '1st': 1, '3rd': 1, orbit: 1 })[m.cam]) {
        cam = m.cam;
        document.querySelectorAll('#bar button[data-cam]').forEach(function (o) { o.classList.toggle('on', o.dataset.cam === cam); });
      }
      if (m.fps !== undefined) { maxFps = Math.max(0, Math.min(120, +m.fps || 0)); lastDraw = 0; feedMode(); }
      if (m.r && ({ 32: 1, 48: 1, 64: 1, 96: 1 })[m.r] && +m.r !== radius) { radius = +m.r; hash = ''; }
      if (m.ents !== undefined) showEnts = !!m.ents;
      if (m.reset) { orbit.yaw = 30; orbit.pitch = 25; orbit.dist = 12; }
    });
    addEventListener('keydown', function (e) {            // Esc inside a big camera goes back to the grid
      if (e.key === 'Escape') try { window.parent.postMessage({ abmCam: 1, key: 'Escape' }, location.origin); } catch (_) {}
    });
    setInterval(function () {
      var p = pose ? curPose() : null, s = lastState || {};
      try {
        window.parent.postMessage({ abmCam: 1, inst: INST, cam: cam,
          pos: p ? [p.x, p.y, p.z] : null, dim: dim || '', health: s.health, food: s.food,
          err: feedErr || '', live: !!(stats.lastBox && Date.now() - stats.lastBox < 8000) }, location.origin);
      } catch (_) {}
    }, 500);
  }

  function mul(a, b) { var o = new Float32Array(16); for (var c = 0; c < 4; c++) for (var r = 0; r < 4; r++) { var s = 0; for (var k = 0; k < 4; k++) s += a[k * 4 + r] * b[c * 4 + k]; o[c * 4 + r] = s; } return o; }
  function persp(fy, asp, n, f) { var t = 1 / Math.tan(fy / 2), nf = 1 / (n - f); return new Float32Array([t / asp, 0, 0, 0, 0, t, 0, 0, 0, 0, (f + n) * nf, -1, 0, 0, 2 * f * n * nf, 0]); }
  function look(e, c) {
    var zx = e[0] - c[0], zy = e[1] - c[1], zz = e[2] - c[2], zl = Math.hypot(zx, zy, zz) || 1; zx /= zl; zy /= zl; zz /= zl;
    var xx = zz, xy = 0, xz = -zx, xl = Math.hypot(xx, xz) || 1; xx /= xl; xz /= xl;     // up = +y
    var yx = zy * xz - zz * xy, yy = zz * xx - zx * xz, yz = zx * xy - zy * xx;
    return new Float32Array([xx, yx, zx, 0, xy, yy, zy, 0, xz, yz, zz, 0, -(xx * e[0] + xy * e[1] + xz * e[2]), -(yx * e[0] + yy * e[1] + yz * e[2]), -(zx * e[0] + zy * e[1] + zz * e[2]), 1]);
  }

  // ------------------------------------------------------------------------------------------- entities
  // Atlas layout (2048 px): block slots = 16 px cells in the top-left 1024x1024 (slot = texture index);
  // entity textures (mob skins, chests, armor...) shelf-packed at native size at x >= 1024;
  // players' own skins (fetched per player through ABM) = 64x64 cells at x < 1024, y >= 1024.
  var ENT_AT = {}, shelf = { x: 1024, y: 0, h: 0 };
  function entAlloc(w, h) {
    if (shelf.x + w > ATLAS) { shelf.x = 1024; shelf.y += shelf.h; shelf.h = 0; }
    if (shelf.y + h > ATLAS) return null;
    var r = [shelf.x, shelf.y]; shelf.x += w; shelf.h = Math.max(shelf.h, h); return r;
  }
  var skinMap = {}, skinCount = 0;
  function skinFor(hash) {          // -> {at:[x,y], legacy} once the player's skin is in the atlas, else null
    if (!hash || !/^[0-9a-f]{32,80}$/.test(hash)) return null;
    var s = skinMap[hash];
    if (s) return s.ok ? s : null;
    if (skinCount >= 128) return null;
    var cell = skinCount++;
    s = skinMap[hash] = { at: [(cell % 16) * 64, 1024 + Math.floor(cell / 16) * 64], ok: false };
    var im = new Image();
    im.onload = function () {
      var c = document.createElement('canvas'); c.width = c.height = 64;
      c.getContext('2d').drawImage(im, 0, 0);
      actx.clearRect(s.at[0], s.at[1], 64, 64); actx.drawImage(c, s.at[0], s.at[1]);
      gl.bindTexture(gl.TEXTURE_2D, tex);
      gl.texSubImage2D(gl.TEXTURE_2D, 0, s.at[0], s.at[1], gl.RGBA, gl.UNSIGNED_BYTE, c);
      s.legacy = im.height === 32; s.ok = true;
    };
    im.src = '/mcassets/skin/' + hash + '.png';
    return null;
  }

  // ---- cuboid models: vanilla part layouts in pixels. box: [texU, texV, x, y, z, w, h, d, inflate, mirror]
  // part: {p: pivot, r: own rotation (x, y, z radians), b: boxes, head: 1 = follows the head's pose}
  var NOR = [0, 0, 0];
  function rotXYZ(v, r) {   // vanilla part rotation order: X, then Y, then Z
    var x = v[0], y = v[1], z = v[2], c, s, t;
    if (r[0]) { c = Math.cos(r[0]); s = Math.sin(r[0]); t = y * c - z * s; z = y * s + z * c; y = t; }
    if (r[1]) { c = Math.cos(r[1]); s = Math.sin(r[1]); t = x * c + z * s; z = -x * s + z * c; x = t; }
    if (r[2]) { c = Math.cos(r[2]); s = Math.sin(r[2]); t = x * c - y * s; y = x * s + y * c; x = t; }
    return [x, y, z];
  }
  function shadeOf(nx, ny, nz) {
    var l = Math.hypot(nx, ny, nz) || 1; nx /= l; ny /= l; nz /= l;
    return Math.min(1, Math.abs(nx) * 0.6 + (ny > 0 ? ny : -ny * 0.5) + Math.abs(nz) * 0.8);
  }
  // emit every box of `parts`; at = texture origin in the atlas; pose(name) = extra rotation about the pivot;
  // xf(point in model px) = origin-relative world point; tint = rgb multiplier
  function emitParts(out, parts, at, pose, xf, tint) {
    var tr = tint ? tint[0] : 1, tg = tint ? tint[1] : 1, tb = tint ? tint[2] : 1;
    for (var name in parts) {
      var part = parts[name];
      if (!part || !part.b) continue;
      var own = part.r || NOR, piv = part.head ? parts.head.p : part.p, pr = part.head ? pose('head') : pose(name);
      var posed = pr && (pr[0] || pr[1] || pr[2]);
      var place = function (c) {
        var q = rotXYZ(c, own); q = [q[0] + part.p[0], q[1] + part.p[1], q[2] + part.p[2]];
        if (posed) { var rel = rotXYZ([q[0] - piv[0], q[1] - piv[1], q[2] - piv[2]], pr); q = [rel[0] + piv[0], rel[1] + piv[1], rel[2] + piv[2]]; }
        return xf(q);
      };
      for (var bi = 0; bi < part.b.length; bi++) {
        var bx = part.b[bi], u = bx[0], v = bx[1], g = bx[8] || 0, mir = !!bx[9];
        var x0 = bx[2] - g, y0 = bx[3] - g, z0 = bx[4] - g, x1 = bx[2] + bx[5] + g, y1 = bx[3] + bx[6] + g, z1 = bx[4] + bx[7] + g;
        var W = bx[5], H = bx[6], D = bx[7];
        var bc = place([(x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2]);
        var F = [
          [[x0, y0, z0], [x0, y1, z0], [x1, y1, z0], [x1, y0, z0], [u + D, v + D, u + D + W, v + D + H]],                       // -z (mob front)
          [[x1, y0, z1], [x1, y1, z1], [x0, y1, z1], [x0, y0, z1], [u + D + W + D, v + D, u + D + W + D + W, v + D + H]],       // +z
          [[x0, y0, z1], [x0, y1, z1], [x0, y1, z0], [x0, y0, z0], [u, v + D, u + D, v + D + H]],                               // -x
          [[x1, y0, z0], [x1, y1, z0], [x1, y1, z1], [x1, y0, z1], [u + D + W, v + D, u + D + W + D, v + D + H]],               // +x
          [[x0, y0, z1], [x0, y0, z0], [x1, y0, z0], [x1, y0, z1], [u + D, v, u + D + W, v + D]],                               // min y
          [[x0, y1, z0], [x0, y1, z1], [x1, y1, z1], [x1, y1, z0], [u + D + W, v, u + D + W + W, v + D]]                        // max y
        ];
        if (mir) { var tmp = F[2][4]; F[2][4] = F[3][4]; F[3][4] = tmp; }
        for (var fi = 0; fi < 6; fi++) {
          var f = F[fi], r = f[4], ru0 = mir ? r[2] : r[0], ru1 = mir ? r[0] : r[2];
          var uv = [[ru0, r[1]], [ru0, r[3]], [ru1, r[3]], [ru1, r[1]]];
          var P = [place(f[0]), place(f[1]), place(f[2]), place(f[3])];
          var shd = shadeOf((P[0][0] + P[2][0]) / 2 - bc[0], (P[0][1] + P[2][1]) / 2 - bc[1], (P[0][2] + P[2][2]) / 2 - bc[2]);
          for (var oi = 0; oi < 6; oi++) {
            var idx = QORD[oi];
            out.push(P[idx][0], P[idx][1], P[idx][2], (at[0] + uv[idx][0]) / ATLAS, (at[1] + uv[idx][1]) / ATLAS, shd * tr, shd * tg, shd * tb);
          }
        }
      }
    }
  }
  var QORD = [0, 1, 2, 0, 2, 3];
  function mobXf(wx, wy, wz, yawDeg, s) {   // entity model space (y down, front -z, feet at y=24) -> world
    var by = yawDeg * Math.PI / 180, cy = Math.cos(by), sy = Math.sin(by);
    return function (q) {
      var ex = q[0] / 16 * s, ey = (24 - q[1]) / 16 * s, ez = -q[2] / 16 * s;
      return [wx + ex * cy - ez * sy, wy + ey, wz + ex * sy + ez * cy];
    };
  }
  function withParts(base, extra) { var o = {}, k; for (k in base) o[k] = base[k]; for (k in extra) o[k] = extra[k]; return o; }
  var HEAD8 = { p: [0, 0, 0], b: [[0, 0, -4, -8, -4, 8, 8, 8, 0], [32, 0, -4, -8, -4, 8, 8, 8, 0.5]] };
  var BODY_PLAYER = {     // PlayerModel (wide arms) with its outer layer, as piglins and players use it
    body: { p: [0, 0, 0], b: [[16, 16, -4, 0, -2, 8, 12, 4, 0], [16, 32, -4, 0, -2, 8, 12, 4, 0.25]] },
    right_arm: { p: [-5, 2, 0], b: [[40, 16, -3, -2, -2, 4, 12, 4, 0], [40, 32, -3, -2, -2, 4, 12, 4, 0.25]] },
    left_arm: { p: [5, 2, 0], b: [[32, 48, -1, -2, -2, 4, 12, 4, 0], [48, 48, -1, -2, -2, 4, 12, 4, 0.25]] },
    right_leg: { p: [-1.9, 12, 0], b: [[0, 16, -2, 0, -2, 4, 12, 4, 0], [0, 32, -2, 0, -2, 4, 12, 4, 0.25]] },
    left_leg: { p: [1.9, 12, 0], b: [[16, 48, -2, 0, -2, 4, 12, 4, 0], [0, 48, -2, 0, -2, 4, 12, 4, 0.25]] }
  };
  var MODEL_PLAYER = withParts(BODY_PLAYER, { head: HEAD8 });
  var MODEL_PLAYER_SLIM = withParts(MODEL_PLAYER, {
    right_arm: { p: [-5, 2.5, 0], b: [[40, 16, -2, -2, -2, 3, 12, 4, 0], [40, 32, -2, -2, -2, 3, 12, 4, 0.25]] },
    left_arm: { p: [5, 2.5, 0], b: [[32, 48, -1, -2, -2, 3, 12, 4, 0], [48, 48, -1, -2, -2, 3, 12, 4, 0.25]] }
  });
  var MODEL_ZOMBIE = {    // HumanoidModel: left limbs mirror the right ones (also old 64x32 player skins)
    head: HEAD8,
    body: { p: [0, 0, 0], b: [[16, 16, -4, 0, -2, 8, 12, 4, 0]] },
    right_arm: { p: [-5, 2, 0], b: [[40, 16, -3, -2, -2, 4, 12, 4, 0]] },
    left_arm: { p: [5, 2, 0], b: [[40, 16, -1, -2, -2, 4, 12, 4, 0, 1]] },
    right_leg: { p: [-1.9, 12, 0], b: [[0, 16, -2, 0, -2, 4, 12, 4, 0]] },
    left_leg: { p: [1.9, 12, 0], b: [[0, 16, -2, 0, -2, 4, 12, 4, 0, 1]] }
  };
  var MODEL_PIGLIN = withParts(BODY_PLAYER, {
    head: { p: [0, 0, 0], b: [[0, 0, -5, -8, -4, 10, 8, 8, 0], [31, 1, -2, -4, -5, 4, 4, 1, 0], [2, 4, 2, -2, -5, 1, 2, 1, 0], [2, 0, -3, -2, -5, 1, 2, 1, 0]] },
    left_ear: { p: [4.5, -6, 0], r: [0, 0, -0.5236], head: 1, b: [[51, 6, 0, 0, -2, 1, 5, 4, 0]] },
    right_ear: { p: [-4.5, -6, 0], r: [0, 0, 0.5236], head: 1, b: [[39, 6, -1, 0, -2, 1, 5, 4, 0]] }
  });
  var MODEL_SKELETON = {
    head: HEAD8,
    body: { p: [0, 0, 0], b: [[16, 16, -4, 0, -2, 8, 12, 4, 0]] },
    right_arm: { p: [-5, 2, 0], b: [[40, 16, -1, -2, -1, 2, 12, 2, 0]] },
    left_arm: { p: [5, 2, 0], b: [[40, 16, -1, -2, -1, 2, 12, 2, 0, 1]] },
    right_leg: { p: [-2, 12, 0], b: [[0, 16, -1, 0, -1, 2, 12, 2, 0]] },
    left_leg: { p: [2, 12, 0], b: [[0, 16, -1, 0, -1, 2, 12, 2, 0, 1]] }
  };
  var MODEL_CREEPER = {
    head: { p: [0, 6, 0], b: [[0, 0, -4, -8, -4, 8, 8, 8, 0]] },
    body: { p: [0, 6, 0], b: [[16, 16, -4, 0, -2, 8, 12, 4, 0]] },
    right_hind_leg: { p: [-2, 18, 4], b: [[0, 16, -2, 0, -2, 4, 6, 4, 0]] },
    left_hind_leg: { p: [2, 18, 4], b: [[0, 16, -2, 0, -2, 4, 6, 4, 0]] },
    right_front_leg: { p: [-2, 18, -4], b: [[0, 16, -2, 0, -2, 4, 6, 4, 0]] },
    left_front_leg: { p: [2, 18, -4], b: [[0, 16, -2, 0, -2, 4, 6, 4, 0]] }
  };
  var MODEL_ENDERMAN = {
    head: { p: [0, -13, 0], b: [[0, 0, -4, -8, -4, 8, 8, 8, -0.5], [0, 16, -4, -8, -4, 8, 8, 8, -0.5]] },
    body: { p: [0, -14, 0], b: [[32, 16, -4, 0, -2, 8, 12, 4, 0]] },
    right_arm: { p: [-5, -12, 0], b: [[56, 0, -1, -2, -1, 2, 30, 2, 0]] },
    left_arm: { p: [5, -12, 0], b: [[56, 0, -1, -2, -1, 2, 30, 2, 0, 1]] },
    right_leg: { p: [-2, -5, 0], b: [[56, 0, -1, 0, -1, 2, 30, 2, 0]] },
    left_leg: { p: [2, -5, 0], b: [[56, 0, -1, 0, -1, 2, 30, 2, 0, 1]] }
  };
  var SPL = [[18, 0, -15, -1, -1, 16, 2, 2, 0]], SPR = [[18, 0, -1, -1, -1, 16, 2, 2, 0]], P4 = Math.PI / 4, P8 = Math.PI / 8, SM = 0.58119464;
  var MODEL_SPIDER = {
    head: { p: [0, 15, -3], b: [[32, 4, -4, -4, -8, 8, 8, 8, 0]] },
    neck: { p: [0, 15, 0], b: [[0, 0, -3, -3, -3, 6, 6, 6, 0]] },
    body: { p: [0, 15, 9], b: [[0, 12, -5, -4, -6, 10, 8, 12, 0]] },
    rl1: { p: [-4, 15, 2], r: [0, P4, -P4], b: SPL }, ll1: { p: [4, 15, 2], r: [0, -P4, P4], b: SPR },
    rl2: { p: [-4, 15, 1], r: [0, P8, -SM], b: SPL }, ll2: { p: [4, 15, 1], r: [0, -P8, SM], b: SPR },
    rl3: { p: [-4, 15, 0], r: [0, -P8, -SM], b: SPL }, ll3: { p: [4, 15, 0], r: [0, P8, SM], b: SPR },
    rl4: { p: [-4, 15, -1], r: [0, -P4, -P4], b: SPL }, ll4: { p: [4, 15, -1], r: [0, P4, P4], b: SPR }
  };
  var LEG12 = [[0, 16, -2, 0, -2, 4, 12, 4, 0]], LEG12M = [[0, 16, -2, 0, -2, 4, 12, 4, 0, 1]], H2 = Math.PI / 2;
  var MODEL_COW = {
    head: { p: [0, 4, -8], b: [[0, 0, -4, -4, -6, 8, 8, 6, 0], [22, 0, -5, -5, -4, 1, 3, 1, 0], [22, 0, 4, -5, -4, 1, 3, 1, 0]] },
    body: { p: [0, 5, 2], r: [H2, 0, 0], b: [[18, 4, -6, -10, -7, 12, 18, 10, 0], [52, 0, -2, 2, -8, 4, 6, 1, 0]] },
    right_hind_leg: { p: [-4, 12, 7], b: LEG12 }, left_hind_leg: { p: [4, 12, 7], b: LEG12M },
    right_front_leg: { p: [-4, 12, -6], b: LEG12 }, left_front_leg: { p: [4, 12, -6], b: LEG12M }
  };
  var LEG6 = [[0, 16, -2, 0, -2, 4, 6, 4, 0]], LEG6M = [[0, 16, -2, 0, -2, 4, 6, 4, 0, 1]];
  var MODEL_PIG = {
    head: { p: [0, 12, -6], b: [[0, 0, -4, -4, -8, 8, 8, 8, 0], [16, 16, -2, 0, -9, 4, 3, 1, 0]] },
    body: { p: [0, 11, 2], r: [H2, 0, 0], b: [[28, 8, -5, -10, -7, 10, 16, 8, 0]] },
    right_hind_leg: { p: [-3, 18, 7], b: LEG6 }, left_hind_leg: { p: [3, 18, 7], b: LEG6M },
    right_front_leg: { p: [-3, 18, -5], b: LEG6 }, left_front_leg: { p: [3, 18, -5], b: LEG6M }
  };
  var MODEL_SHEEP = {
    head: { p: [0, 6, -8], b: [[0, 0, -3, -4, -6, 6, 6, 8, 0]] },
    body: { p: [0, 5, 2], r: [H2, 0, 0], b: [[28, 8, -4, -10, -7, 8, 16, 6, 0]] },
    right_hind_leg: { p: [-3, 12, 7], b: LEG12 }, left_hind_leg: { p: [3, 12, 7], b: LEG12M },
    right_front_leg: { p: [-3, 12, -5], b: LEG12 }, left_front_leg: { p: [3, 12, -5], b: LEG12M }
  };
  var FUR_LEG = [[0, 16, -2, 0, -2, 4, 6, 4, 0.5]];
  var MODEL_SHEEP_FUR = {
    head: { p: [0, 6, -8], b: [[0, 0, -3, -4, -4, 6, 6, 6, 0.6]] },
    body: { p: [0, 5, 2], r: [H2, 0, 0], b: [[28, 8, -4, -10, -7, 8, 16, 6, 1.75]] },
    right_hind_leg: { p: [-3, 12, 7], b: FUR_LEG }, left_hind_leg: { p: [3, 12, 7], b: FUR_LEG },
    right_front_leg: { p: [-3, 12, -5], b: FUR_LEG }, left_front_leg: { p: [3, 12, -5], b: FUR_LEG }
  };
  var MODEL_CHICKEN = {
    head: { p: [0, 15, -4], b: [[0, 0, -2, -6, -2, 4, 6, 3, 0], [14, 0, -2, -4, -4, 4, 2, 2, 0], [14, 4, -1, -2, -3, 2, 2, 2, 0]] },
    body: { p: [0, 16, 0], r: [H2, 0, 0], b: [[0, 9, -3, -4, -3, 6, 8, 6, 0]] },
    right_leg: { p: [-2, 19, 1], b: [[26, 0, -1, 0, -3, 3, 5, 3, 0]] },
    left_leg: { p: [1, 19, 1], b: [[26, 0, -1, 0, -3, 3, 5, 3, 0]] },
    right_wing: { p: [-4, 13, 0], b: [[24, 13, 0, 0, -3, 1, 4, 6, 0]] },
    left_wing: { p: [4, 13, 0], b: [[24, 13, -1, 0, -3, 1, 4, 6, 0]] }
  };
  var MODEL_VILLAGER = {
    head: { p: [0, 0, 0], b: [[0, 0, -4, -10, -4, 8, 10, 8, 0], [32, 0, -4, -10, -4, 8, 10, 8, 0.51], [24, 0, -1, -3, -6, 2, 4, 2, 0]] },
    body: { p: [0, 0, 0], b: [[16, 20, -4, 0, -3, 8, 12, 6, 0], [0, 38, -4, 0, -3, 8, 20, 6, 0.5]] },
    arms: { p: [0, 3, -1], r: [-0.75, 0, 0], b: [[44, 22, -8, -2, -2, 4, 8, 4, 0], [44, 22, 4, -2, -2, 4, 8, 4, 0, 1], [40, 38, -4, 2, -2, 8, 4, 4, 0]] },
    right_leg: { p: [-2, 12, 0], b: [[0, 22, -2, 0, -2, 4, 12, 4, 0]] },
    left_leg: { p: [2, 12, 0], b: [[0, 22, -2, 0, -2, 4, 12, 4, 0, 1]] }
  };
  var MODEL_GOLEM = {
    head: { p: [0, -7, -2], b: [[0, 0, -4, -12, -5.5, 8, 10, 8, 0], [24, 0, -1, -5, -7.5, 2, 4, 2, 0]] },
    body: { p: [0, -7, 0], b: [[0, 40, -9, -2, -6, 18, 12, 11, 0], [0, 70, -4.5, 10, -3, 9, 5, 6, 0.5]] },
    right_arm: { p: [0, -7, 0], b: [[60, 21, -13, -2.5, -3, 4, 30, 6, 0]] },
    left_arm: { p: [0, -7, 0], b: [[60, 58, 9, -2.5, -3, 4, 30, 6, 0]] },
    right_leg: { p: [-4, 11, 0], b: [[37, 0, -3.5, -3, -3, 6, 16, 5, 0]] },
    left_leg: { p: [5, 11, 0], b: [[60, 0, -3.5, -3, -3, 6, 16, 5, 0, 1]] }
  };
  var MODEL_GHAST = { body: { p: [0, 17.6, 0], b: [[0, 0, -8, -8, -8, 16, 16, 16, 0]] } };
  [9, 11, 8, 13, 10, 12, 9, 10, 11].forEach(function (len, i) {
    var x = (((i % 3) - (Math.floor(i / 3) % 2) * 0.5 + 0.25) / 2 * 2 - 1) * 5, z = (Math.floor(i / 3) / 2 * 2 - 1) * 5;
    MODEL_GHAST['t' + i] = { p: [x, 24.6, z], b: [[0, 0, -1, 0, -1, 2, len, 2, 0]] };
  });
  var MODEL_SLIME = { cube: { p: [0, 0, 0], b: [[0, 16, -3, 17, -3, 6, 6, 6, 0], [32, 0, -3.25, 18, -3.5, 2, 2, 2, 0], [32, 4, 1.25, 18, -3.5, 2, 2, 2, 0], [32, 8, 0, 21, -3.5, 1, 1, 1, 0], [0, 0, -4, 16, -4, 8, 8, 8, 0]] } };
  var MODEL_MAGMA = { cube: { p: [0, 0, 0], b: [[0, 16, -2, 18, -2, 4, 4, 4, 0]] } };
  for (var mi = 0; mi < 8; mi++) MODEL_MAGMA.cube.b.push([mi === 2 ? 24 : mi === 3 ? 24 : 0, mi === 2 ? 10 : mi === 3 ? 19 : mi, -4, 16 + mi, -4, 8, 1, 8, 0]);
  function blazeModel(t) {
    var m = { head: { p: [0, 0, 0], b: [[0, 0, -4, -4, -4, 8, 8, 8, 0]] } }, f = t * Math.PI * -0.1, i;
    for (i = 0; i < 4; i++) { m['r' + i] = { p: [Math.cos(f) * 9, -2 + Math.cos((i * 2 + t) * 0.25), Math.sin(f) * 9], b: [[0, 16, 0, 0, 0, 2, 8, 2, 0]] }; f++; }
    f = P4 + t * Math.PI * 0.03;
    for (i = 4; i < 8; i++) { m['r' + i] = { p: [Math.cos(f) * 7, 2 + Math.cos((i * 2 + t) * 0.25), Math.sin(f) * 7], b: [[0, 16, 0, 0, 0, 2, 8, 2, 0]] }; f++; }
    f = 0.47123894 + t * Math.PI * -0.05;
    for (i = 8; i < 12; i++) { m['r' + i] = { p: [Math.cos(f) * 5, 11 + Math.cos((i * 1.5 + t) * 0.5), Math.sin(f) * 5], b: [[0, 16, 0, 0, 0, 2, 8, 2, 0]] }; f++; }
    return m;
  }
  // armor (HumanoidArmorModel: outer layer inflated 1 px for helmet/chest/boots, inner 0.5 px for leggings) + elytra
  var ARMOR_OUTER = {
    head: { p: [0, 0, 0], b: [[0, 0, -4, -8, -4, 8, 8, 8, 1]] },
    body: { p: [0, 0, 0], b: [[16, 16, -4, 0, -2, 8, 12, 4, 1]] },
    right_arm: { p: [-5, 2, 0], b: [[40, 16, -3, -2, -2, 4, 12, 4, 1]] },
    left_arm: { p: [5, 2, 0], b: [[40, 16, -1, -2, -2, 4, 12, 4, 1, 1]] },
    right_leg: { p: [-1.9, 12, 0], b: [[0, 16, -2, 0, -2, 4, 12, 4, 1]] },
    left_leg: { p: [1.9, 12, 0], b: [[0, 16, -2, 0, -2, 4, 12, 4, 1, 1]] }
  };
  var ARMOR_INNER = {
    body: { p: [0, 0, 0], b: [[16, 16, -4, 0, -2, 8, 12, 4, 0.5]] },
    right_leg: { p: [-1.9, 12, 0], b: [[0, 16, -2, 0, -2, 4, 12, 4, 0.5]] },
    left_leg: { p: [1.9, 12, 0], b: [[0, 16, -2, 0, -2, 4, 12, 4, 0.5, 1]] }
  };
  var ELYTRA = {
    left_wing: { p: [5, 0, 2], r: [0.2617994, 0, -0.2617994], b: [[22, 0, -10, 0, 0, 10, 20, 2, 1]] },
    right_wing: { p: [-5, 0, 2], r: [0.2617994, 0, 0.2617994], b: [[22, 0, 0, 0, 0, 10, 20, 2, 1, 1]] }
  };
  function armorMat(n) {
    if (!n) return null;
    if (n === 'turtle_helmet') return 'turtle_scute';
    var m = n.split('_')[0];
    if (m === 'golden') m = 'gold';
    return ({ leather: 1, chainmail: 1, iron: 1, gold: 1, diamond: 1, netherite: 1 })[m] ? m : null;
  }
  var LEATHER = [0xA0 / 255, 0x65 / 255, 0x40 / 255];
  var MOBS = {
    ZOMBIFIED_PIGLIN: { t: 'entity/piglin/zombified_piglin', m: MODEL_PIGLIN, biped: 1 },
    PIGLIN: { t: 'entity/piglin/piglin', m: MODEL_PIGLIN, biped: 1 },
    PIGLIN_BRUTE: { t: 'entity/piglin/piglin_brute', m: MODEL_PIGLIN, biped: 1 },
    ZOMBIE: { t: 'entity/zombie/zombie', m: MODEL_ZOMBIE, biped: 1, armsOut: 1 },
    HUSK: { t: 'entity/zombie/husk', m: MODEL_ZOMBIE, biped: 1, armsOut: 1, s: 1.0625 },
    DROWNED: { t: 'entity/zombie/drowned', m: MODEL_ZOMBIE, biped: 1, armsOut: 1 },
    SKELETON: { t: 'entity/skeleton/skeleton', m: MODEL_SKELETON, biped: 1 },
    STRAY: { t: 'entity/skeleton/stray', m: MODEL_SKELETON, biped: 1 },
    BOGGED: { t: 'entity/skeleton/bogged', m: MODEL_SKELETON, biped: 1 },
    WITHER_SKELETON: { t: 'entity/skeleton/wither_skeleton', m: MODEL_SKELETON, biped: 1, s: 1.2 },
    CREEPER: { t: 'entity/creeper/creeper', m: MODEL_CREEPER },
    ENDERMAN: { t: 'entity/enderman/enderman', m: MODEL_ENDERMAN, swing: 0.4 },
    SPIDER: { t: 'entity/spider/spider', m: MODEL_SPIDER },
    CAVE_SPIDER: { t: 'entity/spider/cave_spider', m: MODEL_SPIDER, s: 0.7 },
    COW: { t: 'entity/cow/cow', m: MODEL_COW },
    MOOSHROOM: { t: 'entity/cow/red_mooshroom', m: MODEL_COW },
    PIG: { t: 'entity/pig/pig', m: MODEL_PIG },
    SHEEP: { t: 'entity/sheep/sheep', m: MODEL_SHEEP, fur: 'entity/sheep/sheep_fur' },
    CHICKEN: { t: 'entity/chicken', m: MODEL_CHICKEN },
    VILLAGER: { t: 'entity/villager/villager', m: MODEL_VILLAGER },
    WANDERING_TRADER: { t: 'entity/wandering_trader', m: MODEL_VILLAGER },
    IRON_GOLEM: { t: 'entity/iron_golem/iron_golem', m: MODEL_GOLEM, swing: 0.6 },
    GHAST: { t: 'entity/ghast/ghast', m: MODEL_GHAST, s: 4.5 },
    BLAZE: { t: 'entity/blaze', m: null, blaze: 1 },
    SLIME: { t: 'entity/slime/slime', m: MODEL_SLIME, sized: 1 },
    MAGMA_CUBE: { t: 'entity/slime/magmacube', m: MODEL_MAGMA, sized: 1 }
  };
  function walkPose(hp, hy, walk, amt, armsOut, swing) {
    var sw = walk * 0.6662, a = amt * (swing || 1);
    return function (name) {
      switch (name) {
        case 'head': return [hp, hy, 0];
        case 'right_arm': return [armsOut ? -1.4 : Math.cos(sw + Math.PI) * a, 0, 0];
        case 'left_arm': return [armsOut ? -1.4 : Math.cos(sw) * a, 0, 0];
        case 'right_leg': case 'right_hind_leg': case 'left_front_leg': return [Math.cos(sw) * 1.4 * a, 0, 0];
        case 'left_leg': case 'left_hind_leg': case 'right_front_leg': return [Math.cos(sw + Math.PI) * 1.4 * a, 0, 0];
      }
      return NOR;
    };
  }

  // ---- items (dropped, held, in frames): flat sprites from the block-slot atlas or small block models
  var ITEMS = {}, TEXN = [], ITEMQ = {};   // item name -> ["s", tex...] | ["m", model]; model -> verts (from the worker)
  function slotUV(t, ux, uy) { return [((t % PER_ROW) * SLOT + ux * SLOT) / ATLAS, (Math.floor(t / PER_ROW) * SLOT + (1 - uy) * SLOT) / ATLAS]; }
  // place(ux, uy, uz) maps the item's unit cube (y up) to a world point
  function emitItem(out, name, place, shade) {
    var it = ITEMS[name];
    if (!it) return false;
    var s = shade == null ? 1 : shade;
    if (it[0] === 's') {
      for (var l = 1; l < it.length; l++) {
        var z = 0.5 + (l - 1) * 0.02, C = [[0, 1], [0, 0], [1, 0], [1, 1]];
        var P = C.map(function (c) { return place(c[0], c[1], z); });
        for (var oi = 0; oi < 6; oi++) {
          var k = QORD[oi], uv = slotUV(it[l], C[k][0], C[k][1]);
          out.push(P[k][0], P[k][1], P[k][2], uv[0], uv[1], s, s, s);
        }
      }
      return true;
    }
    var q = ITEMQ[it[1]];
    if (!q) { if (q === undefined) { ITEMQ[it[1]] = null; worker.postMessage({ t: 'item', i: it[1] }); } return false; }
    for (var i = 0; i < q.length; i += 6) {
      var p = place(q[i], q[i + 1], q[i + 2]);
      out.push(p[0], p[1], p[2], q[i + 3], q[i + 4], q[i + 5] * s, q[i + 5] * s, q[i + 5] * s);
    }
    return true;
  }
  function isBlockItem(name) { var it = ITEMS[name]; return it && it[0] === 'm'; }
  // held item in a biped's hand, in the arm's model space, then through the arm's pose
  function heldItem(out, name, parts, armName, pose, xf, side) {
    var arm = parts[armName];
    if (!arm || !name) return;
    var pr = pose(armName), piv = arm.p, blk = isBlockItem(name);
    emitItem(out, name, function (ux, uy, uz) {
      var q = blk ? [piv[0] + side * 1 + (ux - 0.5) * 4, piv[1] + 10 - uy * 4, piv[2] - 3 - uz * 4]
                  : [piv[0] + side * 1 + (uz - 0.5) * 1, piv[1] + 15 - uy * 10, piv[2] + 1 - ux * 10];
      var rel = rotXYZ([q[0] - piv[0], q[1] - piv[1], q[2] - piv[2]], pr);
      return xf([rel[0] + piv[0], rel[1] + piv[1], rel[2] + piv[2]]);
    });
  }
  function drawBiped(out, def, texAt, parts, pose, xf, equip) {
    emitParts(out, parts, texAt, pose, xf);
    if (!equip) return;
    var m, at;
    if ((m = armorMat(equip.HELMET)) && (at = ENT_AT['entity/equipment/humanoid/' + m])) emitParts(out, { head: ARMOR_OUTER.head }, at, pose, xf, m === 'leather' ? LEATHER : null);
    if ((m = armorMat(equip.LEGGINGS)) && (at = ENT_AT['entity/equipment/humanoid_leggings/' + m])) emitParts(out, ARMOR_INNER, at, pose, xf, m === 'leather' ? LEATHER : null);
    if ((m = armorMat(equip.BOOTS)) && (at = ENT_AT['entity/equipment/humanoid/' + m])) emitParts(out, { right_leg: ARMOR_OUTER.right_leg, left_leg: ARMOR_OUTER.left_leg }, at, pose, xf, m === 'leather' ? LEATHER : null);
    if (equip.CHESTPLATE === 'elytra') { if ((at = ENT_AT['entity/equipment/wings/elytra'])) emitParts(out, ELYTRA, at, pose, xf); }
    else if ((m = armorMat(equip.CHESTPLATE)) && (at = ENT_AT['entity/equipment/humanoid/' + m])) emitParts(out, { body: ARMOR_OUTER.body, right_arm: ARMOR_OUTER.right_arm, left_arm: ARMOR_OUTER.left_arm }, at, pose, xf, m === 'leather' ? LEATHER : null);
    heldItem(out, equip.MAIN_HAND, parts, 'right_arm', pose, xf, -1);
    heldItem(out, equip.OFF_HAND, parts, 'left_arm', pose, xf, 1);
  }
  // a player (the bot itself or another player): own skin when known, steve/alex otherwise
  function drawPlayer(out, skinHash, slim, wx, wy, wz, yaw, headYaw, pitch, walk, amt, equip) {
    var sk = skinFor(skinHash), at, parts;
    if (sk) { at = sk.at; parts = sk.legacy ? MODEL_ZOMBIE : (slim ? MODEL_PLAYER_SLIM : MODEL_PLAYER); }
    else {
      at = ENT_AT[slim ? 'entity/player/slim/alex' : 'entity/player/wide/steve'];
      parts = slim ? MODEL_PLAYER_SLIM : MODEL_PLAYER;
    }
    if (!at) return false;
    var hy = Math.max(-1.3, Math.min(1.3, ((headYaw - yaw + 540) % 360 - 180) * Math.PI / 180));
    drawBiped(out, null, at, parts, walkPose(pitch * Math.PI / 180, hy, walk, amt), mobXf(wx, wy, wz, yaw, 0.9375), equip);
    return true;
  }
  function drawMob(out, mob, en, ep, tk, bx, by, bz, nowT) {
    var at = ENT_AT[mob.t];
    if (!at) return false;
    var s = mob.s || 1;
    if (mob.sized) s = Math.max(1, en.size || 1) * 0.999 * (mob.t.indexOf('magma') >= 0 ? 1 : 1);
    var parts = mob.blaze ? blazeModel(nowT / 50) : mob.m;
    var hy = Math.max(-1.3, Math.min(1.3, (((ep.headYaw || ep.yaw || 0) - (ep.yaw || 0) + 540) % 360 - 180) * Math.PI / 180));
    var pose = walkPose((ep.pitch || 0) * Math.PI / 180, hy, tk ? tk.walk : 0, tk ? Math.min(1, tk.speed * 1.5) : 0, mob.armsOut, mob.swing);
    var xf = mobXf(bx, by, bz, ep.yaw || 0, s);
    if (mob.biped) drawBiped(out, mob, at, parts, pose, xf, en.equip);
    else emitParts(out, parts, at, pose, xf);
    if (mob.fur && ENT_AT[mob.fur]) emitParts(out, MODEL_SHEEP_FUR, ENT_AT[mob.fur], pose, xf);
    return true;
  }
  // billboard quad facing the camera (cr / cu = camera right / up)
  function billboard(out, cx, cy, cz, half, cr, cu, uv0, uv1, c) {
    var C = [[-1, 1], [-1, -1], [1, -1], [1, 1]], UV = [[uv0[0], uv0[1]], [uv0[0], uv1[1]], [uv1[0], uv1[1]], [uv1[0], uv0[1]]];
    for (var oi = 0; oi < 6; oi++) {
      var k = QORD[oi], a = C[k][0] * half, b = C[k][1] * half;
      out.push(cx + cr[0] * a + cu[0] * b, cy + cr[1] * a + cu[1] * b, cz + cr[2] * a + cu[2] * b, UV[k][0], UV[k][1], c[0], c[1], c[2]);
    }
  }
  var PROJ_ITEM = { ENDER_PEARL: 'ender_pearl', SNOWBALL: 'snowball', EGG: 'egg', FIREBALL: 'fire_charge', SMALL_FIREBALL: 'fire_charge',
    POTION: 'splash_potion', EXPERIENCE_BOTTLE: 'experience_bottle', FIREWORK_ROCKET: 'firework_rocket', EYE_OF_ENDER: 'ender_eye',
    DRAGON_FIREBALL: 'dragon_breath', WIND_CHARGE: 'wind_charge', TRIDENT: 'trident', LLAMA_SPIT: 'white_dye' };
  var XP_LEVELS = [2477, 1237, 617, 307, 149, 73, 37, 17, 7, 3];
  function xpIcon(v) { for (var i = 0; i < XP_LEVELS.length; i++) if (v >= XP_LEVELS[i]) return 10 - i; return 0; }
  // one non-mob entity (items, orbs, projectiles, frames); returns false when it has no special look
  function drawThing(out, en, ep, bx, by, bz, nowT, cr, cu) {
    var t = en.type, sp, id = +en.id || 0;
    if (t === 'ITEM' && en.item) {
      var spin = (nowT / 1000 * 1.2 + id * 0.7) % (Math.PI * 2), bob = Math.sin(nowT / 500 + id) * 0.1 + 0.1;
      var blk = isBlockItem(en.item), sz = blk ? 0.25 : 0.5, n = en.count > 32 ? 3 : en.count > 1 ? 2 : 1, cs = Math.cos(spin), sn = Math.sin(spin);
      for (var c = 0; c < n; c++) {
        var ox = c * 0.06, oy = c * 0.04, oz = -c * 0.05;
        emitItem(out, en.item, function (ux, uy, uz) {
          var lx = (ux - 0.5) * sz + ox, ly = uy * sz + oy, lz = (uz - 0.5) * (blk ? sz : 0.06) + oz;
          return [bx + lx * cs + lz * sn, by + bob + ly, bz - lx * sn + lz * cs];
        });
      }
      return true;
    }
    if (t === 'EXPERIENCE_ORB' && (sp = ENT_AT['entity/experience_orb'])) {
      var ic = xpIcon(en.exp || 1), f = nowT / 50 / 2, u0 = sp[0] + (ic % 4) * 16, v0 = sp[1] + Math.floor(ic / 4) * 16;
      var col = [(Math.sin(f) + 1) * 0.5, 1, (Math.sin(f + 4.1887903) + 1) * 0.1];
      billboard(out, bx, by + 0.15, bz, 0.15, cr, cu, [u0 / ATLAS, v0 / ATLAS], [(u0 + 16) / ATLAS, (v0 + 16) / ATLAS], col);
      return true;
    }
    if ((t === 'ARROW' || t === 'SPECTRAL_ARROW') && (sp = ENT_AT[t === 'ARROW' ? 'entity/projectiles/arrow' : 'entity/projectiles/spectral_arrow'])) {
      var yw = (ep.yaw || 0) * Math.PI / 180, pt = (ep.pitch || 0) * Math.PI / 180;
      var d = [Math.sin(yw) * Math.cos(pt), Math.sin(pt), Math.cos(yw) * Math.cos(pt)];
      var side = [Math.cos(yw), 0, -Math.sin(yw)], up = [d[1] * side[2] - d[2] * side[1], d[2] * side[0] - d[0] * side[2], d[0] * side[1] - d[1] * side[0]];
      [side, up].forEach(function (w) {
        var C = [[-0.25, 0.08], [-0.25, -0.08], [0.25, -0.08], [0.25, 0.08]], UV = [[0, 0], [0, 5], [16, 5], [16, 0]];
        for (var oi = 0; oi < 6; oi++) {
          var k = QORD[oi];
          out.push(bx + d[0] * C[k][0] + w[0] * C[k][1], by + 0.05 + d[1] * C[k][0] + w[1] * C[k][1], bz + d[2] * C[k][0] + w[2] * C[k][1],
            (sp[0] + UV[k][0]) / ATLAS, (sp[1] + UV[k][1]) / ATLAS, 1, 1, 1);
        }
      });
      return true;
    }
    if (PROJ_ITEM[t] && ITEMS[PROJ_ITEM[t]] && ITEMS[PROJ_ITEM[t]][0] === 's') {
      var ti = ITEMS[PROJ_ITEM[t]][1], half = t === 'FIREBALL' ? 0.5 : 0.15;
      billboard(out, bx, by + half, bz, half, cr, cu, slotUV(ti, 0, 1), slotUV(ti, 1, 0), [1, 1, 1]);
      return true;
    }
    if (t === 'ITEM_FRAME' || t === 'GLOW_ITEM_FRAME') {
      var fy = (ep.yaw || 0) * Math.PI / 180, fp = (ep.pitch || 0) * Math.PI / 180;
      var nrm = [-Math.sin(fy) * Math.cos(fp), -Math.sin(fp), Math.cos(fy) * Math.cos(fp)], rt, upv;
      if (Math.abs(nrm[1]) > 0.9) { rt = [Math.cos(fy), 0, Math.sin(fy)]; upv = [-Math.sin(fy) * nrm[1], 0, Math.cos(fy) * nrm[1]]; }
      else { rt = [nrm[2], 0, -nrm[0]]; var rl = Math.hypot(rt[0], rt[2]) || 1; rt = [rt[0] / rl, 0, rt[2] / rl]; upv = [nrm[1] * rt[2] - nrm[2] * rt[1], nrm[2] * rt[0] - nrm[0] * rt[2], nrm[0] * rt[1] - nrm[1] * rt[0]]; }
      var cx = bx, cy = by, cz = bz;
      if (Math.abs(nrm[1]) <= 0.9) cy += 0;
      var fslot = TEXN.indexOf(t === 'ITEM_FRAME' ? 'block/item_frame' : 'block/glow_item_frame');
      var place = function (ux, uy, uz, hw, dz) {
        var a = (ux - 0.5) * hw, b = (uy - 0.5) * hw, z = (uz - 0.5) * 0.02 + dz;
        return [cx + rt[0] * a + upv[0] * b + nrm[0] * z, cy + rt[1] * a + upv[1] * b + nrm[1] * z, cz + rt[2] * a + upv[2] * b + nrm[2] * z];
      };
      if (fslot >= 0) {
        var C2 = [[0, 1], [0, 0], [1, 0], [1, 1]];
        for (var oi2 = 0; oi2 < 6; oi2++) {
          var k2 = QORD[oi2], pp = place(C2[k2][0], C2[k2][1], 0.5, 0.75, -0.03), uv2 = slotUV(fslot, C2[k2][0], C2[k2][1]);
          out.push(pp[0], pp[1], pp[2], uv2[0], uv2[1], 0.9, 0.9, 0.9);
        }
      }
      if (en.item && !(en.map != null && MAPS[en.map] && MAPS[en.map].state === 'ok'))
        emitItem(out, en.item, function (ux, uy, uz) { return place(ux, uy, uz, 0.5, 0.0); });
      return true;
    }
    return false;
  }

  // ---- block entities (chests, shulker boxes, beds, signs): drawn with their entity models, once per section mesh
  var BEDEF = {};
  var CHEST_M = [
    { bottom: { p: [0, 0, 0], b: [[0, 19, 1, 0, 1, 14, 10, 14, 0]] }, lid: { p: [0, 9, 1], b: [[0, 0, 1, 0, 0, 14, 5, 14, 0]] }, lock: { p: [0, 9, 1], b: [[0, 0, 7, -2, 14, 2, 4, 1, 0]] } },
    { bottom: { p: [0, 0, 0], b: [[0, 19, 0, 0, 1, 15, 10, 14, 0]] }, lid: { p: [0, 9, 1], b: [[0, 0, 0, 0, 0, 15, 5, 14, 0]] }, lock: { p: [0, 9, 1], b: [[0, 0, 0, -2, 14, 1, 4, 1, 0]] } },
    { bottom: { p: [0, 0, 0], b: [[0, 19, 1, 0, 1, 15, 10, 14, 0]] }, lid: { p: [0, 9, 1], b: [[0, 0, 1, 0, 0, 15, 5, 14, 0]] }, lock: { p: [0, 9, 1], b: [[0, 0, 15, -2, 14, 1, 4, 1, 0]] } }
  ];
  var SHULKER_M = { base: { p: [0, 24, 0], b: [[0, 28, -8, -8, -8, 16, 8, 16, 0]] }, lid: { p: [0, 24, 0], b: [[0, 0, -8, -16, -8, 16, 12, 16, 0]] } };
  var BED_M = [
    { mattress: { p: [0, 0, 0], b: [[0, 22, 0, 0, 0, 16, 16, 6, 0]] }, l: { p: [0, 0, 0], r: [H2, 0, 0], b: [[50, 0, 0, 6, -16, 3, 3, 3, 0]] }, r: { p: [0, 0, 0], r: [H2, 0, 3 * H2], b: [[50, 12, -16, 6, -16, 3, 3, 3, 0]] } },
    { mattress: { p: [0, 0, 0], b: [[0, 0, 0, 0, 0, 16, 16, 6, 0]] }, l: { p: [0, 0, 0], r: [H2, 0, H2], b: [[50, 6, 0, 6, 0, 3, 3, 3, 0]] }, r: { p: [0, 0, 0], r: [H2, 0, Math.PI], b: [[50, 18, -16, 6, 0, 3, 3, 3, 0]] } }
  ];
  var SIGN_M = [{ board: { p: [0, 0, 0], b: [[0, 0, -12, -14, -1, 24, 12, 2, 0]] }, stick: { p: [0, 0, 0], b: [[0, 14, -1, -2, -1, 2, 14, 2, 0]] } },
                { board: { p: [0, 0, 0], b: [[0, 0, -12, -14, -1, 24, 12, 2, 0]] } }];
  var F4YROT = [0, 90, 180, 270];   // facing south/west/north/east -> vanilla toYRot
  function noPose() { return NOR; }
  function rotY(x, z, deg) { var a = deg * Math.PI / 180, c = Math.cos(a), s = Math.sin(a); return [x * c + z * s, -x * s + z * c]; }
  function buildBE(list) {          // list: [x, y, z, state, ...] (section-local)
    var out = [];
    for (var i = 0; i < list.length; i += 4) {
      var d = BEDEF[list[i + 3]], at = d && ENT_AT[d[1]];
      if (!at) continue;
      var X = list[i], Y = list[i + 1], Z = list[i + 2], kind = d[0], a = d[2], b = d[3], xf;
      if (kind === 'chest') {
        xf = (function (deg) { return function (q) { var r = rotY(q[0] / 16 - 0.5, q[2] / 16 - 0.5, deg); return [X + r[0] + 0.5, Y + q[1] / 16, Z + r[1] + 0.5]; }; })(-F4YROT[a]);
        emitParts(out, CHEST_M[b] || CHEST_M[0], at, noPose, xf);
      } else if (kind === 'shulker') {
        xf = (function (f) {
          return function (q) {
            var x = q[0] / 16, y = (24 - q[1]) / 16 - 0.5, z = -q[2] / 16, t;
            if (f === 0) { y = -y; z = -z; }
            else if (f === 2) { t = y; y = z; z = -t; }
            else if (f === 3) { t = y; y = -z; z = t; }
            else if (f === 4) { t = x; x = -y; y = t; }
            else if (f === 5) { t = x; x = y; y = -t; }
            return [X + 0.5 + x, Y + 0.5 + y, Z + 0.5 + z];
          };
        })(a);
        emitParts(out, SHULKER_M, at, noPose, xf);
      } else if (kind === 'bed') {
        xf = (function (deg) {
          var r = (180 + deg) * Math.PI / 180, c = Math.cos(r), s = Math.sin(r);
          return function (q) {
            var x = q[0] / 16 - 0.5, y = q[1] / 16 - 0.5, z = q[2] / 16 - 0.5;
            var x2 = x * c - y * s + 0.5, y2 = x * s + y * c + 0.5, z2 = z + 0.5;
            return [X + x2, Y + 0.5625 - z2, Z + y2];
          };
        })(F4YROT[a]);
        emitParts(out, BED_M[b], at, noPose, xf);
      } else if (kind === 'sign') {
        var wall = b === 1, deg = wall ? -F4YROT[a] : -a * 22.5;
        xf = (function (deg, wall) {
          return function (q) {
            var x = q[0] / 16 * (2 / 3), y = -q[1] / 16 * (2 / 3), z = -q[2] / 16 * (2 / 3);
            if (wall) { y -= 0.3125; z -= 0.4375; }
            var r = rotY(x, z, deg);
            return [X + 0.5 + r[0], Y + 0.5 + y, Z + 0.5 + r[1]];
          };
        })(deg, wall);
        emitParts(out, SIGN_M[wall ? 1 : 0], at, noPose, xf);
      }
    }
    return out.length ? new Float32Array(out) : null;
  }

  // per-entity smoothing: previous + current sample, plus distance walked (drives the limb swing)
  var track = {};
  function trackEntities(list) {
    var now = performance.now(), seen = {};
    for (var i = 0; i < list.length; i++) {
      var e = list[i], t = track[e.id];
      seen[e.id] = 1;
      if (!t) { track[e.id] = { a: e, b: e, at: now, walk: 0, speed: 0 }; continue; }
      var c = entPose(t, now);
      var moved = Math.hypot(e.x - t.b.x, e.z - t.b.z), dt = Math.max(0.02, (now - t.at) / 1000);
      t.speed = t.speed * 0.6 + Math.min(1, moved / dt / 4.3) * 0.4;      // 0 standing .. 1 sprinting-ish
      t.a = c; t.b = e; t.at = now;
    }
    for (var k in track) if (!seen[k]) delete track[k];
  }
  function lerpAng(a, b, t) { var d = ((b - a + 540) % 360) - 180; return a + d * t; }
  function entPose(t, now) {
    var f = Math.min(1, (now - t.at) / 50), a = t.a, b = t.b;
    return { x: a.x + (b.x - a.x) * f, y: a.y + (b.y - a.y) * f, z: a.z + (b.z - a.z) * f,
             yaw: lerpAng(+a.yaw || 0, +b.yaw || 0, f), headYaw: lerpAng(+(a.headYaw || a.yaw) || 0, +(b.headYaw || b.yaw) || 0, f),
             pitch: (+a.pitch || 0) + ((+b.pitch || 0) - (+a.pitch || 0)) * f };
  }

  var ENT_SIZE = {
    PLAYER: [0.6, 1.8], ITEM: [0.25, 0.25], EXPERIENCE_ORB: [0.4, 0.4], GHAST: [4, 4], STRIDER: [0.9, 1.7], HOGLIN: [1.4, 1.4],
    ZOGLIN: [1.4, 1.4], BOAT: [1.4, 0.56], MINECART: [0.98, 0.7], ITEM_FRAME: [0.75, 0.75], ARMOR_STAND: [0.5, 1.975],
    END_CRYSTAL: [2, 2], FALLING_BLOCK: [0.98, 0.98], TNT: [0.98, 0.98], WITCH: [0.6, 1.95], PILLAGER: [0.6, 1.95],
    VINDICATOR: [0.6, 1.95], EVOKER: [0.6, 1.95], RAVAGER: [1.95, 2.2], HORSE: [1.4, 1.6], WOLF: [0.6, 0.85], CAT: [0.6, 0.7],
    SHULKER: [1, 1], PHANTOM: [0.9, 0.5], WITHER: [0.9, 3.5], ENDER_DRAGON: [16, 8], BEE: [0.7, 0.6], FOX: [0.6, 0.7]
  };
  var ENT_COL = { PLAYER: [0.3, 0.75, 1], HOGLIN: [0.7, 0.45, 0.35], STRIDER: [0.6, 0.25, 0.25], SHULKER: [0.6, 0.4, 0.6] };
  var entBuf = gl.createBuffer();
  function boxVerts(out, x0, y0, z0, x1, y1, z1, c) {
    var W = WHITE_SLOT, u = ((W % PER_ROW) * SLOT + 8) / ATLAS, v = (Math.floor(W / PER_ROW) * SLOT + 8) / ATLAS;
    var F = [[[x0, y1, z0], [x0, y1, z1], [x1, y1, z1], [x1, y1, z0], 1], [[x0, y0, z1], [x0, y0, z0], [x1, y0, z0], [x1, y0, z1], 0.5],
      [[x1, y1, z0], [x1, y0, z0], [x0, y0, z0], [x0, y1, z0], 0.8], [[x0, y1, z1], [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], 0.8],
      [[x0, y1, z0], [x0, y0, z0], [x0, y0, z1], [x0, y1, z1], 0.6], [[x1, y1, z1], [x1, y0, z1], [x1, y0, z0], [x1, y1, z0], 0.6]];
    for (var i = 0; i < 6; i++) {
      var f = F[i], s = f[4];
      [0, 1, 2, 0, 2, 3].forEach(function (k) { out.push(f[k][0], f[k][1], f[k][2], u, v, c[0] * s, c[1] * s, c[2] * s); });
    }
  }

  // ------------------------------------------------------------------------------------------- render loop
  var fps = 0, frames = 0, fpsAt = performance.now(), camRay = null, rayAt = 0, camDist = null;
  function sky() {
    if (SCHEM) return [0.09, 0.11, 0.13];
    if (dim.indexOf('NETHER') >= 0 || dim.indexOf('nether') >= 0) return [0.2, 0.03, 0.03];
    if (dim.indexOf('END') >= 0 || dim.indexOf('end') >= 0) return [0.06, 0.04, 0.09];
    return [0.47, 0.65, 1.0];
  }
  function bindVerts(b) {
    gl.bindBuffer(gl.ARRAY_BUFFER, b);
    gl.vertexAttribPointer(L.P, 3, gl.FLOAT, false, 32, 0);
    gl.vertexAttribPointer(L.T, 2, gl.FLOAT, false, 32, 12);
    gl.vertexAttribPointer(L.C, 3, gl.FLOAT, false, 32, 20);
  }
  var maxFps = Math.max(0, Math.min(120, +new URLSearchParams(location.search).get('fps') || 0)), lastDraw = 0;
  feedMode();
  function frame() {
    requestAnimationFrame(frame);
    if (maxFps) {                     // capped (Cam Wall background tile): skip this frame, the canvas keeps the last one
      var tnow = performance.now();
      if (tnow - lastDraw < 1000 / maxFps - 4) return;
      lastDraw = tnow;
    }
    var dpr = Math.min(2, devicePixelRatio || 1), w = Math.round(cv.clientWidth * dpr), h = Math.round(cv.clientHeight * dpr);
    if (cv.width !== w || cv.height !== h) { cv.width = w; cv.height = h; }
    gl.viewport(0, 0, w, h);
    var sk = sky();
    gl.clearColor(sk[0], sk[1], sk[2], 1);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    var p = curPose();
    frames++;
    if (performance.now() - fpsAt > 1000) { fps = frames; frames = 0; fpsAt = performance.now(); hud(p); }
    if (!p || !origin) return;
    // camera, in origin-relative space
    var ex = p.x - origin[0], ey = p.y - origin[1] + 1.62, ez = p.z - origin[2];
    var yaw = p.yaw * Math.PI / 180, pit = Math.max(-89.5, Math.min(89.5, p.pitch)) * Math.PI / 180;
    var lx = -Math.sin(yaw) * Math.cos(pit), ly = -Math.sin(pit), lz = Math.cos(yaw) * Math.cos(pit);
    var eye, ctr;
    if (cam === '1st') { eye = [ex, ey, ez]; ctr = [ex + lx, ey + ly, ez + lz]; }
    else {
      // 3rd person / orbit: back away from a pivot, but stop short of the first solid block (camera collision)
      var piv, dir, want;
      if (cam === '3rd') { piv = [ex, ey, ez]; var dl = Math.hypot(lx, ly - 0.15, lz) || 1; dir = [-lx / dl, -(ly - 0.15) / dl, -lz / dl]; want = 4; }
      else {
        var oy = orbit.yaw * Math.PI / 180, op = orbit.pitch * Math.PI / 180;
        piv = [ex + pan[0], ey - 0.6 + pan[1], ez + pan[2]]; dir = [Math.sin(oy) * Math.cos(op), Math.sin(op), Math.cos(oy) * Math.cos(op)]; want = orbit.dist;
      }
      var rk = cam + Math.round(dir[0] * 50) + ',' + Math.round(dir[1] * 50) + ',' + Math.round(dir[2] * 50) + ',' + Math.round(want);
      var now2 = performance.now();
      if (!SCHEM && now2 - rayAt > 100) {
        rayAt = now2;
        worker.postMessage({ t: 'ray', p: [piv[0] + origin[0], piv[1] + origin[1], piv[2] + origin[2]], v: dir, d: want, k: rk });
      }
      var lim = !SCHEM && camRay && camRay.d < want ? Math.max(0.4, camRay.d - 0.3) : want;
      camDist = camDist == null ? lim : (lim < camDist ? lim : camDist + (lim - camDist) * 0.15);
      eye = [piv[0] + dir[0] * camDist, piv[1] + dir[1] * camDist, piv[2] + dir[2] * camDist];
      ctr = piv;
    }
    var view = look([0, 0, 0], [ctr[0] - eye[0], ctr[1] - eye[1], ctr[2] - eye[2]]);   // camera at 0; geometry offset by -eye
    var mvp = mul(persp(70 * Math.PI / 180, w / h || 1, SCHEM ? 0.2 : 0.05, SCHEM ? 6000 : 1000), view);
    var fx = ctr[0] - eye[0], fy = ctr[1] - eye[1], fz = ctr[2] - eye[2], fl = Math.hypot(fx, fy, fz) || 1;
    fx /= fl; fy /= fl; fz /= fl;
    var rx = -fz, rz = fx, rl = Math.hypot(rx, rz) || 1; rx /= rl; rz /= rl;
    lastCam = { e: eye, f: [fx, fy, fz], r: [rx, 0, rz], u: [-rz * fy, rz * fx - rx * fz, rx * fy] };
    gl.useProgram(prog);
    gl.uniformMatrix4fv(L.M, false, mvp);
    gl.uniform3f(L.F, sk[0], sk[1], sk[2]);
    gl.uniform2f(L.R, SCHEM ? 1e6 : radius * 0.75, SCHEM ? 1e6 + 1 : radius * 1.15);
    gl.uniform1f(L.G, 1.0);
    gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, tex); gl.uniform1i(L.S, 0);
    var tris = 0, keys = Object.keys(sections), s, i;
    // opaque + cutout
    gl.disable(gl.BLEND); gl.depthMask(true); gl.uniform1f(L.A, 0.5); gl.disable(gl.CULL_FACE);
    for (i = 0; i < keys.length; i++) {
      s = sections[keys[i]];
      if (!s.sb) continue;
      gl.uniform3f(L.O, s.x - origin[0] - eye[0], s.y - origin[1] - eye[1], s.z - origin[2] - eye[2]);
      bindVerts(s.sb); gl.drawArrays(gl.TRIANGLES, 0, s.sn); tris += s.sn / 3;
    }
    for (i = 0; i < keys.length; i++) {          // block entities (chests, shulkers, beds, signs)
      s = sections[keys[i]];
      if (!s.eb) continue;
      gl.uniform3f(L.O, s.x - origin[0] - eye[0], s.y - origin[1] - eye[1], s.z - origin[2] - eye[2]);
      bindVerts(s.eb); gl.drawArrays(gl.TRIANGLES, 0, s.en); tris += s.en / 3;
    }
    // entities (untextured boxes on the white atlas slot)
    if (showEnts) {
      var ev = [];
      var nowT = performance.now();
      var camR = [view[0], view[4], view[8]], camU = [view[1], view[5], view[9]];
      for (i = 0; i < ents.length; i++) {
        var en = ents[i], tk = track[en.id], ep = tk ? entPose(tk, nowT) : en, mob = MOBS[en.type];
        var bx = ep.x - origin[0], by = ep.y - origin[1], bz = ep.z - origin[2];
        if (tk) tk.walk += tk.speed * 0.35;
        if (en.type === 'PLAYER' && drawPlayer(ev, en.skin, en.slim, bx, by, bz, ep.yaw || 0, ep.headYaw || ep.yaw || 0, ep.pitch || 0,
            tk ? tk.walk : 0, tk ? Math.min(1, tk.speed * 1.5) : 0, en.equip)) continue;
        if (mob && drawMob(ev, mob, en, ep, tk, bx, by, bz, nowT)) continue;
        if (drawThing(ev, en, ep, bx, by, bz, nowT, camR, camU)) continue;
        var sz = ENT_SIZE[en.type] || [0.6, 0.9], c = ENT_COL[en.type] || [0.85, 0.85, 0.85];
        boxVerts(ev, bx - sz[0] / 2, by, bz - sz[0] / 2, bx + sz[0] / 2, by + sz[1], bz + sz[0] / 2, c);
      }
      if (cam !== '1st') {
        var me = lastState || {}, mySkin = me.skin || (selfSkin && selfSkin.skin), mySlim = me.skin ? me.slim : (selfSkin && selfSkin.slim);
        if (!drawPlayer(ev, mySkin, mySlim, ex, ey - 1.62, ez, p.yaw, p.yaw, p.pitch, 0, 0, me.equip || invEquip))
          boxVerts(ev, ex - 0.3, ey - 1.62, ez - 0.3, ex + 0.3, ey + 0.18, ez + 0.3, [0.3, 1, 0.5]);
      }
      if (ev.length) {
        gl.uniform3f(L.O, -eye[0], -eye[1], -eye[2]);
        bindVerts(entBuf); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(ev), gl.DYNAMIC_DRAW);
        gl.drawArrays(gl.TRIANGLES, 0, ev.length / 8);
      }
    }
    drawDecals(eye);          // sign text + framed map art
    // translucent (water, glass, ice...)
    gl.enable(gl.BLEND); gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA); gl.depthMask(false); gl.uniform1f(L.A, 0.0);
    for (i = 0; i < keys.length; i++) {
      s = sections[keys[i]];
      if (!s.tb) continue;
      gl.uniform3f(L.O, s.x - origin[0] - eye[0], s.y - origin[1] - eye[1], s.z - origin[2] - eye[2]);
      bindVerts(s.tb); gl.drawArrays(gl.TRIANGLES, 0, s.tn); tris += s.tn / 3;
    }
    gl.uniform1f(L.G, 0.5);
    for (i = 0; i < keys.length; i++) {          // build ghost: blocks still to place (blue) or wrong (red)
      s = sections[keys[i]];
      if (!s.gb) continue;
      gl.uniform3f(L.O, s.x - origin[0] - eye[0], s.y - origin[1] - eye[1], s.z - origin[2] - eye[2]);
      bindVerts(s.gb); gl.drawArrays(gl.TRIANGLES, 0, s.gn); tris += s.gn / 3;
    }
    gl.uniform1f(L.G, 1.0);
    gl.depthMask(true);
    stats.sections = keys.length; stats.tris = tris;
  }
  function hud(p) {
    if (SCHEM) {
      var hl = ['<b>' + SCHEM + '</b>' + (EMBED ? '' : ' &nbsp;' + fps + ' fps')];
      if (schem) hl.push(schem.sx + ' × ' + schem.sy + ' × ' + schem.sz + ' · ' + schem.n.toLocaleString() + ' blocks · textures ' + VER);
      if (picked) hl.push('<b>' + picked[0] + ' ' + picked[1] + ' ' + picked[2] + '</b> layer ' + (picked[1] + 1) + '<br>' + stateName(picked[3]).replace(/\[/, '<br>['));
      else hl.push(EMBED ? 'click a block to see what it is' : 'drag to turn · right-drag or shift-drag to move · wheel to zoom · click a block to see what it is');
      $('hud').innerHTML = hl.join('<br>');
      return;
    }
    var gm = 0, gw = 0;
    Object.keys(sections).forEach(function (k) { gm += sections[k].gm || 0; gw += sections[k].gw || 0; });
    var gline = ghostOn && ghostInfo ? 'ghost ' + ghostInfo.file + ': ' + gm + ' to place' + (gw ? ', <span style="color:#f88">' + gw + ' wrong</span>' : '') + ' (in view)' : '';
    if (EMBED) {          // compact: position + what's around, details only on the full page
      var cnt = {}; ents.forEach(function (e) { cnt[e.type] = (cnt[e.type] || 0) + 1; });
      var tp = Object.keys(cnt).sort(function (a, b) { return cnt[b] - cnt[a]; }).slice(0, 3);
      $('hud').innerHTML = (p ? '<span class="coordv">' + p.x.toFixed(0) + ' ' + p.y.toFixed(0) + ' ' + p.z.toFixed(0) + '</span>' : 'waiting for position…') + (gline ? '<br>' + gline : '') +
        (tp.length ? '<br>' + tp.map(function (k) { return k.toLowerCase().replace(/_/g, ' ') + ' ×' + cnt[k]; }).join(', ') : '') +
        (feedErr ? '<br><span style="color:#f88">' + feedErr + '</span>' : '');
      return;
    }
    var lines = ['<b>' + INST + '</b> &nbsp;' + fps + ' fps'];
    if (p) lines.push('pos <b class="coordv">' + p.x.toFixed(1) + ' ' + p.y.toFixed(1) + ' ' + p.z.toFixed(1) + '</b> ' + (dim || '').replace('minecraft:', ''));
    else lines.push('waiting for the bot\'s position…');
    lines.push('sections ' + stats.sections + ' · ' + Math.round(stats.tris / 1000) + 'k tris · r' + radius);
    var age = stats.lastBox ? ((Date.now() - stats.lastBox) / 1000).toFixed(1) + 's' : '—';
    lines.push('world feed ' + age + ' ago · ' + stats.boxes + ' updates · ' + Math.round(stats.bytes / 1024) + ' KB');
    if (feedErr) lines.push('<span style="color:#f88">' + feedErr + '</span>');
    if (gline) lines.push(gline);
    var counts = {};
    ents.forEach(function (e) { counts[e.type] = (counts[e.type] || 0) + 1; });
    var top = Object.keys(counts).sort(function (a, b) { return counts[b] - counts[a]; }).slice(0, 5);
    if (top.length) lines.push('nearby: ' + top.map(function (k) { return k.toLowerCase() + ' ×' + counts[k]; }).join(', '));
    $('hud').innerHTML = lines.join('<br>');
  }
  requestAnimationFrame(frame);
})();
