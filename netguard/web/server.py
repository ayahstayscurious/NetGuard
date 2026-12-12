"""NetGuard web app: FastAPI + one WebSocket that streams network state and agent events.

  browser  <--WebSocket--  server  --Backend API-->  sim or real network
                              |
                              +-- diagnosis thread (Claude agent or rule baseline) --> safety layer
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ..agent import SafetyLayer
from ..agent.claude_agent import DEFAULT_MODEL, ClaudeAgent
from ..backends import make_backend
from ..baseline import RuleBaseline
from ..eval.score import score
from ..faults import (FAULT_TYPES, Scenario, apply_fault, apply_scenario, build_scenario, campus_flows,
                      make_fault, oracle_health)
from ..faults.injector import FaultError

STATIC = Path(__file__).parent / "static"
RECORDINGS = Path(os.environ.get("NETGUARD_RECORDINGS", Path(__file__).resolve().parents[2] / "recordings"))


def load_env_file():
    """Read KEY=value lines from a .env file next to run.py (so the API key never goes in the code)."""
    env = Path(__file__).resolve().parents[2] / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


class Hub:
    def __init__(self, backend_kind: str = "sim"):
        self.backend = make_backend(backend_kind, seed=int(time.time()) % 100000)
        self.clients: set[WebSocket] = set()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.scenario = Scenario("live", "custom", 0, 12)
        self.running = False
        self.mode = "auto"
        self._approval = None           # (threading.Event, [decision])
        self._record = None
        self.reset()

    # ---- network control ---------------------------------------------------
    def reset(self):
        seed = random.randrange(10 ** 6)
        self.backend.reset()
        self.backend.set_flows(campus_flows(random.Random(seed)))
        self.scenario = Scenario("live", "custom", seed, 12)

    def state(self) -> dict:
        st = self.backend.ui_state()
        h = self.backend.health(pings=3)
        st["health"] = {"availability": h["availability"], "loss_pct": h["loss_pct"], "rtt_ms": h["rtt_ms"],
                        "hosts": h["hosts"]}
        st["truth"] = [f.to_dict() for f in self.scenario.faults]
        st["running"] = self.running
        st["mode"] = self.mode
        return st

    # ---- pushing to browsers -------------------------------------------------
    def send(self, kind: str, payload: dict):
        msg = {"kind": kind, kind: payload}
        if self._record is not None:
            self._record.append({"t": round(time.time() - self._t0, 2), **msg})
        if self.loop:
            asyncio.run_coroutine_threadsafe(self._broadcast(msg), self.loop)

    async def _broadcast(self, msg):
        dead = []
        for ws in list(self.clients):
            try:
                await ws.send_text(json.dumps(msg))
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    def push_state(self):
        self.send("state", self.state())

    # ---- diagnosis -------------------------------------------------------------
    def _emit(self, ev: dict):
        self.send("event", ev)
        if ev["type"] == "action_result":
            self.push_state()

    def _approver(self, rec) -> bool:
        gate = (threading.Event(), [False])
        self._approval = gate
        gate[0].wait(timeout=300)
        self._approval = None
        return gate[1][0]

    def approve(self, ok: bool):
        if self._approval:
            self._approval[1][0] = ok
            self._approval[0].set()

    def diagnose(self, engine: str, mode: str):
        if self.running:
            raise HTTPException(409, "a diagnosis is already running")
        if engine == "claude" and not os.environ.get("ANTHROPIC_API_KEY"):
            raise HTTPException(400, "No Anthropic API key. Put ANTHROPIC_API_KEY in a .env file or paste it in the UI.")
        self.running, self.mode = True, mode
        self._record, self._t0 = [], time.time()
        threading.Thread(target=self._run, args=(engine, mode), daemon=True).start()

    def _run(self, engine, mode):
        b = self.backend
        try:
            start_scenario = self.scenario.to_dict()
            self.send("event", {"type": "start", "engine": engine, "mode": mode,
                                "model": DEFAULT_MODEL if engine == "claude" else "fixed rules"})
            self.push_state()
            safety = SafetyLayer(b, mode=mode, approver=self._approver)
            agent = (ClaudeAgent(b, safety, emit=self._emit) if engine == "claude"
                     else RuleBaseline(b, safety, emit=self._emit))
            res = agent.run()
            sc = Scenario.from_dict(start_scenario)
            s = score(b.topo, sc, res, oracle_health(b, sc))
            done = {"type": "done", "engine": engine, "seconds": round(res.seconds, 1), "obs_calls": res.obs_calls,
                    "error": res.error, "usage": res.usage, "escalated": res.escalated,
                    "health_before": res.health_before, "health_after": res.health_after,
                    "score": {k: s[k] for k in ("n_faults", "found", "located", "false_alarms", "detection_exact",
                                                "all_located", "recovered", "per_fault", "needs_escalation",
                                                "escalation_correct")}}
            self.running = False
            self.send("event", done)
            self.push_state()
            self._save_recording(engine, start_scenario, res)
        except Exception as e:                      # never leave the UI stuck in "running"
            self.running = False
            self.send("event", {"type": "error", "text": f"{type(e).__name__}: {e}"})
            self.push_state()
        finally:
            self._record = None

    # ---- recordings / replay -----------------------------------------------------
    def _save_recording(self, engine, scenario, res):
        if self.backend.name != "sim" or res.error:
            return
        RECORDINGS.mkdir(parents=True, exist_ok=True)
        rid = time.strftime("%Y%m%d-%H%M%S") + f"-{engine}"
        types = "+".join(f["type"] for f in scenario["faults"]) or "healthy"
        meta = {"id": rid, "engine": engine, "model": res.usage.get("model", "fixed rules"),
                "created": time.strftime("%Y-%m-%d %H:%M"), "title": types, "scenario": scenario,
                "messages": self._record}
        (RECORDINGS / f"{rid}.json").write_text(json.dumps(meta))

    def recordings(self):
        out = []
        if RECORDINGS.exists():
            for p in sorted(RECORDINGS.glob("*.json"), reverse=True):
                try:
                    d = json.loads(p.read_text())
                    out.append({k: d[k] for k in ("id", "engine", "model", "created", "title")})
                except Exception:
                    continue
        return out

    def replay(self, rid: str):
        if self.running:
            raise HTTPException(409, "busy")
        p = RECORDINGS / f"{rid}.json"
        if not p.exists() or self.backend.name != "sim":
            raise HTTPException(404, "recording not found (replay needs the sim backend)")
        rec = json.loads(p.read_text())
        self.running = True
        threading.Thread(target=self._replay, args=(rec,), daemon=True).start()

    def _replay(self, rec):
        """Re-create the recorded scenario, then play the recorded agent session with its real timing."""
        b = self.backend
        try:
            sc = Scenario.from_dict(rec["scenario"])
            apply_scenario(b, sc)
            self.scenario = sc
            self.send("event", {"type": "start", "engine": rec["engine"], "model": rec["model"], "replay": True,
                                "created": rec["created"], "mode": "auto"})
            self.push_state()
            last = 0.0
            for m in rec["messages"]:
                if m["kind"] != "event" or m["event"]["type"] == "start":
                    continue
                time.sleep(min(max(m["t"] - last, 0.15), 2.5))
                last = m["t"]
                ev = m["event"]
                if ev["type"] == "action_result" and ev["status"] == "executed":
                    getattr(b, ev["action"])(**ev["args"])       # apply the same change to the live sim
                if ev["type"] == "done":
                    self.running = False
                self.send("event", {**ev, "replay": True})
                if ev["type"] in ("action_result", "done"):
                    self.push_state()
        finally:
            self.running = False
            self.push_state()


class FaultReq(BaseModel):
    type: str
    severity: str | None = None
    target: str | None = None


class RandomReq(BaseModel):
    kind: str = "single"


class RepairReq(BaseModel):
    target: str


class DiagnoseReq(BaseModel):
    engine: str = "claude"
    mode: str = "auto"


class ApproveReq(BaseModel):
    approve: bool


class KeyReq(BaseModel):
    key: str


class ReplayReq(BaseModel):
    id: str


def create_app(backend_kind: str = "sim") -> FastAPI:
    load_env_file()
    app = FastAPI(title="NetGuard")
    hub = Hub(backend_kind)
    app.state.hub = hub

    @app.on_event("startup")
    async def _startup():
        hub.loop = asyncio.get_running_loop()

    @app.on_event("shutdown")
    async def _shutdown():
        hub.backend.close()

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/topology")
    def topology():
        t = hub.backend.topo
        return {
            "devices": [{"name": d.name, "kind": d.kind, "zone": d.zone, "ip": d.ip, "role": d.role, "pos": d.pos}
                        for d in t.devices.values()],
            "links": [{"id": l.id, "a": l.a, "b": l.b, "kind": l.kind, "capacity": l.capacity, "cost": l.cost,
                       "subnet": l.subnet, "a_ip": l.a_ip, "b_ip": l.b_ip} for l in t.links.values()],
            "zones": t.zones, "fault_types": FAULT_TYPES, "backend": hub.backend.name,
            "has_key": bool(os.environ.get("ANTHROPIC_API_KEY")), "model": DEFAULT_MODEL,
            "recordings": hub.recordings(),
        }

    @app.get("/api/state")
    def state():
        return hub.state()

    def _guard():
        if hub.running:
            raise HTTPException(409, "wait for the running diagnosis to finish")

    @app.post("/api/fault")
    def fault(req: FaultReq):
        _guard()
        try:
            f = make_fault(hub.backend, req.type, req.severity, random.Random(), req.target)
        except FaultError as e:
            raise HTTPException(400, str(e))
        apply_fault(hub.backend, f)
        hub.scenario.faults.append(f)
        hub.push_state()
        return f.to_dict()

    @app.post("/api/random")
    def random_scenario(req: RandomReq):
        _guard()
        hub.scenario = build_scenario(hub.backend, random.randrange(10 ** 6), req.kind)
        hub.push_state()
        return hub.scenario.to_dict()

    @app.post("/api/repair")
    def repair(req: RepairReq):
        _guard()
        b, t = hub.backend, hub.backend.topo
        lid = t.canonical_link_id(req.target) if "-" in req.target else None
        if lid:
            b.set_link(lid, True)
            hub.scenario.faults = [f for f in hub.scenario.faults if not (f.type == "link_failure" and f.location == lid)]
        elif req.target in t.devices:
            b.set_node(req.target, True)
            hub.scenario.faults = [f for f in hub.scenario.faults if not (f.type == "node_failure" and f.location == req.target)]
        else:
            raise HTTPException(400, "unknown element")
        hub.push_state()
        return {"ok": True}

    @app.post("/api/reset")
    def reset():
        _guard()
        hub.reset()
        hub.push_state()
        return {"ok": True}

    @app.post("/api/diagnose")
    def diagnose(req: DiagnoseReq):
        hub.diagnose(req.engine, req.mode)
        return {"ok": True}

    @app.post("/api/approve")
    def approve(req: ApproveReq):
        hub.approve(req.approve)
        return {"ok": True}

    @app.post("/api/key")
    def set_key(req: KeyReq):
        """Keep the key in this process's memory only (never written to disk)."""
        os.environ["ANTHROPIC_API_KEY"] = req.key.strip()
        return {"has_key": bool(req.key.strip())}

    @app.get("/api/recordings")
    def recordings():
        return hub.recordings()

    @app.post("/api/replay")
    def replay(req: ReplayReq):
        hub.replay(req.id)
        return {"ok": True}

    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        await sock.accept()
        hub.clients.add(sock)
        try:
            await sock.send_text(json.dumps({"kind": "state", "state": hub.state()}))
            while True:
                await sock.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            hub.clients.discard(sock)

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
