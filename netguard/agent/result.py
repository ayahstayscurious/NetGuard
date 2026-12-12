"""Shared plumbing for every diagnosis engine (Claude agent and rule baseline)."""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field

from ..backends.base import OBSERVATION_TOOLS


@dataclass
class IncidentResult:
    engine: str
    healthy: bool = True                           # engine's verdict: is the network healthy?
    faults: list = field(default_factory=list)     # [{fault_type, location, severity, confidence, evidence}]
    report: dict = field(default_factory=dict)     # full structured incident report
    actions: list = field(default_factory=list)    # safety-layer log of every attempted action
    obs_calls: int = 0
    seconds: float = 0.0
    escalated: bool = False
    health_before: dict = field(default_factory=dict)
    health_after: dict = field(default_factory=dict)
    events: list = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    error: str | None = None

    def to_dict(self):
        return asdict(self)


class ToolRunner:
    """Runs observation tools by name, counts them against the budget and emits UI events."""

    def __init__(self, backend, emit=None, budget: int = 15):
        self.backend = backend
        self.budget = budget
        self.calls = 0
        self.events = []
        self._emit = emit
        self._t0 = time.time()
        self._n = 0

    def emit(self, ev: dict) -> None:
        ev = {"t": round(time.time() - self._t0, 2), **ev}
        self.events.append(ev)
        if self._emit:
            self._emit(ev)

    @property
    def remaining(self) -> int:
        return self.budget - self.calls

    def observe(self, tool: str, args: dict):
        """Returns (ToolResult | None, error text). None = refused (unknown tool or budget spent)."""
        if tool not in OBSERVATION_TOOLS:
            return None, f"'{tool}' is not an observation tool."
        if self.calls >= self.budget:
            return None, (f"OBSERVATION BUDGET EXHAUSTED ({self.budget} calls used). Decide with the evidence you "
                          f"have: take a recovery action if justified, then call submit_report.")
        self._n += 1
        cid = f"c{self._n}"
        self.emit({"type": "tool_call", "id": cid, "tool": tool, "args": args})
        try:
            res = getattr(self.backend, tool)(**args)
        except TypeError as e:
            self.emit({"type": "tool_result", "id": cid, "tool": tool, "text": f"% Invalid arguments: {e}", "ok": False})
            return None, f"% Invalid arguments for {tool}: {e}"
        if res.ok:
            self.calls += 1
        probe = None
        if tool in ("ping", "traceroute", "dns_lookup", "http_get") and res.ok:
            probe = {"src": args.get("src"), "path": res.data.get("path"),
                     "ok": bool(res.data.get("received") or res.data.get("reached")
                                or res.data.get("status") in ("NOERROR", 200))}
        elif res.ok and "router" in args:
            probe = {"src": args["router"], "path": [args["router"]], "ok": not res.data.get("error")}
        self.emit({"type": "tool_result", "id": cid, "tool": tool, "text": res.text, "ok": res.ok,
                   "probe": probe, "budget_left": self.remaining})
        return res, None
