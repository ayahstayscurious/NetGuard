"""Build the static GitHub Pages demo into an output folder (default: ./site).

The demo has no server. For each recorded Claude session we re-play it once here against the simulator,
save every message the browser would have received (events + network state snapshots) with its timing,
and ship a tiny shim (shim.js) that feeds those messages to the unchanged front end.

    python tools/build_pages.py [out_dir]
"""
from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from netguard.web import server                      # noqa: E402
from netguard.web.server import Hub, STATIC          # noqa: E402


class Capture(Hub):
    """A Hub that records instead of broadcasting, and plays recordings without waiting."""
    def __init__(self):
        super().__init__("sim")
        self.frames, self.clock = [], 0.0

    def send(self, kind, payload):
        self.frames.append({"t": round(self.clock, 2), "kind": kind, kind: payload})


def main(out: Path):
    hub = Capture()
    hub.backend.reset()
    initial = hub.state()

    t = hub.backend.topo
    topology = {
        "devices": [{"name": d.name, "kind": d.kind, "zone": d.zone, "ip": d.ip, "role": d.role, "pos": d.pos}
                    for d in t.devices.values()],
        "links": [{"id": l.id, "a": l.a, "b": l.b, "kind": l.kind, "capacity": l.capacity, "cost": l.cost,
                   "subnet": l.subnet, "a_ip": l.a_ip, "b_ip": l.b_ip} for l in t.links.values()],
        "zones": t.zones, "fault_types": server.FAULT_TYPES, "backend": "sim", "has_key": False,
        "model": server.DEFAULT_MODEL, "recordings": [],
    }

    real_sleep = server.time.sleep

    def fake_sleep(s):
        hub.clock += s
    server.time.sleep = fake_sleep

    replays, listing = {}, []
    for p in sorted((ROOT / "recordings").glob("*.json"), reverse=True):
        rec = json.loads(p.read_text())
        hub.frames, hub.clock = [], 0.0
        hub.running = True
        hub._replay(rec)
        replays[rec["id"]] = hub.frames
        listing.append({k: rec[k] for k in ("id", "engine", "model", "created", "title")})
        print(f"  {rec['id']}: {len(hub.frames)} frames, {hub.clock:.0f}s")
    server.time.sleep = real_sleep
    topology["recordings"] = listing

    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(STATIC, out / "static")
    data = out / "data"
    data.mkdir()
    (data / "topology.json").write_text(json.dumps(topology))
    (data / "initial.json").write_text(json.dumps({"kind": "state", "state": initial}))
    (data / "replays.json").write_text(json.dumps(replays))
    shutil.copy(Path(__file__).with_name("shim.js"), out / "shim.js")

    html = (STATIC / "index.html").read_text()
    html = html.replace('"/static/', '"./static/').replace("'/static/", "'./static/")
    html = html.replace("<head>", "<head>\n<script src=\"shim.js\"></script>", 1)
    html = html.replace("</header>", "</header>\n<div id=\"demo-banner\">Online demo: this page plays 4 recorded "
                        "sessions of the NetGuard agent on the simulated SQU campus network. Pick one on the left "
                        "and press <b>Play replay</b>. To inject your own faults, run it locally (see the README).</div>", 1)
    html = html.replace("</head>", "<style>#demo-banner{background:#1b2230;color:#f0c75e;padding:6px 14px;"
                        "font:13px system-ui,sans-serif;border-bottom:1px solid #2c3648}</style>\n</head>", 1)
    (out / "index.html").write_text(html)
    (out / ".nojekyll").write_text("")
    print("built", out)


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "site")
