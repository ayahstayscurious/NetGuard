// 2D schematic view (GNS3-style logical diagram) drawn with SVG.
import { utilColor, rgb, nodeBadges, loopLinks, packetCount } from './util.js';

const NS = 'http://www.w3.org/2000/svg';
const el = (tag, attrs = {}, parent) => {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (parent) parent.appendChild(e);
  return e;
};

function icon(kind, g) {
  if (kind === 'router') {
    el('circle', { r: 25, fill: '#0f7e92', stroke: '#6fe6f6', 'stroke-width': 2 }, g);
    const a = { stroke: '#eafcff', 'stroke-width': 3, fill: 'none', 'stroke-linecap': 'round', 'stroke-linejoin': 'round' };
    el('path', { d: 'M0-5V-17M-5-12L0-17L5-12 M0 5V17M-5 12L0 17L5 12 M-19 0H-7M-12-5L-7 0L-12 5 M19 0H7M12-5L7 0L12 5', ...a }, g);
  } else if (kind === 'switch') {
    el('rect', { x: -32, y: -17, width: 64, height: 34, rx: 5, fill: '#0f7388', stroke: '#6fe6f6', 'stroke-width': 2 }, g);
    const a = { stroke: '#eafcff', 'stroke-width': 2.6, fill: 'none', 'stroke-linecap': 'round', 'stroke-linejoin': 'round' };
    el('path', { d: 'M-20-7H18M12-12L18-7L12-2 M20 7H-18M-12 2L-18 7L-12 12', ...a }, g);
  } else if (kind === 'host') {
    el('rect', { x: -21, y: -20, width: 42, height: 28, rx: 3, fill: '#0c1a22', stroke: '#9fe9f5', 'stroke-width': 2 }, g);
    el('rect', { x: -17, y: -16, width: 34, height: 20, fill: '#1583d6' }, g);
    el('path', { d: 'M-4 8V15M-13 16H13', stroke: '#9fe9f5', 'stroke-width': 3, 'stroke-linecap': 'round' }, g);
  } else {
    el('rect', { x: -18, y: -27, width: 36, height: 54, rx: 3, fill: '#141d26', stroke: '#9fe9f5', 'stroke-width': 2 }, g);
    for (let i = 0; i < 5; i++) {
      el('rect', { x: -13, y: -22 + i * 10, width: 26, height: 6, fill: '#263645' }, g);
      el('circle', { cx: -9, cy: -19 + i * 10, r: 1.6, fill: i % 2 ? '#19c2d6' : '#3ddc97' }, g);
    }
  }
}
const HALF = { router: 25, switch: 28, host: 22, server: 26 };
const LABEL_DY = { router: 41, switch: 33, host: 31, server: 42 };

export class View2D {
  constructor(root, topo, onPick) {
    this.root = root; this.topo = topo; this.onPick = onPick;
    this.nodes = {}; this.links = {}; this.beams = []; this.reveal = true; this.state = null;
    const svg = this.svg = el('svg', { viewBox: '0 0 1000 620', preserveAspectRatio: 'xMidYMid meet' });
    root.appendChild(svg);
    const defs = el('defs', {}, svg);
    const pat = el('pattern', { id: 'dots', width: 20, height: 20, patternUnits: 'userSpaceOnUse' }, defs);
    el('circle', { cx: 1, cy: 1, r: 1, fill: '#12303a' }, pat);
    el('rect', { width: 1000, height: 620, fill: 'url(#dots)' }, svg);
    svg.addEventListener('click', (e) => { if (e.target === svg || e.target.tagName === 'rect' && !e.target.closest('g[data-id]')) this.onPick(null); });

    for (const z of Object.values(topo.zones)) {
      const [x, y, w, h] = z.rect;
      el('rect', { x, y, width: w, height: h, rx: 14, fill: 'rgba(25,194,214,.05)', stroke: '#19c2d6', 'stroke-opacity': .55, 'stroke-dasharray': '6 5' }, svg);
      el('text', { x: x + 12, y: y + 18, fill: '#5fb7c6', 'font-size': 11, 'letter-spacing': 2.5, 'font-weight': 600 }, svg).textContent = z.label;
    }
    this.gLinks = el('g', {}, svg); this.gPk = el('g', {}, svg); this.gBeam = el('g', {}, svg); this.gNodes = el('g', {}, svg);

    for (const l of topo.links) {
      const A = topo.byName[l.a], B = topo.byName[l.b];
      const dx = B.pos[0] - A.pos[0], dy = B.pos[1] - A.pos[1], len = Math.hypot(dx, dy), ux = dx / len, uy = dy / len;
      const x1 = A.pos[0] + ux * HALF[A.kind], y1 = A.pos[1] + uy * HALF[A.kind];
      const x2 = B.pos[0] - ux * HALF[B.kind], y2 = B.pos[1] - uy * HALF[B.kind];
      const w = l.kind === 'core' ? (l.capacity >= 100 ? 4 : 2.2) : l.kind === 'uplink' ? 3 : 1.6;
      const g = el('g', { 'data-id': l.id, style: 'cursor:pointer' }, this.gLinks);
      const line = el('line', { x1, y1, x2, y2, stroke: '#19c2d6', 'stroke-width': w, 'stroke-linecap': 'round' }, g);
      el('line', { x1, y1, x2, y2, stroke: 'transparent', 'stroke-width': 16 }, g);
      const da = el('circle', { cx: x1 + ux * 9, cy: y1 + uy * 9, r: 3.4, fill: '#3ddc97', stroke: '#04090d' }, g);
      const db = el('circle', { cx: x2 - ux * 9, cy: y2 - uy * 9, r: 3.4, fill: '#3ddc97', stroke: '#04090d' }, g);
      const f = l.cost > 1 ? 0.3 : 0.5, vertical = Math.abs(ux) < 0.3;
      const mx = x1 + (x2 - x1) * f, my = y1 + (y2 - y1) * f;
      const mono = { 'font-family': 'monospace' };
      let sub = null;
      if (l.kind === 'core') {
        sub = el('text', vertical ? { x: mx + 10, y: my + 14, 'text-anchor': 'start', fill: '#5d8d98', 'font-size': 9.5, ...mono }
          : { x: mx - uy * 13, y: my + ux * 13 + 3, 'text-anchor': 'middle', fill: '#5d8d98', 'font-size': 9.5, ...mono }, g);
        sub.textContent = `${l.subnet} · ${l.capacity}M · cost ${l.cost}`;
      }
      const tag = el('text', vertical ? { x: mx + 10, y: my, 'text-anchor': 'start', 'font-size': 10.5, 'font-weight': 700, fill: '#cfeef4', ...mono }
        : { x: mx + uy * 12, y: my - ux * 12 + 3, 'text-anchor': 'middle', 'font-size': 10.5, 'font-weight': 700, fill: '#cfeef4', ...mono }, g);
      g.addEventListener('click', (e) => { e.stopPropagation(); this._emit('link', l.id, e); });
      const L = { l, line, da, db, tag, x1, y1, x2, y2, len: Math.hypot(x2 - x1, y2 - y1), pk: { ab: [], ba: [] }, n: { ab: 0, ba: 0 }, ok: true, loop: false };
      for (const k of ['ab', 'ba']) for (let i = 0; i < 6; i++) L.pk[k].push(el('circle', { r: l.kind === 'lan' ? 2 : 2.8, fill: '#eaffff', visibility: 'hidden' }, this.gPk));
      this.links[l.id] = L;
    }
    for (const d of topo.devices) {
      const g = el('g', { 'data-id': d.name, transform: `translate(${d.pos[0]},${d.pos[1]})`, style: 'cursor:pointer' }, this.gNodes);
      const halo = el('circle', { r: HALF[d.kind] + 9, fill: 'none', stroke: '#ff4d5e', 'stroke-width': 2.5, visibility: 'hidden' }, g);
      const body = el('g', {}, g); icon(d.kind, body);
      const name = el('text', { y: LABEL_DY[d.kind], 'text-anchor': 'middle', fill: '#e6fbff', 'font-size': 12, 'font-weight': 700, 'font-family': 'monospace' }, g);
      name.textContent = d.name;
      el('text', { y: LABEL_DY[d.kind] + 12, 'text-anchor': 'middle', fill: '#6fa5b1', 'font-size': 9.5, 'font-family': 'monospace' }, g).textContent = d.ip || '';
      const badge = el('text', { y: -HALF[d.kind] - 9, 'text-anchor': 'middle', 'font-size': 9.5, 'font-weight': 700, 'font-family': 'monospace', fill: '#ff7381' }, g);
      g.addEventListener('click', (e) => { e.stopPropagation(); this._emit('node', d.name, e); });
      this.nodes[d.name] = { d, g, body, halo, name, badge };
    }
    const tick = (ms) => { requestAnimationFrame(tick); this._frame(ms / 1000); };
    requestAnimationFrame(tick);
  }

  _emit(type, id, e) {
    const r = this.root.getBoundingClientRect();
    this.onPick({ type, id, x: e.clientX - r.left, y: e.clientY - r.top });
  }
  setReveal(v) { this.reveal = v; if (this.state) this.setState(this.state); }

  setState(st) {
    this.state = st;
    const loops = this.reveal ? loopLinks(st, this.topo) : new Set();
    for (const [name, n] of Object.entries(st.nodes)) {
      const N = this.nodes[name]; if (!N) continue;
      N.body.setAttribute('opacity', n.up ? 1 : 0.28);
      N.halo.setAttribute('visibility', n.up ? 'hidden' : 'visible');
      N.name.setAttribute('fill', n.up ? '#e6fbff' : '#ff4d5e');
      N.badge.textContent = nodeBadges(name, n, this.reveal).map((b) => b.text).join(' · ');
    }
    for (const [id, s] of Object.entries(st.links)) {
      const L = this.links[id]; if (!L) continue;
      const u = Math.max(s.util_ab, s.util_ba);
      L.ok = s.ok; L.loop = s.ok && loops.has(id);
      L.line.setAttribute('stroke', s.ok ? rgb(utilColor(u)) : '#ff4d5e');
      L.line.setAttribute('stroke-dasharray', s.ok ? '' : '3 9');
      const dot = s.ok ? '#3ddc97' : '#ff4d5e';
      L.da.setAttribute('fill', dot); L.db.setAttribute('fill', dot);
      L.n.ab = s.ok ? (L.loop ? 6 : packetCount(s.util_ab)) : 0;
      L.n.ba = s.ok ? (L.loop ? 6 : packetCount(s.util_ba)) : 0;
      const pc = L.loop ? '#ff4d5e' : (u >= 0.95 ? '#ffa23a' : '#eaffff');
      for (const k of ['ab', 'ba']) L.pk[k].forEach((p) => p.setAttribute('fill', pc));
      let txt = '', fill = '#cfeef4';
      if (!s.ok) { txt = 'DOWN'; fill = '#ff4d5e'; }
      else if (L.loop) { txt = 'ROUTING LOOP'; fill = '#ff4d5e'; }
      else if (L.l.kind !== 'lan' && u >= 0.05) { txt = Math.round(u * 100) + '%'; fill = u >= 0.95 ? '#ff7381' : (u >= 0.6 ? '#f5d142' : '#9fe9f5'); }
      L.tag.textContent = txt; L.tag.setAttribute('fill', fill);
    }
  }

  beam(path, ok) {
    if (!path || !path.length) return;
    const pts = path.filter((n) => this.nodes[n]).map((n) => this.topo.byName[n].pos);
    const color = ok ? '#ffcf5a' : '#ff6b6b';
    let node;
    if (pts.length === 1) node = el('circle', { cx: pts[0][0], cy: pts[0][1], r: 30, fill: 'none', stroke: color, 'stroke-width': 3 }, this.gBeam);
    else node = el('polyline', { points: pts.map((p) => p.join(',')).join(' '), fill: 'none', stroke: color, 'stroke-width': 6,
      'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'stroke-dasharray': '14 10' }, this.gBeam);
    this.beams.push({ node, t0: performance.now() / 1000, single: pts.length === 1 });
  }

  _frame(t) {
    if (this.root.classList.contains('hidden')) return;
    for (const L of Object.values(this.links)) {
      const speed = (L.loop ? 190 : 95) / L.len;
      for (const k of ['ab', 'ba']) {
        const n = L.n[k], off = k === 'ba' ? 4 : -4;
        const nx = -(L.y2 - L.y1) / L.len, ny = (L.x2 - L.x1) / L.len;
        L.pk[k].forEach((p, i) => {
          if (i >= n) { p.setAttribute('visibility', 'hidden'); return; }
          let f = (t * speed + i / n) % 1; if (k === 'ba') f = 1 - f;
          p.setAttribute('cx', L.x1 + (L.x2 - L.x1) * f + nx * off);
          p.setAttribute('cy', L.y1 + (L.y2 - L.y1) * f + ny * off);
          p.setAttribute('visibility', 'visible');
        });
      }
      if (!L.ok) L.line.setAttribute('opacity', 0.45 + 0.5 * Math.abs(Math.sin(t * 3))); else L.line.setAttribute('opacity', 1);
    }
    for (const N of Object.values(this.nodes)) if (N.halo.getAttribute('visibility') === 'visible') N.halo.setAttribute('opacity', 0.35 + 0.65 * Math.abs(Math.sin(t * 3)));
    this.beams = this.beams.filter((B) => {
      const age = performance.now() / 1000 - B.t0, k = 1 - age / 2.6;
      if (k <= 0) { B.node.remove(); return false; }
      B.node.setAttribute('opacity', k);
      if (B.single) B.node.setAttribute('r', 30 + age * 22); else B.node.setAttribute('stroke-dashoffset', -age * 120);
      return true;
    });
  }
}
