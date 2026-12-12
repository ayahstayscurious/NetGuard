// Static-demo shim: replaces the server. fetch() answers from data/*.json and WebSocket plays recorded sessions.
(function () {
  const realFetch = window.fetch.bind(window);
  const cache = {};
  const load = (f) => (cache[f] ||= realFetch('data/' + f).then((r) => r.json()));
  const json = (obj, status = 200) => new Response(JSON.stringify(obj), { status, headers: { 'Content-Type': 'application/json' } });
  let sock = null, timers = [], playing = false;

  function deliver(msg) { if (sock && sock.onmessage) sock.onmessage({ data: JSON.stringify(msg) }); }

  async function play(id) {
    if (playing) return json({ detail: 'A replay is already running.' }, 409);
    const all = await load('replays.json');
    const frames = all[id];
    if (!frames) return json({ detail: 'recording not found' }, 404);
    playing = true;
    frames.forEach((f) => timers.push(setTimeout(() => deliver(f), f.t * 1000)));
    const end = frames[frames.length - 1].t * 1000 + 300;
    timers.push(setTimeout(() => { playing = false; timers = []; }, end));
    return json({ ok: true });
  }

  window.fetch = async function (path, opts) {
    const p = typeof path === 'string' ? path : path.url;
    if (!p.startsWith('/api/')) return realFetch(path, opts);
    const body = opts && opts.body ? JSON.parse(opts.body) : {};
    if (p === '/api/topology') return json(await load('topology.json'));
    if (p === '/api/recordings') return json((await load('topology.json')).recordings);
    if (p === '/api/replay') return play(body.id);
    if (p === '/api/approve') return json({ ok: true });
    return json({ detail: 'This online demo only plays recorded sessions. Run NetGuard locally to inject faults and run the agent.' }, 400);
  };

  window.WebSocket = function () {
    sock = this;
    setTimeout(async () => deliver(await load('initial.json')), 50);
    this.close = () => {};
    this.send = () => {};
  };
})();
