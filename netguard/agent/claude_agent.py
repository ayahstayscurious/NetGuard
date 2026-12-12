"""NetGuard's brain: Claude in a ReAct loop (reason -> call a tool -> observe -> repeat).

Claude never touches the network. It can only:
  * ask for observation tools (read-only, at most 15 per incident)
  * request recovery actions, which the safety layer may block, ask a human about, or roll back
  * record its hypotheses and submit one structured incident report
"""
from __future__ import annotations

import os
import time

from ..backends.base import ACTION_TOOLS, OBSERVATION_TOOLS
from .result import IncidentResult, ToolRunner
from .tools import ALL_TOOLS

DEFAULT_MODEL = os.environ.get("NETGUARD_MODEL", "claude-sonnet-5-5")
TICKET = ("NOC ticket: monitoring raised an alert for the SQU campus network and users may be affected. "
          "Investigate, find every root cause, restore service where it is safe to do so, and submit your report. "
          "It is also possible that nothing is wrong.")

SYSTEM_PROMPT = """You are NetGuard, a network operations (NOC) engineer for the Sultan Qaboos University campus network. \
You diagnose faults the way a careful human engineer does: form hypotheses, run the test that best separates them, \
and only change the network when the evidence is strong.

{inventory}

HOW TO WORK
- Before each tool call write one or two sentences of reasoning: what you expect to learn and which hypotheses it separates. \
The operator reads this live, so it is your explanation.
- You have {budget} observation calls for the whole incident. Spend them on tests that discriminate between hypotheses. \
Recovery actions, update_hypotheses and submit_report are free.
- Work bottom-up through the layers: is the path physically there (interfaces, links, routers), does routing deliver packets \
(routing tables, traceroute), then do services answer (DNS, HTTP).
- Test from more than one LAN: equal-cost multipath means two PCs can take different paths, and a fault may hit only one building.
- Several faults can be present at once. After you find one, check that the other layers are also clean before you conclude.
- Report root causes, not symptoms. If a failed link pushes traffic onto another path, the fault is the link, not the busy path.
- Useful distinctions: "connection refused" means the host answered but nothing listens on the port; "timed out" means \
packets vanished (filter or dead path); an IP that pings while its name fails points at DNS; the same routers repeating in a \
traceroute or 'TTL expired' points at a routing loop; a static route overrides OSPF.
- A busy link is only a congestion fault when it is saturated (load near 100% with output drops), not merely well used.

CHANGING THE NETWORK
- Every recovery action goes through a safety layer: it may be blocked by policy, need human approval, and it is verified by \
an automatic health check and rolled back if things get worse. The result tells you what happened.
- State an honest confidence with each action. Below 0.6 the action is refused: gather evidence or escalate instead.
- Never remove golden-configuration firewall rules.
- Physical failures (dead cable, dead router) cannot be repaired remotely. Reroute around them when a redundant path exists, \
and set escalation.needed = true so a technician is sent. Also escalate when you are unsure or when service is still degraded.

FINISHING
- Call submit_report exactly once, at the end. List every root-cause fault with its location, quote the tool output that proves \
it, list hypotheses you ruled out and why, and say how the fix was verified. If the network is healthy, say so and list no faults."""


def _block_to_dict(b):
    if b.type == "text":
        return {"type": "text", "text": b.text}
    if b.type == "tool_use":
        return {"type": "tool_use", "id": b.id, "name": b.name, "input": b.input}
    return None


class ClaudeAgent:
    name = "claude"

    def __init__(self, backend, safety, emit=None, model: str | None = None, client=None,
                 budget: int = 15, max_steps: int = 30, temperature: float | None = 0.0):
        self.b = backend
        self.safety = safety
        self.model = model or DEFAULT_MODEL
        self.run_ = ToolRunner(backend, emit, budget)
        safety.emit = self.run_.emit
        self.max_steps = max_steps
        self.temperature = temperature
        self.usage = {"input_tokens": 0, "output_tokens": 0, "api_calls": 0}
        if client is None:
            import anthropic
            client = anthropic.Anthropic(max_retries=4)      # reads ANTHROPIC_API_KEY
        self.client = client
        self.system = SYSTEM_PROMPT.format(inventory=backend.topo.inventory_text(), budget=budget)

    # ---- one API call ---------------------------------------------------
    def _call(self, messages):
        kw = dict(model=self.model, max_tokens=2500, tools=ALL_TOOLS, messages=messages,
                  system=[{"type": "text", "text": self.system, "cache_control": {"type": "ephemeral"}}])
        if self.temperature is not None:
            kw["temperature"] = self.temperature
        try:
            resp = self.client.messages.create(**kw)
        except Exception as e:                       # some models do not accept a temperature setting
            if self.temperature is not None and "temperature" in str(e).lower():
                self.temperature = None
                kw.pop("temperature")
                resp = self.client.messages.create(**kw)
            else:
                raise
        u = getattr(resp, "usage", None)
        if u is not None:
            self.usage["input_tokens"] += getattr(u, "input_tokens", 0) or 0
            self.usage["output_tokens"] += getattr(u, "output_tokens", 0) or 0
        self.usage["api_calls"] += 1
        return resp

    # ---- tool dispatch --------------------------------------------------
    def _dispatch(self, name, args):
        """Returns (text for Claude, report or None)."""
        r = self.run_
        args = dict(args or {})
        if name in OBSERVATION_TOOLS:
            res, err = r.observe(name, args)
            if err:
                return err, None
            return f"{res.text}\n[observations left: {r.remaining}]", None
        if name in ACTION_TOOLS:
            conf = float(args.pop("confidence", 0.0) or 0.0)
            just = str(args.pop("justification", ""))
            rec = self.safety.execute(name, args, conf, just)
            return rec["message"], None
        if name == "update_hypotheses":
            items = sorted(args.get("hypotheses", []), key=lambda h: -float(h.get("probability", 0)))
            r.emit({"type": "hypotheses", "items": items, "note": args.get("note", "")})
            return "Hypotheses recorded.", None
        if name == "submit_report":
            return "Report received. Incident closed.", args
        return f"Unknown tool '{name}'.", None

    # ---- the ReAct loop -------------------------------------------------
    def run(self, ticket: str = TICKET) -> IncidentResult:
        t0 = time.time()
        r = self.run_
        out = IncidentResult(engine=self.name)
        out.health_before = self.b.health()
        messages = [{"role": "user", "content": ticket}]
        report, nudges = None, 0
        try:
            for _ in range(self.max_steps):
                resp = self._call(messages)
                blocks = [d for d in (_block_to_dict(b) for b in resp.content) if d]
                for d in blocks:
                    if d["type"] == "text" and d["text"].strip():
                        r.emit({"type": "thought", "text": d["text"].strip()})
                uses = [d for d in blocks if d["type"] == "tool_use"]
                messages.append({"role": "assistant", "content": blocks or [{"type": "text", "text": "(no output)"}]})
                if not uses:
                    nudges += 1
                    if nudges > 2:
                        out.error = "model stopped without submitting a report"
                        break
                    messages.append({"role": "user", "content": "Continue: run the next test, take an action, or call submit_report."})
                    continue
                results = []
                for u in uses:
                    text, rep = self._dispatch(u["name"], u["input"])
                    if rep is not None:
                        report = rep
                    results.append({"type": "tool_result", "tool_use_id": u["id"], "content": text})
                messages.append({"role": "user", "content": results})
                if report is not None:
                    break
            else:
                out.error = "step limit reached without a report"
        except Exception as e:                       # API or network failure: report it, never crash the caller
            out.error = f"{type(e).__name__}: {e}"
            r.emit({"type": "error", "text": out.error})

        if report is not None:
            out.report = report
            out.healthy = bool(report.get("network_healthy")) and not report.get("faults")
            out.faults = list(report.get("faults") or [])
            out.escalated = bool((report.get("escalation") or {}).get("needed"))
            r.emit({"type": "report", "report": report})
        else:
            out.healthy = False
            out.escalated = True
            out.report = {"summary": "No report was produced; escalated to a human.", "network_healthy": False,
                          "faults": [], "root_cause_explanation": out.error or "",
                          "escalation": {"needed": True, "reason": out.error or "no report"}, "overall_confidence": 0.0}
        out.actions = self.safety.log
        out.obs_calls = r.calls
        out.health_after = self.b.health()
        out.usage = dict(self.usage, model=self.model)
        out.seconds = time.time() - t0
        out.events = r.events
        return out
