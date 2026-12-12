// 3D digital twin of the SQU campus network (Three.js, isometric orthographic camera).
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { CSS2DRenderer, CSS2DObject } from 'three/addons/renderers/CSS2DRenderer.js';
import { utilColor, hex, nodeBadges, loopLinks, packetCount } from './util.js';

const S = 22;                       // layout units -> world units
const TEAL = 0x19c2d6, GOLD = 0xffcf5a, RED = 0xff4d5e;
const LABEL_Y = { router: 2.9, switch: 2.5, host: 3.6, server: 5.1 };
const RADIUS = { router: 1.7, switch: 1.9, host: 1.2, server: 1.2 };

function tex(w, h, draw) {
  const c = document.createElement('canvas');
  c.width = w; c.height = h;
  draw(c.getContext('2d'), w, h);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  t.anisotropy = 4;
  return t;
}
function arrow(g, x0, y0, x1, y1, head = 14) {
  const a = Math.atan2(y1 - y0, x1 - x0);
  g.beginPath(); g.moveTo(x0, y0); g.lineTo(x1, y1); g.stroke();
  g.beginPath(); g.moveTo(x1, y1);
  g.lineTo(x1 - head * Math.cos(a - 0.5), y1 - head * Math.sin(a - 0.5));
  g.lineTo(x1 - head * Math.cos(a + 0.5), y1 - head * Math.sin(a + 0.5));
  g.closePath(); g.fill();
}
const routerTop = () => tex(256, 256, (g, w) => {
  g.fillStyle = '#0f8ea3'; g.fillRect(0, 0, w, w);
  g.strokeStyle = g.fillStyle = '#eafcff'; g.lineWidth = 12; g.lineCap = 'round';
  arrow(g, 128, 108, 128, 36, 22); arrow(g, 128, 148, 128, 220, 22);
  arrow(g, 36, 128, 100, 128, 22); arrow(g, 220, 128, 156, 128, 22);
});
const switchTop = () => tex(256, 160, (g, w, h) => {
  g.fillStyle = '#10829a'; g.fillRect(0, 0, w, h);
  g.strokeStyle = g.fillStyle = '#eafcff'; g.lineWidth = 10; g.lineCap = 'round';
  arrow(g, 40, 44, 200, 44, 20); arrow(g, 216, 80, 56, 80, 20); arrow(g, 40, 116, 200, 116, 20);
});
const screenTex = () => tex(128, 96, (g, w, h) => {
  const gr = g.createLinearGradient(0, 0, w, h);
  gr.addColorStop(0, '#0b6fd6'); gr.addColorStop(1, '#19c2d6');
  g.fillStyle = gr; g.fillRect(0, 0, w, h);
  g.fillStyle = 'rgba(255,255,255,.75)';
  for (let i = 0; i < 5; i++) g.fillRect(12, 14 + i * 14, 40 + ((i * 37) % 50), 5);
});
const rackTex = () => tex(128, 256, (g, w, h) => {
  g.fillStyle = '#141d26'; g.fillRect(0, 0, w, h);
  for (let i = 0; i < 12; i++) {
    const y = 10 + i * 20;
    g.fillStyle = '#243240'; g.fillRect(10, y, w - 20, 14);
    g.fillStyle = i % 3 === 0 ? '#3ddc97' : '#19c2d6'; g.fillRect(16, y + 5, 6, 4);
    g.fillStyle = '#5b7486'; g.fillRect(30, y + 5, 60, 3);
  }
});
function textPlane(text, width) {
  const t = tex(1024, 96, (g, w, h) => {
    g.clearRect(0, 0, w, h);
    g.font = '600 54px "Segoe UI", system-ui, sans-serif';
    g.fillStyle = 'rgba(159,233,245,.9)'; g.textBaseline = 'middle';
    let x = 8;
    for (const ch of text) { g.fillText(ch, x, h / 2); x += g.measureText(ch).width + 9; }
  });
  const m = new THREE.Mesh(new THREE.PlaneGeometry(width, width * 96 / 1024),
    new THREE.MeshBasicMaterial({ map: t, transparent: true, depthWrite: false }));
  m.rotation.x = -Math.PI / 2;
  return m;
}

export class View3D {
  constructor(el, topo, onPick) {
    this.el = el; this.topo = topo; this.onPick = onPick;
    this.nodes = {}; this.links = {}; this.beams = []; this.pickables = [];
    this.reveal = true; this.state = null;
    this.scene = new THREE.Scene();
    this.camera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.1, 500);
    this.camera.position.set(38, 36, 44);
    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    el.appendChild(this.renderer.domElement);
    this.labels = new CSS2DRenderer();
    Object.assign(this.labels.domElement.style, { position: 'absolute', top: 0, left: 0, pointerEvents: 'none' });
    el.appendChild(this.labels.domElement);
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.target.set(-0.5, 0, 0.8);
    this.controls.maxPolarAngle = Math.PI * 0.46;
    this.controls.minZoom = 0.5; this.controls.maxZoom = 4;
    this.controls.enableDamping = true;

    this.scene.add(new THREE.AmbientLight(0xbfefff, 1.25));
    const sun = new THREE.DirectionalLight(0xffffff, 1.6); sun.position.set(20, 40, 25); this.scene.add(sun);
    const rim = new THREE.DirectionalLight(0x19c2d6, 0.8); rim.position.set(-30, 15, -20); this.scene.add(rim);

    const grid = new THREE.GridHelper(140, 70, 0x135060, 0x0b2a33); grid.position.y = -0.12; this.scene.add(grid);
    this._zones(); this._nodes(); this._links();

    let down = null;
    const dom = this.renderer.domElement;
    dom.addEventListener('pointerdown', (e) => { down = [e.clientX, e.clientY]; });
    dom.addEventListener('pointerup', (e) => {
      if (!down || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 5) return;
      this._pick(e);
    });
    new ResizeObserver(() => this.resize()).observe(el);
    this.resize();
    this.clock = new THREE.Clock();
    const loop = () => { requestAnimationFrame(loop); this._frame(); };
    loop();
  }

  P(name) { const d = this.topo.byName[name]; return new THREE.Vector3((d.pos[0] - 500) / S, 0, (d.pos[1] - 310) / S); }

  _zones() {
    for (const [id, z] of Object.entries(this.topo.zones)) {
      const [x, y, w, h] = z.rect;
      const cx = (x + w / 2 - 500) / S, cz = (y + h / 2 - 310) / S, W = w / S, H = h / S;
      const core = id === 'core';
      const pad = new THREE.Mesh(new THREE.BoxGeometry(W, 0.12, H),
        new THREE.MeshBasicMaterial({ color: core ? 0x0a3340 : 0x0f5566, transparent: true, opacity: core ? 0.22 : 0.42, depthWrite: false }));
      pad.position.set(cx, -0.06, cz); this.scene.add(pad);
      const edge = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(W, 0.12, H)),
        new THREE.LineBasicMaterial({ color: TEAL, transparent: true, opacity: core ? 0.35 : 0.9 }));
      edge.position.copy(pad.position); this.scene.add(edge);
      const lab = textPlane(z.label, Math.min(W * 0.92, 13));
      lab.position.set(cx - W / 2 + lab.geometry.parameters.width / 2 + 0.4, 0.03, cz + H / 2 - 0.7);
      this.scene.add(lab);
    }
  }

  _nodes() {
    const mk = (geo, opt) => new THREE.Mesh(geo, new THREE.MeshStandardMaterial({ roughness: 0.45, metalness: 0.25, ...opt }));
    for (const d of this.topo.devices) {
      const g = new THREE.Group(); g.position.copy(this.P(d.name));
      const parts = [];
      if (d.kind === 'router') {
        const body = mk(new THREE.CylinderGeometry(1.5, 1.5, 0.9, 40), { color: 0x1aa7c0, emissive: 0x06323c });
        body.position.y = 0.55; parts.push(body);
        const top = new THREE.Mesh(new THREE.CircleGeometry(1.5, 40), new THREE.MeshBasicMaterial({ map: routerTop() }));
        top.rotation.x = -Math.PI / 2; top.position.y = 1.005; parts.push(top);
      } else if (d.kind === 'switch') {
        const body = mk(new THREE.BoxGeometry(3.3, 0.8, 2.0), { color: 0x1596b0, emissive: 0x052a33 });
        body.position.y = 0.5; parts.push(body);
        const top = new THREE.Mesh(new THREE.PlaneGeometry(3.3, 2.0), new THREE.MeshBasicMaterial({ map: switchTop() }));
        top.rotation.x = -Math.PI / 2; top.position.y = 0.905; parts.push(top);
      } else if (d.kind === 'host') {
        const base = mk(new THREE.BoxGeometry(1.5, 0.12, 0.9), { color: 0x9db4bd }); base.position.y = 0.16; parts.push(base);
        const stand = mk(new THREE.BoxGeometry(0.16, 0.6, 0.16), { color: 0x9db4bd }); stand.position.y = 0.5; parts.push(stand);
        const frame = mk(new THREE.BoxGeometry(2.0, 1.3, 0.12), { color: 0x1b2730 }); frame.position.y = 1.4; parts.push(frame);
        const scr = new THREE.Mesh(new THREE.PlaneGeometry(1.84, 1.14), new THREE.MeshBasicMaterial({ map: screenTex() }));
        scr.position.set(0, 1.4, 0.065); parts.push(scr);
        g.rotation.y = Math.PI / 5;
      } else {
        const t = rackTex();
        const side = new THREE.MeshStandardMaterial({ color: 0x2b3a48, roughness: 0.5, metalness: 0.4 });
        const top = new THREE.MeshStandardMaterial({ color: 0x3a4d5e, roughness: 0.5, metalness: 0.4 });
        const front = new THREE.MeshBasicMaterial({ map: t });
        const body = new THREE.Mesh(new THREE.BoxGeometry(1.5, 3.2, 1.7), [front, side, top, side, front, side]);
        body.position.y = 1.7; parts.push(body);
        g.rotation.y = Math.PI / 4.4;
      }
      const ring = new THREE.Mesh(new THREE.RingGeometry(RADIUS[d.kind] + 0.25, RADIUS[d.kind] + 0.42, 48),
        new THREE.MeshBasicMaterial({ color: TEAL, transparent: true, opacity: 0.8, side: THREE.DoubleSide }));
      ring.rotation.x = -Math.PI / 2; ring.position.y = 0.05;
      const holder = new THREE.Group(); holder.position.copy(g.position); holder.add(ring); this.scene.add(holder);
      for (const p of parts) { p.userData.pick = { type: 'node', id: d.name }; g.add(p); this.pickables.push(p); }
      this.scene.add(g);
      const div = document.createElement('div'); div.className = 'lbl';
      const lab = new CSS2DObject(div); lab.position.set(g.position.x, LABEL_Y[d.kind], g.position.z); this.scene.add(lab);
      this.nodes[d.name] = { d, g, parts, ring, div, up: true,
        orig: parts.map((p) => [].concat(p.material).map((m) => ({ m, c: m.color.getHex(), e: m.emissive ? m.emissive.getHex() : null }))) };
    }
  }

  _seg(radius, color) {
    const m = new THREE.Mesh(new THREE.CylinderGeometry(radius, radius, 1, 10),
      new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.95 }));
    this.scene.add(m); return m;
  }
  _place(mesh, p, q) {
    const d = new THREE.Vector3().subVectors(q, p), len = d.length();
    mesh.position.copy(p).addScaledVector(d, 0.5);
    mesh.scale.set(1, Math.max(len, 0.001), 1);
    mesh.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), d.normalize());
  }

  _links() {
    const pg = new THREE.SphereGeometry(0.17, 10, 8);
    for (const l of this.topo.links) {
      const A = this.topo.byName[l.a], B = this.topo.byName[l.b];
      const pa0 = this.P(l.a), pb0 = this.P(l.b); pa0.y = pb0.y = 0.42;
      const dir = new THREE.Vector3().subVectors(pb0, pa0).normalize();
      const pa = pa0.clone().addScaledVector(dir, RADIUS[A.kind] * 0.75), pb = pb0.clone().addScaledVector(dir, -RADIUS[B.kind] * 0.75);
      const len = pa.distanceTo(pb);
      const r = l.kind === 'core' ? (l.capacity >= 100 ? 0.15 : 0.09) : l.kind === 'uplink' ? 0.12 : 0.06;
      const L = { l, pa, pb, dir, len, r, a: this._seg(r, TEAL), b: this._seg(r, TEAL), pk: { ab: [], ba: [] }, n: { ab: 0, ba: 0 }, ok: true, hot: false, loop: false };
      const pick = new THREE.Mesh(new THREE.CylinderGeometry(0.55, 0.55, 1, 6), new THREE.MeshBasicMaterial({ transparent: true, opacity: 0, depthWrite: false }));
      this._place(pick, pa, pb); pick.userData.pick = { type: 'link', id: l.id }; this.scene.add(pick); this.pickables.push(pick);
      for (const k of ['ab', 'ba']) for (let i = 0; i < 6; i++) {
        const s = new THREE.Mesh(pg, new THREE.MeshBasicMaterial({ color: 0xeaffff })); s.visible = false; this.scene.add(s); L.pk[k].push(s);
      }
      const div = document.createElement('div'); div.className = 'llbl';
      const lab = new CSS2DObject(div); lab.position.copy(pa).addScaledVector(dir, len / 2); lab.position.y = 1.0; this.scene.add(lab);
      L.div = div;
      this.links[l.id] = L;
      this._shape(L);
    }
  }
  _shape(L) {
    const k = L.ok ? 0.5 : 0.4;       // a failed link is drawn with a visible gap
    this._place(L.a, L.pa, L.pa.clone().addScaledVector(L.dir, L.len * k));
    this._place(L.b, L.pb.clone().addScaledVector(L.dir, -L.len * k), L.pb);
  }

  setReveal(v) { this.reveal = v; if (this.state) this.setState(this.state); }

  setState(st) {
    this.state = st;
    const loops = this.reveal ? loopLinks(st, this.topo) : new Set();
    for (const [name, n] of Object.entries(st.nodes)) {
      const N = this.nodes[name]; if (!N) continue;
      if (N.up !== n.up) {
        N.up = n.up;
        N.orig.forEach((mats) => mats.forEach(({ m, c, e }) => {
          m.color.setHex(n.up ? c : 0x2a2f33); if (e !== null) m.emissive.setHex(n.up ? e : 0x000000);
          if (m.map) m.color.setHex(n.up ? 0xffffff : 0x333333);
        }));
        N.ring.material.color.setHex(n.up ? TEAL : RED);
      }
      const b = nodeBadges(name, n, this.reveal).map((x) => `<span class="bdg ${x.cls}">${x.text}</span>`).join('');
      N.div.className = 'lbl' + (n.up ? '' : ' down');
      N.div.innerHTML = `${b ? `<div>${b}</div>` : ''}<b>${name}</b><small>${N.d.ip || ''}</small>`;
    }
    for (const [id, s] of Object.entries(st.links)) {
      const L = this.links[id]; if (!L) continue;
      const u = Math.max(s.util_ab, s.util_ba);
      const ok = s.ok;
      if (ok !== L.ok) { L.ok = ok; this._shape(L); }
      const col = ok ? hex(utilColor(u)) : RED;
      L.a.material.color.setHex(col); L.b.material.color.setHex(col);
      L.hot = ok && u >= 0.95; L.loop = ok && loops.has(id);
      L.n.ab = ok ? (L.loop ? 6 : packetCount(s.util_ab)) : 0;
      L.n.ba = ok ? (L.loop ? 6 : packetCount(s.util_ba)) : 0;
      const pc = L.loop ? RED : (L.hot ? 0xffa23a : 0xeaffff);
      for (const k of ['ab', 'ba']) L.pk[k].forEach((p) => p.material.color.setHex(pc));
      if (!ok) { L.div.className = 'llbl x'; L.div.textContent = 'DOWN'; L.div.style.display = ''; }
      else if (L.loop) { L.div.className = 'llbl hot'; L.div.textContent = 'ROUTING LOOP'; L.div.style.display = ''; }
      else if (L.l.kind !== 'lan' && u >= 0.3) { L.div.className = 'llbl' + (u >= 0.95 ? ' hot' : ''); L.div.textContent = Math.round(u * 100) + '%'; L.div.style.display = ''; }
      else L.div.style.display = 'none';
    }
  }

  // Light up the path an agent probe took (gold = worked, red = failed).
  beam(path, ok) {
    if (!path || !path.length) return;
    const color = ok ? GOLD : 0xff6b6b;
    const pts = path.filter((n) => this.nodes[n]).map((n) => { const p = this.P(n); p.y = 1.25; return p; });
    const B = { t: 0, life: 2.6, meshes: [], pts, dot: null, ring: null };
    for (let i = 0; i + 1 < pts.length; i++) {
      const m = this._seg(0.2, color); m.material.opacity = 0.9; this._place(m, pts[i], pts[i + 1]); B.meshes.push(m);
    }
    if (pts.length === 1) {
      B.ring = new THREE.Mesh(new THREE.RingGeometry(1.0, 1.25, 40), new THREE.MeshBasicMaterial({ color, transparent: true, side: THREE.DoubleSide }));
      B.ring.rotation.x = -Math.PI / 2; B.ring.position.copy(pts[0]); B.ring.position.y = 0.2; this.scene.add(B.ring);
    } else {
      B.dot = new THREE.Mesh(new THREE.SphereGeometry(0.42, 14, 10), new THREE.MeshBasicMaterial({ color: 0xffffff })); this.scene.add(B.dot);
    }
    this.beams.push(B);
  }

  _frame() {
    const dt = Math.min(this.clock.getDelta(), 0.1), t = this.clock.elapsedTime;
    if (this.el.classList.contains('hidden')) return;
    for (const L of Object.values(this.links)) {
      const speed = (L.loop ? 9 : 4.5) / L.len;
      for (const k of ['ab', 'ba']) {
        const n = L.n[k];
        L.pk[k].forEach((p, i) => {
          p.visible = i < n; if (!p.visible) return;
          let f = (t * speed + i / n) % 1; if (k === 'ba') f = 1 - f;
          p.position.copy(L.pa).addScaledVector(L.dir, L.len * f);
          p.position.y += L.r + 0.2 + (k === 'ba' ? 0.3 : 0);
        });
      }
      if (!L.ok) { const o = 0.45 + 0.5 * Math.abs(Math.sin(t * 3)); L.a.material.opacity = L.b.material.opacity = o; }
      else L.a.material.opacity = L.b.material.opacity = 0.95;
    }
    for (const N of Object.values(this.nodes)) {
      const s = N.up ? 1 : 1 + 0.25 * Math.abs(Math.sin(t * 3));
      N.ring.scale.set(s, s, s); N.ring.material.opacity = N.up ? 0.8 : 0.5 + 0.5 * Math.abs(Math.sin(t * 3));
    }
    this.beams = this.beams.filter((B) => {
      B.t += dt;
      const k = 1 - B.t / B.life;
      B.meshes.forEach((m) => { m.material.opacity = Math.max(0, 0.9 * k); });
      if (B.dot) {
        const f = Math.min(B.t / 0.9, 1) * (B.pts.length - 1), i = Math.min(Math.floor(f), B.pts.length - 2);
        B.dot.position.lerpVectors(B.pts[i], B.pts[i + 1], f - i); B.dot.visible = B.t < 0.95;
      }
      if (B.ring) { const s = 1 + B.t * 1.6; B.ring.scale.set(s, s, s); B.ring.material.opacity = Math.max(0, k); }
      if (B.t < B.life) return true;
      [...B.meshes, B.dot, B.ring].forEach((m) => { if (m) { this.scene.remove(m); m.geometry.dispose(); m.material.dispose(); } });
      return false;
    });
    this.controls.update();
    this.renderer.render(this.scene, this.camera);
    this.labels.render(this.scene, this.camera);
  }

  _pick(e) {
    const r = this.renderer.domElement.getBoundingClientRect();
    const m = new THREE.Vector2(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
    const rc = new THREE.Raycaster(); rc.setFromCamera(m, this.camera);
    const hits = rc.intersectObjects(this.pickables, false);
    const node = hits.find((h) => h.object.userData.pick.type === 'node');   // devices win over the links under them
    const hit = node || hits[0];
    this.onPick(hit ? { ...hit.object.userData.pick, x: e.clientX - r.left, y: e.clientY - r.top } : null);
  }

  resize() {
    const w = this.el.clientWidth || 800, h = this.el.clientHeight || 500;
    const view = 14.2, asp = w / h;
    const half = asp < 1.7 ? view * 1.7 / asp : view;     // keep the whole campus in frame on narrow screens
    Object.assign(this.camera, { left: -half * asp, right: half * asp, top: half, bottom: -half });
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(w, h); this.labels.setSize(w, h);
  }
}
