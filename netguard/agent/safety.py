"""Safety layer: the only door through which an engine can change the network.

Every requested action passes five gates, in this order:
  1. allow-list      only six named recovery actions exist; anything else is blocked
  2. policy checks   golden-config firewall rules are protected, rate limits are bounded, at most 6 actions
  3. confidence      below the threshold (60 %) the action is refused and the agent must escalate
  4. approval        in "approve" mode a human must click Approve first
  5. verify          health is probed before and after; if it got worse, the change is rolled back
"""
from __future__ import annotations

from ..backends.base import ACTION_TOOLS

MAX_ACTIONS = 6
MIN_RATE, MAX_RATE = 5.0, 100.0


def describe(action: str, args: dict) -> str:
    a = args
    return {
        "reroute": "Recompute routes around failed links/routers (controller reroute)",
        "remove_static_route": f"Remove static route {a.get('prefix')} on {a.get('router')}",
        "restart_service": f"Restart the {a.get('service')} service on {a.get('device')}",
        "set_dns_server": f"Point all clients at {a.get('server')} for DNS",
        "remove_firewall_rule": f"Remove firewall rule {a.get('rule_id')} on {a.get('router')}",
        "rate_limit": f"Rate-limit {a.get('host')} to {a.get('mbps')} Mbps",
    }.get(action, f"{action} {args}")


def _fmt(h: dict) -> str:
    rtt = f"{h['rtt_ms']:.1f} ms" if h.get("rtt_ms") is not None else "n/a"
    return f"availability {h['availability'] * 100:.0f}%, avg ping loss {h['loss_pct']:.0f}%, avg RTT {rtt}"


class SafetyLayer:
    def __init__(self, backend, mode: str = "auto", min_confidence: float = 0.6, approver=None, emit=None):
        self.backend = backend
        self.mode = mode                      # "auto" | "approve"
        self.min_confidence = min_confidence
        self.approver = approver              # callable(request dict) -> bool
        self.emit = emit or (lambda ev: None)
        self.log = []

    def _policy(self, action: str, args: dict):
        """Returns an error string if the request violates policy."""
        b = self.backend
        if action == "remove_firewall_rule":
            rules = b.state.fw.get(args.get("router"), [])
            rule = next((r for r in rules if r["id"] == args.get("rule_id")), None)
            if rule and rule["tag"] == "baseline":
                return ("rule is part of the golden configuration (baseline security policy). "
                        "Removing it is not permitted; look for a rule that is NOT in the golden config.")
        if action == "rate_limit":
            mbps = float(args.get("mbps", -1))
            if mbps != 0 and not (MIN_RATE <= mbps <= MAX_RATE):
                return f"rate limit must be between {MIN_RATE:g} and {MAX_RATE:g} Mbps (or 0 to remove a limit)."
        if len([l for l in self.log if l["status"] in ("executed", "rolled_back")]) >= MAX_ACTIONS:
            return f"action limit reached ({MAX_ACTIONS} per incident). Escalate to a human."
        return None

    def execute(self, action: str, args: dict, confidence: float = 1.0, justification: str = "") -> dict:
        rec = {"action": action, "args": args, "confidence": confidence, "justification": justification,
               "description": describe(action, args), "status": "", "message": "",
               "health_before": None, "health_after": None}
        self.log.append(rec)

        def done(status, message):
            rec["status"], rec["message"] = status, message
            self.emit({"type": "action_result", **{k: rec[k] for k in
                       ("action", "args", "description", "status", "message", "health_before", "health_after")}})
            return rec

        if action not in ACTION_TOOLS:
            return done("blocked", f"BLOCKED: '{action}' is not on the allow-list {list(ACTION_TOOLS)}.")
        err = self._policy(action, args)
        if err:
            return done("blocked", f"BLOCKED by policy: {err}")
        if confidence < self.min_confidence:
            return done("refused_low_confidence",
                        f"REFUSED: confidence {confidence:.2f} is below the {self.min_confidence:.2f} threshold. "
                        f"Do not change the network on a guess: gather more evidence or escalate to a human.")
        if self.mode == "approve":
            self.emit({"type": "action_request", "action": action, "args": args, "description": rec["description"],
                       "confidence": confidence, "justification": justification})
            if not (self.approver and self.approver(rec)):
                return done("denied", "DENIED: the human operator did not approve this action.")

        snap = self.backend.snapshot()
        before = self.backend.health()
        rec["health_before"] = before
        try:
            res = getattr(self.backend, action)(**args)
        except TypeError as e:
            return done("invalid", f"INVALID arguments for {action}: {e}")
        if not res.ok:
            return done("invalid", f"INVALID: {res.data.get('message', res.text)}")
        after = self.backend.health()
        rec["health_after"] = after
        # worse = fewer services working; ping loss alone is noisy under congestion, so it only counts
        # when availability did not improve and loss rose by a clear margin
        worse = (after["availability"] < before["availability"] - 0.04
                 or (after["availability"] <= before["availability"] + 0.04
                     and after["loss_pct"] > before["loss_pct"] + 25))
        if worse:
            self.backend.restore(snap)
            return done("rolled_back", f"ROLLED BACK: {res.text}\nThe automatic health check got worse "
                        f"({_fmt(before)}  ->  {_fmt(after)}), so the change was undone.")
        return done("executed", f"EXECUTED and kept. {res.text}\nAutomatic verification from all user PCs: "
                    f"{_fmt(before)}  ->  {_fmt(after)}.")
