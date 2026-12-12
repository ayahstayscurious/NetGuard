"""Mutable network state shared by both backends.

Two kinds of state live here:
  * physical state  (link_up, node_up, flows): changed by faults or repairs
  * configuration   (ospf, statics, firewall, resolver, services, rate limits):
    this is what the agent's recovery actions change, and what a rollback restores
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field

from .controller import compute_routes
from .topology import DNS_NAME, Topology

CONFIG_FIELDS = ("ospf", "statics", "fw", "resolver", "services", "rate_limits")


@dataclass
class NetState:
    link_up: dict = field(default_factory=dict)
    node_up: dict = field(default_factory=dict)
    flows: list = field(default_factory=list)
    ospf: dict = field(default_factory=dict)        # router -> {prefix: {metric, nexthops}}
    statics: dict = field(default_factory=dict)     # router -> {prefix: nexthop router}
    fw: dict = field(default_factory=dict)          # router -> [rule]
    resolver: str = "DNS1"                          # the DNS server clients are configured with
    services: dict = field(default_factory=dict)
    rate_limits: dict = field(default_factory=dict)  # host -> Mbps

    @classmethod
    def initial(cls, topo: Topology) -> "NetState":
        s = cls()
        s.link_up = {lid: True for lid in topo.links}
        s.node_up = {d: True for d in topo.devices}
        s.ospf = compute_routes(topo, s.link_up, s.node_up)
        s.statics = {r: {} for r in topo.routers}
        s.fw = {r: [] for r in topo.routers}
        # golden config: one legitimate rule that must never be removed
        s.fw["R4"].append({"id": 10, "action": "deny", "proto": "tcp", "src": "any",
                           "dst": "any", "dport": 23, "tag": "baseline"})
        s.services = {
            "DNS1": {"kind": "dns", "running": True, "records": {DNS_NAME: "192.168.100.10"}},
            "DNS2": {"kind": "dns", "running": True, "records": {DNS_NAME: "192.168.100.10"}},
            "WEB":  {"kind": "web", "running": True, "mode": "ok"},
        }
        return s

    def config_snapshot(self) -> dict:
        return {k: copy.deepcopy(getattr(self, k)) for k in CONFIG_FIELDS}

    def config_restore(self, snap: dict) -> None:
        for k in CONFIG_FIELDS:
            setattr(self, k, copy.deepcopy(snap[k]))
