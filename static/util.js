// Helpers shared by the 3D and 2D views.

export function utilColor(u) {
  // teal (idle) -> yellow (busy, ~60 %) -> red (saturated)
  const stops = [[0, [25, 194, 214]], [0.6, [245, 209, 66]], [1.0, [255, 77, 94]]];
  const x = Math.max(0, Math.min(1, u));
  for (let i = 1; i < stops.length; i++) {
    if (x <= stops[i][0]) {
      const [x0, c0] = stops[i - 1], [x1, c1] = stops[i];
      const k = (x - x0) / (x1 - x0);
      return c0.map((v, j) => Math.round(v + (c1[j] - v) * k));
    }
  }
  return stops[2][1];
}
export const rgb = (c) => `rgb(${c[0]},${c[1]},${c[2]})`;
export const hex = (c) => (c[0] << 16) | (c[1] << 8) | c[2];

// Badges derived from the live configuration (shown only when "Show fault badges" is on).
export function nodeBadges(name, n, reveal) {
  const out = [];
  if (!n.up) out.push({ text: 'DOWN', cls: '' });
  if (!reveal) return out;
  if (n.service) {
    if (!n.service.running) out.push({ text: n.service.kind.toUpperCase() + ' STOPPED', cls: '' });
    else if (n.service.mode === '503') out.push({ text: 'HTTP 503', cls: '' });
    if (n.service.wrong_record) out.push({ text: 'BAD RECORD', cls: '' });
  }
  if (n.fw_rules && n.fw_rules.some((r) => r.tag !== 'baseline')) out.push({ text: 'ACL DROP', cls: '' });
  if (n.statics && Object.keys(n.statics).length) out.push({ text: 'STATIC', cls: 'amber' });
  if (n.rate_limit) out.push({ text: `LIMIT ${n.rate_limit}M`, cls: 'amber' });
  return out;
}

// Pairs of routers whose static routes point at each other for the same prefix.
export function loopLinks(state, topo) {
  const out = new Set();
  const nodes = state.nodes;
  for (const l of topo.links) {
    const sa = nodes[l.a] && nodes[l.a].statics, sb = nodes[l.b] && nodes[l.b].statics;
    if (!sa || !sb) continue;
    for (const p of Object.keys(sa)) if (sa[p] === l.b && sb[p] === l.a) out.add(l.id);
  }
  return out;
}

export function packetCount(util) {
  if (util < 0.004) return 0;
  return Math.max(1, Math.min(6, Math.ceil(util * 6)));
}
