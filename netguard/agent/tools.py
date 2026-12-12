"""Tool definitions given to Claude (JSON Schema, Anthropic tool-use format)."""
from __future__ import annotations

from ..faults.injector import FAULT_TYPES

_SRC = {"type": "string", "description": "Device to run the test from: H1, H2, H3, H4, WEB, DNS1, DNS2, R1, R2, R3 or R4."}
_ROUTER = {"type": "string", "enum": ["R1", "R2", "R3", "R4"]}
_CONF = {"type": "number", "description": "Your confidence (0 to 1) that this action is correct and safe."}
_JUST = {"type": "string", "description": "One sentence: the evidence that justifies this action."}


def _tool(name, desc, props, required):
    return {"name": name, "description": desc,
            "input_schema": {"type": "object", "properties": props, "required": required}}


OBSERVE = [
    _tool("ping", "Send ICMP echo requests (like Cisco 'ping'). Shows per-packet result codes, loss and round-trip time. "
          "Costs 1 observation.",
          {"src": _SRC, "dst": {"type": "string", "description": "Device name, IPv4 address, or DNS name such as www.squ.lab."},
           "count": {"type": "integer", "description": "Packets to send, 1-10 (default 5)."}}, ["src", "dst"]),
    _tool("traceroute", "Show the routers on the path hop by hop. Reveals where packets stop (!N, !H, * * *) "
          "and loops (the same routers repeating). Costs 1 observation.",
          {"src": _SRC, "dst": {"type": "string", "description": "Device name, IPv4 address, or DNS name."}}, ["src", "dst"]),
    _tool("dns_lookup", "Resolve a name with nslookup. Without 'server' it uses the resolver the clients are "
          "configured with; pass DNS1 or DNS2 to test one server directly. Costs 1 observation.",
          {"src": _SRC, "name": {"type": "string", "description": "Name to resolve (default www.squ.lab)."},
           "server": {"type": "string", "enum": ["DNS1", "DNS2"]}}, ["src"]),
    _tool("http_get", "Fetch a web page over tcp/80 with curl. Distinguishes HTTP status, 'connection refused', "
          "'timed out', 'no route to host' and 'could not resolve host'. Costs 1 observation.",
          {"src": _SRC, "target": {"type": "string", "description": "DNS name or IPv4 address (default www.squ.lab). Use the IP to bypass DNS."}}, ["src"]),
    _tool("show_ip_route", "Show a router's routing table: connected (C), static (S) and OSPF (O) routes with next hops. Costs 1 observation.",
          {"router": _ROUTER}, ["router"]),
    _tool("show_interfaces", "Show a router's interfaces: up/down state, bandwidth, transmit/receive rate, load and output drops. Costs 1 observation.",
          {"router": _ROUTER}, ["router"]),
    _tool("show_firewall", "Show a router's access list for transit traffic, with match counters. Costs 1 observation.",
          {"router": _ROUTER}, ["router"]),
    _tool("show_top_talkers", "Show the biggest traffic flows passing through a router (source, destination, rate). Costs 1 observation.",
          {"router": _ROUTER}, ["router"]),
]

ACT = [
    _tool("reroute", "RECOVERY ACTION. Ask the routing controller to rediscover live links and routers and reinstall "
          "shortest-path routes. Use after a link or router failure.",
          {"confidence": _CONF, "justification": _JUST}, ["confidence", "justification"]),
    _tool("remove_static_route", "RECOVERY ACTION. Delete one static route from a router so the OSPF route applies again.",
          {"router": _ROUTER, "prefix": {"type": "string", "description": "Exact prefix, e.g. 192.168.100.0/24."},
           "confidence": _CONF, "justification": _JUST}, ["router", "prefix", "confidence", "justification"]),
    _tool("restart_service", "RECOVERY ACTION. Restart a service: (DNS1, dns), (DNS2, dns) or (WEB, web). Restarting "
          "fixes a crashed or hung process; it does not change configuration or data.",
          {"device": {"type": "string", "enum": ["DNS1", "DNS2", "WEB"]}, "service": {"type": "string", "enum": ["dns", "web"]},
           "confidence": _CONF, "justification": _JUST}, ["device", "service", "confidence", "justification"]),
    _tool("set_dns_server", "RECOVERY ACTION. Point every client at DNS1 or DNS2 (DNS failover).",
          {"server": {"type": "string", "enum": ["DNS1", "DNS2"]}, "confidence": _CONF, "justification": _JUST},
          ["server", "confidence", "justification"]),
    _tool("remove_firewall_rule", "RECOVERY ACTION. Delete one access-list entry from a router by its rule number.",
          {"router": _ROUTER, "rule_id": {"type": "integer"}, "confidence": _CONF, "justification": _JUST},
          ["router", "rule_id", "confidence", "justification"]),
    _tool("rate_limit", "RECOVERY ACTION. Police the traffic one end host sends into the network (5-100 Mbps).",
          {"host": {"type": "string", "description": "H1, H2, H3, H4, WEB, DNS1 or DNS2."},
           "mbps": {"type": "number"}, "confidence": _CONF, "justification": _JUST},
          ["host", "mbps", "confidence", "justification"]),
]

META = [
    _tool("update_hypotheses", "Record your current ranked hypotheses so the operator can follow your reasoning. "
          "Free: does not cost an observation. Call it after the first few tests and whenever your belief changes.",
          {"hypotheses": {"type": "array", "items": {"type": "object", "properties": {
              "name": {"type": "string", "description": "Short label, e.g. 'DNS1 service down'."},
              "probability": {"type": "number", "description": "0 to 1."}}, "required": ["name", "probability"]}},
           "note": {"type": "string", "description": "What evidence moved your belief."}}, ["hypotheses"]),
    _tool("submit_report", "Finish the incident with a structured report. Call exactly once, last.",
          {"summary": {"type": "string", "description": "Two or three sentences a manager can read."},
           "network_healthy": {"type": "boolean", "description": "True only if you found no fault at all."},
           "faults": {"type": "array", "description": "Every ROOT-CAUSE fault found (empty if healthy). Do not list symptoms of another fault.",
                      "items": {"type": "object", "properties": {
                          "fault_type": {"type": "string", "enum": FAULT_TYPES},
                          "location": {"type": "string", "description": "link_failure/congestion/routing_loop: the link as 'A-B' (e.g. R2-R4). "
                                       "node_failure: the device. dns_failure: DNS1 or DNS2. web_server_down: WEB. firewall_block: the router holding the rule."},
                          "severity": {"type": "string", "enum": ["mild", "severe"]},
                          "confidence": {"type": "number"},
                          "evidence": {"type": "array", "items": {"type": "string"},
                                       "description": "Concrete observations, quoting the tool output that proves it."}},
                          "required": ["fault_type", "location", "confidence", "evidence"]}},
           "root_cause_explanation": {"type": "string", "description": "Cause-and-effect chain from root cause to what users experience, in plain language."},
           "hypotheses_ruled_out": {"type": "array", "items": {"type": "object", "properties": {
               "hypothesis": {"type": "string"}, "reason": {"type": "string"}}, "required": ["hypothesis", "reason"]}},
           "actions_taken": {"type": "array", "items": {"type": "string"}},
           "verification": {"type": "string", "description": "How you know the fix worked (or why nothing was changed)."},
           "escalation": {"type": "object", "properties": {"needed": {"type": "boolean"}, "reason": {"type": "string"}},
                          "required": ["needed", "reason"]},
           "overall_confidence": {"type": "number"}},
          ["summary", "network_healthy", "faults", "root_cause_explanation", "escalation", "overall_confidence"]),
]

ALL_TOOLS = OBSERVE + ACT + META
