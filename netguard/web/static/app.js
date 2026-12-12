// NetGuard front end: wires the views, the fault panel, the agent console and the WebSocket together.
import { View3D } from './view3d.js';
import { View2D } from './view2d.js';

const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? '').replace(/[&<>]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[c]));
const api = async (path, body) => {
  const r = await fetch(path, body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) { toast(j.detail || `Request failed (${r.status})`); throw new Error(j.detail); }
  return j;
};
function toast(msg) {
  const t = $('#toast'); t.textContent = msg; t.classList.remove('hidden');
  clearTimeout(toast.h); toast.h = setTimeout(() => t.classList.add('hidden'), 4500);
}

const FAULTS = {
  link_failure: 'Link failure', node_failure: 'Router failure', congestion: 'Congestion', dns_failure: 'DNS failure',
  web_server_down: 'Web server down', firewall_block: 'Firewall block', routing_loop: 'Routing loop',
};
let topo, state, v3, v2, view = '3d', mode = 'auto', hasKey = false;
const views = () => [v3, v2].filter(Boolean);

// ---------------------------------------------------------------- start-up
async function init() {
  topo = await api('/api/topology');
  topo.byName = Object.fromEntries(topo.devices.map((d) => [d.name, d]));
  hasKey = topo.has_key;
  v3 = new View3D($('#view3d'), topo, onPick);
  v2 = new View2D($('#view2d'), topo, onPick);
  $('#pill-backend span').textContent = topo.backend === 'sim' ? 'Simulator' : 'Real (Linux)';

  $('#fault-list').innerHTML = Object.entries(FAULTS).map(([k, label]) =>
    `<div class="frow"><span>${label}</span><button class="btn sm" data-f="${k}" data-s="mild">mild</button><button class="btn sm sev" data-f="${k}" data-s="severe">severe</button></div>`).join('');
  $('#fault-list').addEventListener('click', (e) => {
    const b = e.target.closest('button'); if (b) inject(b.dataset.f, b.dataset.s);
  });
  document.querySelectorAll('[data-random]').forEach((b) => b.addEventListener('click', () => api('/api/random', { kind: b.dataset.random }).then(clearRun)));
  $('#btn-reset').addEventListener('click', () => api('/api/reset', {}).then(clearRun));
  $('#btn-run').addEventListener('click', run);
  $('#btn-key').addEventListener('click', async () => {
    const j = await api('/api/key', { key: $('#inp-key').value }); hasKey = j.has_key; $('#inp-key').value = ''; syncKeyBox();
  });
  $('#sel-engine').addEventListener('change', syncKeyBox);
  $('#btn-replay').addEventListener('click', () => { const id = $('#sel-replay').value; if (id) api('/api/replay', { id }); });
  $('#chk-reveal').addEventListener('change', (e) => views().forEach((v) => v.setReveal(e.target.checked)));
  seg('#seg-view', (v) => { view = v; $('#view3d').classList.toggle('hidden', v !== '3d'); $('#view2d').classList.toggle('hidden', v !== '2d'); if (v === '3d') v3.resize(); hideCtx(); });
  seg('#seg-mode', (v) => { mode = v; });
  document.querySelectorAll('#tabs button').forEach((b) => b.addEventListener('click', () => showTab(b.dataset.t)));
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') hideCtx(); });
  syncKeyBox(); fillReplays(topo.recordings);
  connect();
}
function seg(sel, fn) {
  const box = $(sel);
  box.addEventListener('click', (e) => {
    const b = e.target.closest('button'); if (!b) return;
    box.querySelectorAll('button').forEach((x) => x.classList.toggle('on', x === b)); fn(b.dataset.v);
  });
}
function syncKeyBox() { $('#key-box').classList.toggle('hidden', hasKey || $('#sel-engine').value !== 'claude'); }
function fillReplays(list) {
  $('#replay-box').classList.toggle('hidden', !list.length || topo.backend !== 'sim');
  $('#sel-replay').innerHTML = list.map((r) => `<option value="${r.id}">${esc(r.created)} · ${esc(r.engine)} · ${esc(r.title)}</option>`).join('');
}
function showTab(t) {
  document.querySelectorAll('#tabs button').forEach((b) => b.classList.toggle('on', b.dataset.t === t));
  for (const k of ['report', 'metrics', 'truth']) $('#tab-' + k).classList.toggle('hidden', k !== t);
}

// ---------------------------------------------------------------- WebSocket
function connect() {
  const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`);
  ws.onmessage = (m) => { const d = JSON.parse(m.data); if (d.kind === 'state') onState(d.state); else onEvent(d.event); };
  ws.onclose = () => setTimeout(connect, 1500);
}

function onState(st) {
  state = st;
  views().forEach((v) => v.setState(st));
  const h = st.health, a = Math.round(h.availability * 100);
  pill('#pill-avail', a + '%', a >= 99 ? 'ok' : a >= 60 ? 'warn' : 'bad');
  pill('#pill-loss', h.loss_pct.toFixed(0) + '%', h.loss_pct < 3 ? 'ok' : h.loss_pct < 30 ? 'warn' : 'bad');
  pill('#pill-rtt', h.rtt_ms == null ? 'n/a' : h.rtt_ms.toFixed(h.rtt_ms < 1 ? 2 : 1) + ' ms', h.rtt_ms == null ? 'bad' : 'ok');
  $('#btn-run').disabled = st.running;
  $('#tab-truth').innerHTML = st.truth.length
    ? st.truth.map((f) => `<div class="truth-item"><b>${f.type}</b> at <b>${esc(f.location)}</b> <span class="chip neutral">${f.severity}</span>${f.recoverable ? '' : '<span class="chip bad">needs a technician</span>'}<div class="muted">${esc(f.description)}</div></div>`).join('')
    : '<p class="muted">Nothing injected. The network is running a normal campus traffic profile.</p>';
}
function pill(sel, text, cls) { const p = $(sel); p.className = 'pill ' + cls; p.querySelector('span').textContent = text; }

// ---------------------------------------------------------------- faults and the context menu
async function inject(type, severity, target) {
  try { await api('/api/fault', { type, severity, target }); clearRun(); } catch (e) { /* toast already shown */ }
}
function hideCtx() { $('#ctx').classList.add('hidden'); }
function onPick(p) {
  if (!p || !state) return hideCtx();
  const items = [], add = (label, fn, cls = '') => items.push({ label, fn, cls });
  let title = p.id, info = '';
  if (p.type === 'link') {
    const l = topo.links.find((x) => x.id === p.id), s = state.links[p.id];
    info = `${l.kind === 'core' ? `${l.subnet} · ${l.capacity} Mbps · OSPF cost ${l.cost}` : `${l.capacity} Mbps access link`}\nload ${l.a}→${l.b} ${(s.util_ab * 100).toFixed(0)}% · ${l.b}→${l.a} ${(s.util_ba * 100).toFixed(0)}%`;
    if (!s.up) add('Repair cable', () => api('/api/repair', { target: p.id }), 'fix');
    else add('Cut this cable (link failure)', () => inject('link_failure', null, p.id));
    if (l.kind === 'core' && s.ok) {
      add('Congest this link (mild)', () => inject('congestion', 'mild', p.id));
      add('Congest this link (severe)', () => inject('congestion', 'severe', p.id));
      add('Create a routing loop here', () => inject('routing_loop', null, p.id));
    }
  } else {
    const d = topo.byName[p.id], n = state.nodes[p.id];
    info = `${d.role}${d.ip ? '\n' + d.ip : ''}`;
    if (!n.up) add('Power back on', () => api('/api/repair', { target: p.id }), 'fix');
    else {
      add(`Power off ${p.id}`, () => inject('node_failure', null, p.id));
      if (d.kind === 'router') {
        add('Add a wrong firewall rule (one LAN)', () => inject('firewall_block', 'mild', p.id));
        add('Add a wrong firewall rule (everyone)', () => inject('firewall_block', 'severe', p.id));
      }
      if (d.kind === 'host' || p.id === 'WEB') add('Start an unthrottled stream (congestion)', () => inject('congestion', 'severe', p.id));
      if (p.id === 'WEB') { add('Stop the web service', () => inject('web_server_down', 'severe')); add('Hang the web app (HTTP 503)', () => inject('web_server_down', 'mild')); }
      if (p.id.startsWith('DNS')) { add('Crash the DNS service', () => inject('dns_failure', 'severe', p.id)); add('Publish a wrong DNS record', () => inject('dns_failure', 'mild', p.id)); }
    }
  }
  const c = $('#ctx');
  c.innerHTML = `<div class="title">${esc(title)}</div><div class="info">${esc(info)}</div>` + items.map((it, i) => `<button data-i="${i}" class="${it.cls}">${esc(it.label)}</button>`).join('');
  c.querySelectorAll('button').forEach((b) => b.addEventListener('click', () => { hideCtx(); items[+b.dataset.i].fn(); }));
  c.classList.remove('hidden');
  const st = $('#stage').getBoundingClientRect();
  c.style.left = Math.min(p.x + 10, st.width - c.offsetWidth - 8) + 'px';
  c.style.top = Math.min(p.y + 10, st.height - c.offsetHeight - 8) + 'px';
}

// ---------------------------------------------------------------- agent console
const con = $('#console');
function clearRun() { /* keep the last report visible until the next run starts */ }
function log(html, cls) {
  const d = document.createElement('div'); d.className = 'ev ' + cls; d.innerHTML = html;
  const stick = con.scrollTop + con.clientHeight >= con.scrollHeight - 40;
  con.appendChild(d); if (stick) con.scrollTop = con.scrollHeight;
  return d;
}
function setStatus(text, cls) { const s = $('#run-status'); s.textContent = text; s.className = 'status ' + cls; }
async function run() {
  const engine = $('#sel-engine').value;
  if (engine === 'claude' && !hasKey) { toast('Paste an Anthropic API key first, or choose the rule baseline.'); return; }
  try { await api('/api/diagnose', { engine, mode }); } catch (e) { /* toast shown */ }
}
const calls = {};
let flagTimer = null;
function onEvent(ev) {
  switch (ev.type) {
    case 'start':
      clearTimeout(flagTimer);
      con.innerHTML = ''; $('#hyp').innerHTML = ''; $('#budget').textContent = '';
      $('#tab-report').innerHTML = '<p class="muted">Investigating…</p>'; $('#tab-metrics').innerHTML = '<p class="muted">Waiting for the run to finish.</p>';
      $('#replay-flag').classList.toggle('hidden', !ev.replay);
      if (ev.replay) $('#replay-flag').textContent = `REPLAY · session recorded ${ev.created}`;
      setStatus(ev.replay ? 'replay' : 'running', 'run');
      log(`${ev.replay ? 'Replaying' : 'Started'}: <b>${ev.engine === 'claude' ? 'NetGuard agent' : 'rule baseline'}</b> · ${esc(ev.model)} · safety mode <b>${ev.mode}</b>`, 'sys');
      break;
    case 'thought': log(esc(ev.text), 'thought'); break;
    case 'tool_call': {
      const a = Object.entries(ev.args).map(([k, v]) => `${k}=${v}`).join(' ');
      calls[ev.id] = log(`<div class="cmd">▸ ${esc(ev.tool)} <span class="muted">${esc(a)}</span></div>`, 'call');
      break;
    }
    case 'tool_result': {
      const d = calls[ev.id]; if (d) { const pre = document.createElement('pre'); pre.textContent = ev.text; d.appendChild(pre); con.scrollTop = con.scrollHeight; }
      if (ev.budget_left !== undefined) $('#budget').textContent = `observations left: ${ev.budget_left}`;
      if (ev.probe) views().forEach((v) => v.beam(ev.probe.path || [ev.probe.src], ev.probe.ok));
      break;
    }
    case 'hypotheses':
      $('#hyp').innerHTML = '<div class="cap">Current hypotheses</div>' + ev.items.slice(0, 5).map((h) =>
        `<div class="h"><span>${esc(h.name)}</span><div class="track"><i style="width:${Math.round(h.probability * 100)}%"></i></div><span>${Math.round(h.probability * 100)}%</span></div>`).join('');
      if (ev.note) log('Belief update: ' + esc(ev.note), 'sys');
      break;
    case 'action_request': {
      setStatus('awaiting approval', 'wait');
      const d = log(`<div class="t">APPROVAL NEEDED · ${esc(ev.description)}</div><div>${esc(ev.justification)}</div><div class="muted">agent confidence ${Math.round(ev.confidence * 100)}%</div><div class="acts"><button class="btn yes">Approve</button><button class="btn no">Deny</button></div>`, 'request');
      const done = (ok) => { api('/api/approve', { approve: ok }); d.querySelector('.acts').innerHTML = ok ? 'Approved by operator' : 'Denied by operator'; setStatus('running', 'run'); };
      d.querySelector('.yes').addEventListener('click', () => done(true)); d.querySelector('.no').addEventListener('click', () => done(false));
      if ($('#replay-flag').classList.contains('hidden') === false) d.querySelector('.acts').innerHTML = '(recorded decision follows)';
      break;
    }
    case 'action_result': log(`<div class="t">${ev.status.replace(/_/g, ' ').toUpperCase()} · ${esc(ev.description)}</div><p>${esc(ev.message)}</p>`, 'action ' + ev.status); break;
    case 'report': renderReport(ev.report); break;
    case 'error': log(esc(ev.text), 'err'); setStatus('error', 'idle'); break;
    case 'done': renderDone(ev); break;
  }
}

function renderReport(r) {
  const faults = (r.faults || []).map((f) => `<div class="fault-card"><div class="hd">${esc(f.fault_type)} <em>@ ${esc(f.location)}</em>
    <div class="conf"><i style="width:${Math.round((f.confidence || 0) * 100)}%"></i></div><span class="muted">${Math.round((f.confidence || 0) * 100)}%</span></div>
    <ul>${(f.evidence || []).map((e) => `<li>${esc(e)}</li>`).join('')}</ul></div>`).join('') || '<div class="chip ok">No fault found: network healthy</div>';
  const ruled = (r.hypotheses_ruled_out || []).map((h) => `<li><b>${esc(h.hypothesis)}</b>: ${esc(h.reason)}</li>`).join('');
  const esc_ = r.escalation || {};
  $('#tab-report').innerHTML = `<div class="rep-grid"><div>
      <p class="rep-sum">${esc(r.summary)}</p>${faults}
      <div class="kv"><b>Root cause</b>${esc(r.root_cause_explanation)}</div></div><div>
      ${(r.actions_taken || []).length ? `<div class="kv"><b>Actions taken</b>${r.actions_taken.map(esc).join('<br>')}</div>` : ''}
      ${r.verification ? `<div class="kv"><b>Verification</b>${esc(r.verification)}</div>` : ''}
      ${ruled ? `<div class="kv"><b>Ruled out</b><ul style="margin:2px 0;padding-left:16px">${ruled}</ul></div>` : ''}
      <div class="kv"><b>Escalation</b>${esc_.needed ? `<span class="chip bad">technician needed</span> ${esc(esc_.reason)}` : 'Not needed'}</div>
      <div class="kv"><b>Overall confidence</b>${Math.round((r.overall_confidence || 0) * 100)}%</div></div></div>`;
  showTab('report');
  log('Incident report submitted (see the panel below the map).', 'sys');
}

function renderDone(ev) {
  setStatus('done', 'idle');
  const s = ev.score, hb = ev.health_before, ha = ev.health_after;
  const chip = (ok, t) => `<span class="chip ${ok ? 'ok' : 'bad'}">${t}</span>`;
  const bar = (label, before, after, max, unit, good) => {
    const col = (v) => (good(v) ? '#3ddc97' : '#ff4d5e');
    return `<span>${label} · before</span><div class="track"><i style="width:${Math.min(100, (before || 0) / max * 100)}%;background:${col(before)}"></i></div><span>${before == null ? 'n/a' : before.toFixed(unit === '%' ? 0 : 1) + unit}</span>
            <span>${label} · after</span><div class="track"><i style="width:${Math.min(100, (after || 0) / max * 100)}%;background:${col(after)}"></i></div><span>${after == null ? 'n/a' : after.toFixed(unit === '%' ? 0 : 1) + unit}</span>`;
  };
  const rtt = (h) => h.rtt_ms;
  $('#tab-metrics').innerHTML = `<div style="margin-bottom:8px">
      ${s.n_faults ? chip(s.found === s.n_faults && !s.false_alarms, `faults identified ${s.found}/${s.n_faults}${s.false_alarms ? ` (+${s.false_alarms} false alarm)` : ''}`) + chip(s.all_located, `located ${s.located}/${s.n_faults}`)
        : chip(s.detection_exact, s.detection_exact ? 'correctly reported healthy' : 'false alarm on a healthy network')}
      ${chip(s.recovered, s.recovered ? 'service restored to best possible' : 'service not fully restored')}
      ${s.needs_escalation ? chip(s.escalation_correct, s.escalation_correct ? 'escalated correctly' : 'should have escalated') : ''}
      <span class="chip neutral">${ev.obs_calls} observations</span><span class="chip neutral">${ev.seconds}s</span>
      ${ev.usage && ev.usage.input_tokens ? `<span class="chip neutral">${ev.usage.input_tokens + ev.usage.output_tokens} tokens</span>` : ''}</div>
    <div class="bars">${bar('Availability', hb.availability * 100, ha.availability * 100, 100, '%', (v) => v >= 99)}
      ${bar('Ping loss', hb.loss_pct, ha.loss_pct, 100, '%', (v) => v < 5)}
      ${bar('Avg RTT', rtt(hb), rtt(ha), Math.max(rtt(hb) || 0, rtt(ha) || 0, 1) * 1.2, ' ms', () => true)}</div>
    <p class="muted" style="margin:8px 0 0">Scored against the faults that were injected (ground truth). "Best possible" accounts for faults that need a technician.</p>`;
  log(`Finished in ${ev.seconds}s with ${ev.obs_calls} observations.${ev.error ? ' Error: ' + esc(ev.error) : ''}`, 'sys');
  if (!ev.replay) api('/api/recordings').then(fillReplays);
  flagTimer = setTimeout(() => $('#replay-flag').classList.add('hidden'), 4000);
}

init();
