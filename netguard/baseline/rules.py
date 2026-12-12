"""Rule-based baseline: a fixed checklist followed by if/else rules.

This is the "no intelligence" comparison for the Claude agent. It always runs the
same 12 tests, reports the FIRST rule that matches (so it can never find two
faults at once), and applies a fixed action for that rule.
"""
from __future__ import annotations

import time

from ..agent.result import IncidentResult, ToolRunner

PROBE_HOSTS = ("H1", "H3")


class RuleBaseline:
    name = "baseline"

    def __init__(self, backend, safety, emit=None, budget: int = 15):
        self.b = backend
        self.safety = safety
        self.run_ = ToolRunner(backend, emit, budget)
        safety.emit = self.run_.emit

    def _obs(self, tool, **args):
        res, _ = self.run_.observe(tool, args)
        return res.data if res else {}

    def run(self) -> IncidentResult:
        t0 = time.time()
        r = self.run_
        out = IncidentResult(engine=self.name)
        out.health_before = self.b.health()
        r.emit({"type": "thought", "text": "Baseline: running the fixed checklist (interfaces on every router, "
                                           "then ping, traceroute, DNS and HTTP from H1 and H3)."})
        ifs = {x: self._obs("show_interfaces", router=x) for x in self.b.topo.routers}
        ping = {h: self._obs("ping", src=h, dst="WEB") for h in PROBE_HOSTS}
        trace = {h: self._obs("traceroute", src=h, dst="WEB") for h in PROBE_HOSTS}
        dns = {h: self._obs("dns_lookup", src=h) for h in PROBE_HOSTS}
        http = {h: self._obs("http_get", src=h) for h in PROBE_HOSTS}

        fault, why, action = None, "", None

        # rule 1: a router that does not answer
        dead = [x for x, d in ifs.items() if d.get("error")]
        down = [(x, i) for x, d in ifs.items() for i in d.get("interfaces", []) if i["status"] == "down"]
        loop = self._find_loop(trace)
        hot = [(x, i) for x, d in ifs.items() for i in d.get("interfaces", [])
               if i["tx_load_pct"] >= 90 or i["out_drops"] > 0]
        if dead:
            fault, why = ("node_failure", dead[0]), f"{dead[0]} does not answer on the management network"
            action = ("reroute", {})
        elif down:                                          # rule 2: an interface is down
            x, i = down[0]
            fault, why = ("link_failure", i["link"]), f"{x} {i['name']} towards {i['peer']} is down"
            action = ("reroute", {})
        elif loop:                                          # rule 3: traceroute repeats itself
            a, bb = loop
            link = self.b.topo.link_between(a, bb)
            fault, why = ("routing_loop", link.id if link else f"{a}-{bb}"), f"traceroute bounces between {a} and {bb}"
            action = "loop"
        elif hot:                                           # rule 4: a saturated interface
            x, i = max(hot, key=lambda p: p[1]["tx_load_pct"])
            fault, why = ("congestion", i["link"]), f"{x} {i['name']} is at {i['tx_load_pct']:.0f}% load with {i['out_drops']} drops"
            action = ("talker", x)
        elif any(d.get("status") != "NOERROR" or d.get("answer") != "192.168.100.10" for d in dns.values()):
            fault, why = ("dns_failure", "DNS1"), "the configured resolver does not return the correct address"
            action = ("set_dns_server", {"server": "DNS2"})
        elif any(h.get("error") == "refused" or h.get("status") == 503 for h in http.values()):
            fault, why = ("web_server_down", "WEB"), "HTTP is refused or returns 503 while the host answers ping"
            action = ("restart_service", {"device": "WEB", "service": "web"})
        elif any(h.get("error") == "timeout" for h in http.values()):
            fault, why = ("firewall_block", "R4"), "HTTP times out although ping works (assumes the Data Center edge filter)"
            action = "fw"
        elif any(p.get("loss_pct", 0) > 20 for p in ping.values()):
            fault, why = ("congestion", "unknown"), "ping loss above 20% with no other symptom"

        if fault is None:
            out.healthy = True
            r.emit({"type": "thought", "text": "Baseline: no rule matched. Network reported healthy."})
        else:
            out.healthy = False
            out.faults = [{"fault_type": fault[0], "location": fault[1], "severity": "unknown",
                           "confidence": 0.9, "evidence": [why]}]
            r.emit({"type": "thought", "text": f"Baseline: rule matched -> {fault[0]} at {fault[1]} ({why})."})
            self._act(action, fault)

        out.actions = self.safety.log
        out.obs_calls = r.calls
        out.health_after = self.b.health()
        out.report = {
            "summary": "No fault detected." if out.healthy else f"{fault[0]} at {fault[1]}: {why}.",
            "network_healthy": out.healthy, "faults": out.faults,
            "root_cause_explanation": why or "All checklist tests passed.",
            "hypotheses_ruled_out": [], "verification": "", "overall_confidence": 0.9,
            "escalation": {"needed": False, "reason": ""},
            "actions_taken": [a["description"] for a in out.actions if a["status"] == "executed"]}
        r.emit({"type": "report", "report": out.report})
        out.seconds = time.time() - t0
        out.events = r.events
        return out

    def _find_loop(self, trace):
        for d in trace.values():
            names = [h.get("name") for h in d.get("hops", []) if h.get("ip")]
            for i in range(len(names) - 2):
                if names[i] == names[i + 2] and names[i] != names[i + 1]:
                    return names[i], names[i + 1]
        return None

    def _act(self, action, fault):
        if action is None:
            return
        if action == "loop":
            a, bb = fault[1].split("-") if "-" in fault[1] else (None, None)
            for x in (a, bb):
                routes = self._obs("show_ip_route", router=x).get("routes", [])
                for rt in routes:
                    if rt["code"] == "S":
                        self.safety.execute("remove_static_route", {"router": x, "prefix": rt["prefix"]}, 0.9, "static route in a loop")
        elif action == "fw":
            rules = self._obs("show_firewall", router="R4").get("rules", [])
            extra = [x for x in rules if x["id"] != 10]
            if extra:
                self.safety.execute("remove_firewall_rule", {"router": "R4", "rule_id": extra[0]["id"]}, 0.9, "non-golden rule")
        elif isinstance(action, tuple) and action[0] == "talker":
            flows = self._obs("show_top_talkers", router=action[1]).get("flows", [])
            if flows:
                self.safety.execute("rate_limit", {"host": flows[0]["src"], "mbps": 20}, 0.9, "top talker on a saturated link")
        else:
            self.safety.execute(action[0], action[1], 0.9, "fixed action for the matched rule")
