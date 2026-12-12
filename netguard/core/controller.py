"""SDN-style routing controller.

It does what OSPF does inside every router, but centrally:
  1. build a graph of routers and the links it currently sees as up
  2. run Dijkstra (shortest path by link cost) towards every prefix
  3. give each router its next hops; when several neighbours tie on cost,
     keep all of them (ECMP, equal-cost multipath)

The result is a per-router table  {prefix: {"metric": m, "nexthops": [router, ...]}}.
"""
from __future__ import annotations

import networkx as nx

from .topology import Topology


def compute_routes(topo: Topology, link_up: dict, node_up: dict) -> dict:
    def ok(link):
        return link_up[link.id] and node_up[link.a] and node_up[link.b]

    g = nx.Graph()
    for r in topo.routers:
        if node_up[r]:
            g.add_node(r)
    for l in topo.core_links():
        if ok(l):
            g.add_edge(l.a, l.b, cost=l.cost)

    # who advertises each prefix right now
    adverts = {}
    for cidr, lan in topo.lans.items():
        r, s = lan["router"], lan["switch"]
        if node_up[r] and ok(topo.link_between(r, s)):
            adverts[cidr] = [r]
    for l in topo.core_links():
        if ok(l):
            adverts[l.subnet] = [l.a, l.b]
    for r in topo.routers:
        if node_up[r]:
            adverts[topo.devices[r].ip + "/32"] = [r]

    dist = {r: nx.single_source_dijkstra_path_length(g, r, weight="cost") for r in g.nodes}

    tables = {r: {} for r in topo.routers}
    for prefix, owners in adverts.items():
        for r in g.nodes:
            if r in owners:
                continue                      # directly connected, no route needed
            best, hops = None, []
            for n in g.neighbors(r):
                to_owner = min((dist[n].get(o, float("inf")) for o in owners), default=float("inf"))
                total = g[r][n]["cost"] + to_owner
                if total == float("inf"):
                    continue
                if best is None or total < best:
                    best, hops = total, [n]
                elif total == best:
                    hops.append(n)
            if hops:
                tables[r][prefix] = {"metric": int(best), "nexthops": sorted(hops)}
    return tables
