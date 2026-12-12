"""Automated checks for the simulator, faults, safety layer, baseline and the agent loop.

Run with:  pytest -q
The agent loop is tested with a scripted stand-in for the Claude API (ScriptedClient),
so these tests need no API key and no internet.
"""
import random
from types import SimpleNamespace as NS

import pytest

from netguard.agent import SafetyLayer
from netguard.agent.claude_agent import ClaudeAgent
from netguard.backends import SimBackend
from netguard.backends.sim import mm1k
from netguard.baseline import RuleBaseline
from netguard.core.controller import compute_routes
from netguard.eval.score import score
from netguard.faults import apply_fault, build_scenario, generate_suite, make_fault, oracle_health


@pytest.fixture
def b():
    return SimBackend(seed=3)


# ---- routing -----------------------------------------------------------
def test_dijkstra_and_ecmp(b):
    r1 = b.state.ospf["R1"]
    assert r1["192.168.100.0/24"] == {"metric": 2, "nexthops": ["R2", "R3"]}     # two equal-cost paths
    assert r1["192.168.20.0/24"] == {"metric": 1, "nexthops": ["R3"]}
    assert b.state.ospf["R2"]["192.168.20.0/24"]["metric"] == 2                   # via R1 or R4, never the cost-10 diagonal
    assert "R3" not in b.state.ospf["R2"]["192.168.20.0/24"]["nexthops"]


def test_reroute_after_r1_r2_failure(b):
    """The quiz question from the design session: R1-R2 fails -> R1 reaches the Data Center via R3 at cost 2."""
    link_up = dict(b.state.link_up, **{"R1-R2": False})
    t = compute_routes(b.topo, link_up, b.state.node_up)
    assert t["R1"]["192.168.100.0/24"] == {"metric": 2, "nexthops": ["R3"]}


def test_healthy_network(b):
    assert b.ping("H1", "WEB").data["loss_pct"] == 0
    assert b.traceroute("H3", "WEB").data["reached"]
    assert b.dns_lookup("H2").data["answer"] == "192.168.100.10"
    assert b.http_get("H4").data["status"] == 200
    assert b.health()["availability"] == 1.0


def test_mm1k_queue():
    low, _ = mm1k(10, 100)
    high, loss_high = mm1k(95, 100)
    over, loss_over = mm1k(200, 100)
    assert low < high < over                       # delay grows with load
    assert loss_high < 0.01 and abs(loss_over - 0.5) < 0.01   # overload: loss -> 1 - 1/rho


# ---- fault signatures --------------------------------------------------
def test_routing_loop_signature(b):
    apply_fault(b, make_fault(b, "routing_loop", "severe", random.Random(1), target="R2-R3"))
    d = b.traceroute("H3", "WEB").data
    names = [h["name"] for h in d["hops"]]
    assert not d["reached"] and names[1:5] == ["R2", "R3", "R2", "R3"]
    assert "&" in b.ping("H3", "WEB").data["marks"]            # TTL expired in transit


def test_link_failure_then_reroute(b):
    apply_fault(b, make_fault(b, "link_failure", target="R2-R4"))
    assert any(not b.traceroute(h, "WEB").data["reached"] for h in ("H1", "H2"))
    b.reroute()
    assert all(b.traceroute(h, "WEB").data["reached"] for h in ("H1", "H2", "H3", "H4"))


def test_refused_vs_timeout(b):
    apply_fault(b, make_fault(b, "web_server_down", "severe"))
    assert b.http_get("H1").data["error"] == "refused" and b.ping("H1", "WEB").data["received"] > 0
    b.reset()
    apply_fault(b, make_fault(b, "firewall_block", "severe", random.Random(1), port="http"))
    assert b.http_get("H1").data["error"] == "timeout" and b.ping("H1", "WEB").data["received"] > 0


def test_dns_faults(b):
    apply_fault(b, make_fault(b, "dns_failure", "severe"))
    assert b.dns_lookup("H1").data["status"] == "REFUSED"
    assert b.dns_lookup("H1", server="DNS2").data["status"] == "NOERROR"
    assert b.http_get("H1").data["error"] == "dns_failure" and b.http_get("H1", "192.168.100.10").data["status"] == 200


def test_congestion_and_rate_limit(b):
    sc = build_scenario(b, 11, "single", "congestion", "severe")
    f = sc.faults[0]
    stats = b.link_stats()[f.params["bottleneck"]]
    assert max(stats["util_ab"], stats["util_ba"]) > 1.3 and max(stats["loss_ab"], stats["loss_ba"]) > 0.2
    b.rate_limit(f.params["src"], 20)
    stats = b.link_stats()[f.params["bottleneck"]]
    assert max(stats["util_ab"], stats["util_ba"]) < 1.0


def test_node_failure_management_unreachable(b):
    b.set_node("R2", False)
    assert b.show_interfaces("R2").data["error"] == "unreachable"
    assert [i for i in b.show_interfaces("R1").data["interfaces"] if i["peer"] == "R2"][0]["status"] == "down"


# ---- safety layer ------------------------------------------------------
def test_safety_gates(b):
    s = SafetyLayer(b)
    assert s.execute("shutdown_router", {"router": "R1"})["status"] == "blocked"                       # not on the allow-list
    assert s.execute("remove_firewall_rule", {"router": "R4", "rule_id": 10}, 0.99)["status"] == "blocked"   # golden rule
    assert s.execute("reroute", {}, 0.3)["status"] == "refused_low_confidence"
    assert s.execute("rate_limit", {"host": "H1", "mbps": 1}, 0.9)["status"] == "blocked"
    assert len(b.state.fw["R4"]) == 1


def test_safety_rollback(b):
    """Failing over to a broken DNS2 makes things worse, so the change must be undone."""
    b.set_service("DNS2", running=False)
    rec = SafetyLayer(b).execute("set_dns_server", {"server": "DNS2"}, 0.9)
    assert rec["status"] == "rolled_back" and b.state.resolver == "DNS1"


def test_safety_approval_mode(b):
    apply_fault(b, make_fault(b, "web_server_down", "severe"))
    deny = SafetyLayer(b, mode="approve", approver=lambda rec: False)
    assert deny.execute("restart_service", {"device": "WEB", "service": "web"}, 0.9)["status"] == "denied"
    assert not b.state.services["WEB"]["running"]
    allow = SafetyLayer(b, mode="approve", approver=lambda rec: True)
    assert allow.execute("restart_service", {"device": "WEB", "service": "web"}, 0.9)["status"] == "executed"


# ---- baseline and scoring ---------------------------------------------
def test_baseline_on_suite(b):
    exact, compound_exact = 0, 0
    suite = generate_suite()
    assert len(suite) == 50
    for s in suite:
        sc = build_scenario(b, s["seed"], s["kind"], s["type"], s["severity"], s["id"])
        orc = oracle_health(b, sc)
        r = score(b.topo, sc, RuleBaseline(b, SafetyLayer(b)).run(), orc)
        exact += r["detection_exact"]
        compound_exact += r["detection_exact"] and sc.kind == "compound"
    assert exact >= 25 and compound_exact == 0      # good on single faults, blind to compound ones


# ---- agent loop with a scripted stand-in for the API --------------------
class ScriptedClient:
    """Plays back a fixed list of assistant turns. Stands in for anthropic.Anthropic in tests only."""

    def __init__(self, turns):
        self.turns = list(turns)
        self.messages = self
        self.seen = []

    def create(self, **kw):
        self.seen.append(kw)
        blocks = []
        for i, item in enumerate(self.turns.pop(0)):
            if isinstance(item, str):
                blocks.append(NS(type="text", text=item))
            else:
                blocks.append(NS(type="tool_use", id=f"tu{len(self.seen)}_{i}", name=item[0], input=item[1]))
        return NS(content=blocks, stop_reason="tool_use", usage=NS(input_tokens=10, output_tokens=5))


def test_agent_loop_dns_incident(b):
    sc = build_scenario(b, 5, "single", "dns_failure", "severe")
    script = [
        ["Check name resolution first.", ("dns_lookup", {"src": "H1"})],
        ["Refused: is the backup server fine?", ("dns_lookup", {"src": "H1", "server": "DNS2"})],
        [("update_hypotheses", {"hypotheses": [{"name": "DNS1 service down", "probability": 0.9}]})],
        ["Restart the crashed service.", ("restart_service", {"device": "DNS1", "service": "dns", "confidence": 0.9,
                                                              "justification": "udp/53 refused on DNS1, DNS2 answers"})],
        [("submit_report", {"summary": "DNS1 was down; restarted.", "network_healthy": False,
                            "faults": [{"fault_type": "dns_failure", "location": "DNS1", "confidence": 0.9,
                                        "evidence": ["connection refused from DNS1"]}],
                            "root_cause_explanation": "DNS service crashed.",
                            "escalation": {"needed": False, "reason": ""}, "overall_confidence": 0.9})],
    ]
    events = []
    agent = ClaudeAgent(b, SafetyLayer(b), emit=events.append, client=ScriptedClient(script))
    res = agent.run()
    r = score(b.topo, sc, res, oracle_health(b, sc))
    assert res.error is None and res.obs_calls == 2
    assert r["detection_exact"] and r["all_located"] and r["recovered"]
    assert {e["type"] for e in events} >= {"thought", "tool_call", "tool_result", "hypotheses", "action_result", "report"}


def test_agent_budget_is_enforced(b):
    script = [[("ping", {"src": "H1", "dst": "WEB"})] for _ in range(4)] + [
        [("submit_report", {"summary": "ok", "network_healthy": True, "faults": [], "root_cause_explanation": "",
                            "escalation": {"needed": False, "reason": ""}, "overall_confidence": 0.8})]]
    client = ScriptedClient(script)
    res = ClaudeAgent(b, SafetyLayer(b), client=client, budget=3).run()
    assert res.obs_calls == 3
    assert "BUDGET EXHAUSTED" in str(client.seen[-1]["messages"])
