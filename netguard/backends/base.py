"""The Backend API: the contract between NetGuard and a network.

Everything above this file (agent, baseline, safety layer, web UI, evaluation)
talks only to this interface. Two implementations exist:
  * SimBackend  (sim.py):  NetworkX + queueing model, runs anywhere
  * RealBackend (real.py): Linux network namespaces, real kernel packets

Observation tools are read-only. Action tools change configuration and are only
ever called through the safety layer (agent/safety.py).
"""
from __future__ import annotations

import ipaddress
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from ..core import render
from ..core.controller import compute_routes
from ..core.state import NetState
from ..core.topology import DNS_NAME, Topology, build_topology

OBSERVATION_TOOLS = ("ping", "traceroute", "dns_lookup", "http_get", "show_ip_route",
                     "show_interfaces", "show_firewall", "show_top_talkers")
ACTION_TOOLS = ("reroute", "remove_static_route", "restart_service", "set_dns_server",
                "remove_firewall_rule", "rate_limit")


@dataclass
class ToolResult:
    text: str                       # IOS-style console output (what the agent reads)
    data: dict = field(default_factory=dict)   # structured form (baseline / evaluation / UI)
    ok: bool = True                 # False = the call itself was invalid


def _is_ip(s: str) -> bool:
    try:
        ipaddress.ip_address(s)
        return True
    except ValueError:
        return False


class Backend(ABC):
    name = "base"

    def __init__(self, topo: Topology | None = None, seed: int = 0):
        self.topo = topo or build_topology()
        self.state = NetState.initial(self.topo)
        self.seed = seed
        self.lock = threading.RLock()
        self._next_rule_id = 20

    # ------------------------------------------------------------------
    # hooks implemented by each backend
    # ------------------------------------------------------------------
    @abstractmethod
    def _ping(self, src, dst_ip, count, size) -> dict: ...
    @abstractmethod
    def _traceroute(self, src, dst_ip, max_hops) -> dict: ...
    @abstractmethod
    def _dns(self, src, name, server) -> dict: ...
    @abstractmethod
    def _http(self, src, dst_ip) -> dict: ...
    @abstractmethod
    def _iface_stats(self, router) -> dict: ...      # {ifname: {tx_mbps, rx_mbps, out_drops}}
    @abstractmethod
    def _fw_hits(self, router) -> dict: ...          # {rule_id: hits}
    @abstractmethod
    def _top_talkers(self, router) -> list: ...
    @abstractmethod
    def link_stats(self) -> dict: ...                # {link_id: {load_ab, load_ba, util_ab, util_ba, loss_ab, loss_ba}}

    def _changed(self, what: str, target: str | None = None) -> None:
        """Called after any state change so a backend can push it to its network."""

    def close(self) -> None:
        pass

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _bad(self, msg: str) -> ToolResult:
        return ToolResult(f"% Invalid input: {msg}", {"error": "invalid", "message": msg}, ok=False)

    def _check_source(self, src):
        if src not in self.topo.devices or self.topo.devices[src].kind == "switch":
            return f"'{src}' is not a host, server or router. Valid sources: " + ", ".join(
                self.topo.end_hosts + self.topo.routers)
        return None

    def _check_router(self, r):
        if r not in self.topo.routers:
            return f"'{r}' is not a router. Routers: " + ", ".join(self.topo.routers)
        return None

    def link_ok(self, link_id: str) -> bool:
        l = self.topo.links[link_id]
        s = self.state
        return s.link_up[link_id] and s.node_up[l.a] and s.node_up[l.b]

    def primary_ip(self, dev: str) -> str:
        return self.topo.devices[dev].ip

    def _resolve_target(self, src: str, target: str):
        """device name | IP | DNS name  ->  (ip, error)"""
        if target in self.topo.devices and self.topo.devices[target].ip:
            return self.topo.devices[target].ip, None
        if _is_ip(target):
            return target, None
        if not self.state.node_up[src]:
            return None, "source_down"
        d = self._dns(src, target, self.state.resolver)
        if d["status"] == "NOERROR":
            return d["answer"], None
        return None, "unknown_host"

    def name_of_ip(self, ip: str) -> str:
        return self.topo.device_by_ip(ip) or ""

    # ------------------------------------------------------------------
    # observation tools (read-only)
    # ------------------------------------------------------------------
    def ping(self, src: str, dst: str, count: int = 5, size: int = 100) -> ToolResult:
        with self.lock:
            err = self._check_source(src)
            if err:
                return self._bad(err)
            count = max(1, min(int(count), 10))
            size = max(28, min(int(size), 1500))
            base = {"tool": "ping", "src": src, "target": dst, "sent": count, "size": size}
            if not self.state.node_up[src]:
                d = {**base, "error": "source_down", "loss_pct": 100.0, "received": 0}
                return ToolResult(render.ping(d), d)
            ip, e = self._resolve_target(src, dst)
            if e:
                d = {**base, "error": e, "loss_pct": 100.0, "received": 0}
                return ToolResult(render.ping(d), d)
            d = {**base, "dst_ip": ip, "error": None, **self._ping(src, ip, count, size)}
            return ToolResult(render.ping(d), d)

    def traceroute(self, src: str, dst: str, max_hops: int = 12) -> ToolResult:
        with self.lock:
            err = self._check_source(src)
            if err:
                return self._bad(err)
            max_hops = max(1, min(int(max_hops), 16))
            base = {"tool": "traceroute", "src": src, "target": dst, "max_hops": max_hops}
            if not self.state.node_up[src]:
                d = {**base, "error": "source_down", "reached": False, "hops": []}
                return ToolResult(render.traceroute(d), d)
            ip, e = self._resolve_target(src, dst)
            if e:
                d = {**base, "error": e, "reached": False, "hops": []}
                return ToolResult(render.traceroute(d), d)
            d = {**base, "dst_ip": ip, "error": None, **self._traceroute(src, ip, max_hops)}
            for h in d["hops"]:
                if h["ip"]:
                    h["name"] = self.name_of_ip(h["ip"])
            return ToolResult(render.traceroute(d), d)

    def dns_lookup(self, src: str, name: str = DNS_NAME, server: str | None = None) -> ToolResult:
        with self.lock:
            err = self._check_source(src)
            if err:
                return self._bad(err)
            server = server or self.state.resolver
            if server in ("192.168.100.53", "192.168.100.54"):
                server = self.name_of_ip(server)
            if server not in ("DNS1", "DNS2"):
                return self._bad("server must be DNS1 or DNS2 (or omitted to use the clients' configured resolver)")
            base = {"tool": "dns_lookup", "src": src, "name": name, "server": server,
                    "server_ip": self.primary_ip(server), "configured_resolver": self.state.resolver}
            if not self.state.node_up[src]:
                d = {**base, "error": "source_down", "status": "TIMEOUT", "answer": None}
                return ToolResult(render.dns(d), d)
            d = {**base, "error": None, **self._dns(src, name, server)}
            return ToolResult(render.dns(d), d)

    def http_get(self, src: str, target: str = DNS_NAME) -> ToolResult:
        with self.lock:
            err = self._check_source(src)
            if err:
                return self._bad(err)
            target = target.replace("http://", "").strip("/")
            base = {"tool": "http_get", "src": src, "target": target, "status": None, "time_ms": None}
            if not self.state.node_up[src]:
                d = {**base, "error": "source_down"}
                return ToolResult(render.http(d), d)
            ip, e = self._resolve_target(src, target)
            if e:
                d = {**base, "error": "dns_failure"}
                return ToolResult(render.http(d), d)
            d = {**base, "dst_ip": ip, "error": None, **self._http(src, ip)}
            return ToolResult(render.http(d), d)

    def route_table(self, router: str) -> list:
        """The RIB a router would show: connected, then static (AD 1), then OSPF (AD 110)."""
        s, t = self.state, self.topo
        routes = []
        for i in t.interfaces[router]:
            if self.link_ok(i.link_id):
                routes.append({"code": "C", "prefix": i.subnet, "iface": i.name, "ad": 0, "metric": 0})
        routes.append({"code": "C", "prefix": t.devices[router].ip + "/32", "iface": "Loopback0", "ad": 0, "metric": 0})
        connected = {r["prefix"] for r in routes}

        def nh(peer):
            link = t.link_between(router, peer)
            mine = t.iface(router, link.id)
            theirs = t.iface(peer, link.id)
            return {"router": peer, "ip": theirs.ip, "iface": mine.name, "link_ok": self.link_ok(link.id)}

        seen = set()
        for prefix, peer in s.statics[router].items():
            if prefix in connected:
                continue
            hop = nh(peer)
            if hop["link_ok"]:
                routes.append({"code": "S", "prefix": prefix, "ad": 1, "metric": 0, "nexthops": [hop]})
                seen.add(prefix)
        for prefix, entry in s.ospf[router].items():
            if prefix in connected or prefix in seen:
                continue
            hops = [h for h in (nh(p) for p in entry["nexthops"]) if h["link_ok"]]
            if hops:
                routes.append({"code": "O", "prefix": prefix, "ad": 110, "metric": entry["metric"], "nexthops": hops})
        order = {"C": 0, "S": 1, "O": 2}
        routes.sort(key=lambda r: (order[r["code"]], ipaddress.ip_network(r["prefix"])))
        return routes

    def show_ip_route(self, router: str) -> ToolResult:
        with self.lock:
            err = self._check_router(router)
            if err:
                return self._bad(err)
            if not self.state.node_up[router]:
                d = {"tool": "show_ip_route", "router": router, "error": "unreachable"}
                return ToolResult(render.ip_route(d), d)
            d = {"tool": "show_ip_route", "router": router, "routes": self.route_table(router)}
            return ToolResult(render.ip_route(d), d)

    def show_interfaces(self, router: str) -> ToolResult:
        with self.lock:
            err = self._check_router(router)
            if err:
                return self._bad(err)
            if not self.state.node_up[router]:
                d = {"tool": "show_interfaces", "router": router, "error": "unreachable"}
                return ToolResult(render.interfaces(d), d)
            stats = self._iface_stats(router)
            out = []
            for i in self.topo.interfaces[router]:
                up = self.link_ok(i.link_id)
                st = stats.get(i.name, {})
                tx = st.get("tx_mbps", 0.0) if up else 0.0
                out.append({"name": i.name, "ip": i.ip, "peer": i.peer, "link": i.link_id,
                            "status": "up" if up else "down", "protocol": "up" if up else "down",
                            "bw": i.bandwidth, "tx_mbps": tx, "rx_mbps": st.get("rx_mbps", 0.0) if up else 0.0,
                            "tx_load_pct": 100.0 * tx / i.bandwidth, "out_drops": st.get("out_drops", 0)})
            d = {"tool": "show_interfaces", "router": router, "interfaces": out}
            return ToolResult(render.interfaces(d), d)

    def show_firewall(self, router: str) -> ToolResult:
        with self.lock:
            err = self._check_router(router)
            if err:
                return self._bad(err)
            if not self.state.node_up[router]:
                d = {"tool": "show_firewall", "router": router, "error": "unreachable"}
                return ToolResult(render.firewall(d), d)
            hits = self._fw_hits(router)
            rules = [{**r, "hits": hits.get(r["id"], 0)} for r in self.state.fw[router]]
            d = {"tool": "show_firewall", "router": router, "rules": rules}
            return ToolResult(render.firewall(d), d)

    def show_top_talkers(self, router: str) -> ToolResult:
        with self.lock:
            err = self._check_router(router)
            if err:
                return self._bad(err)
            if not self.state.node_up[router]:
                d = {"tool": "show_top_talkers", "router": router, "error": "unreachable"}
                return ToolResult(render.top_talkers(d), d)
            d = {"tool": "show_top_talkers", "router": router, "flows": self._top_talkers(router)[:6]}
            return ToolResult(render.top_talkers(d), d)

    # ------------------------------------------------------------------
    # action tools (configuration changes; go through agent/safety.py)
    # ------------------------------------------------------------------
    def reroute(self) -> ToolResult:
        """Controller re-discovers which links/routers are alive and reinstalls OSPF routes."""
        with self.lock:
            s = self.state
            old = s.ospf
            s.ospf = compute_routes(self.topo, s.link_up, s.node_up)
            changed = sum(1 for r in self.topo.routers for p in set(old[r]) | set(s.ospf[r])
                          if old[r].get(p) != s.ospf[r].get(p))
            down_links = [lid for lid in self.topo.links if not self.link_ok(lid) and self.topo.links[lid].kind == "core"]
            down_nodes = [r for r in self.topo.routers if not s.node_up[r]]
            self._changed("routes")
            text = (f"controller# reroute\nTopology re-discovered. Down routers: {down_nodes or 'none'}; "
                    f"down core links: {down_links or 'none'}.\nDijkstra recomputed; {changed} route entries changed "
                    f"and installed on live routers.")
            return ToolResult(text, {"tool": "reroute", "changed": changed, "down_links": down_links, "down_nodes": down_nodes})

    def remove_static_route(self, router: str, prefix: str) -> ToolResult:
        with self.lock:
            err = self._check_router(router)
            if err:
                return self._bad(err)
            if not self.state.node_up[router]:
                return self._bad(f"{router} is unreachable")
            if prefix not in self.state.statics[router]:
                return self._bad(f"{router} has no static route for {prefix}. Statics: {list(self.state.statics[router]) or 'none'}")
            via = self.state.statics[router].pop(prefix)
            self._changed("routes", router)
            return ToolResult(f"{router}(config)# no ip route {prefix} (was via {via})\nStatic route removed; "
                              f"the OSPF route for {prefix} is active again.",
                              {"tool": "remove_static_route", "router": router, "prefix": prefix})

    def restart_service(self, device: str, service: str) -> ToolResult:
        with self.lock:
            svc = self.state.services.get(device)
            if not svc or svc["kind"] != service:
                return self._bad("valid (device, service) pairs: (DNS1, dns), (DNS2, dns), (WEB, web)")
            if not self.state.node_up[device]:
                return self._bad(f"{device} is unreachable; cannot restart {service}")
            svc["running"] = True
            if service == "web":
                svc["mode"] = "ok"
            self._changed("services", device)
            return ToolResult(f"{device}# systemctl restart {service}\n{service} service restarted on {device} "
                              f"(configuration files unchanged).",
                              {"tool": "restart_service", "device": device, "service": service})

    def set_dns_server(self, server: str) -> ToolResult:
        with self.lock:
            if server not in ("DNS1", "DNS2"):
                return self._bad("server must be DNS1 or DNS2")
            old = self.state.resolver
            self.state.resolver = server
            self._changed("resolver")
            return ToolResult(f"dhcp# set option domain-name-servers {self.primary_ip(server)}\nClients on all LANs now "
                              f"resolve through {server} (was {old}).",
                              {"tool": "set_dns_server", "server": server, "previous": old})

    def remove_firewall_rule(self, router: str, rule_id: int) -> ToolResult:
        with self.lock:
            err = self._check_router(router)
            if err:
                return self._bad(err)
            if not self.state.node_up[router]:
                return self._bad(f"{router} is unreachable")
            rules = self.state.fw[router]
            match = [r for r in rules if r["id"] == int(rule_id)]
            if not match:
                return self._bad(f"{router} has no rule {rule_id}. Rules: {[r['id'] for r in rules] or 'none'}")
            rules.remove(match[0])
            self._changed("fw", router)
            return ToolResult(f"{router}(config-ext-nacl)# no {rule_id}\nRemoved: {render.rule_text(match[0])}",
                              {"tool": "remove_firewall_rule", "router": router, "rule_id": int(rule_id)})

    def rate_limit(self, host: str, mbps: float) -> ToolResult:
        with self.lock:
            if host not in self.topo.end_hosts:
                return self._bad("host must be one of " + ", ".join(self.topo.end_hosts))
            mbps = float(mbps)
            sw = self.topo.switch_of(host)
            if mbps <= 0:
                self.state.rate_limits.pop(host, None)
                msg = f"{sw}(config-if)# no rate-limit\nRate limit removed from the port of {host}."
            else:
                self.state.rate_limits[host] = mbps
                msg = (f"{sw}(config-if)# rate-limit input {mbps:g} mbps\nTraffic entering the network from {host} "
                       f"is now policed to {mbps:g} Mbps.")
            self._changed("rate_limits", host)
            return ToolResult(msg, {"tool": "rate_limit", "host": host, "mbps": mbps})

    # ------------------------------------------------------------------
    # fault / repair primitives (used by the fault injector and the UI, never by the agent)
    # ------------------------------------------------------------------
    def set_link(self, link_id: str, up: bool) -> None:
        with self.lock:
            self.state.link_up[link_id] = up
            self._changed("links", link_id)

    def set_node(self, dev: str, up: bool) -> None:
        with self.lock:
            self.state.node_up[dev] = up
            self._changed("nodes", dev)

    def add_static_route(self, router: str, prefix: str, via: str) -> None:
        with self.lock:
            self.state.statics[router][prefix] = via
            self._changed("routes", router)

    def add_firewall_rule(self, router: str, proto: str, src: str, dst: str, dport: int | None) -> int:
        with self.lock:
            rid = self._next_rule_id
            self._next_rule_id += 10
            self.state.fw[router].append({"id": rid, "action": "deny", "proto": proto, "src": src,
                                          "dst": dst, "dport": dport, "tag": "fault"})
            self._changed("fw", router)
            return rid

    def set_service(self, device: str, **kw) -> None:
        with self.lock:
            self.state.services[device].update(kw)
            self._changed("services", device)

    def add_flow(self, flow: dict) -> None:
        with self.lock:
            self.state.flows.append(flow)
            self._changed("flows")

    def set_flows(self, flows: list) -> None:
        with self.lock:
            self.state.flows = list(flows)
            self._changed("flows")

    def reset(self) -> None:
        """Back to the healthy golden configuration (keeps the same backend)."""
        with self.lock:
            self.state = NetState.initial(self.topo)
            self._next_rule_id = 20
            self._changed("all")

    # ------------------------------------------------------------------
    # rollback support and health
    # ------------------------------------------------------------------
    def snapshot(self) -> dict:
        with self.lock:
            return self.state.config_snapshot()

    def restore(self, snap: dict) -> None:
        with self.lock:
            self.state.config_restore(snap)
            self._changed("all_config")

    def health(self, pings: int = 4) -> dict:
        """Service-level health seen by every user PC: can it ping, resolve and browse?"""
        with self.lock:
            users = self.topo.users
            checks, losses, rtts, detail = [], [], [], {}
            for h in users:
                p = self.ping(h, "WEB", count=pings).data
                d = self.dns_lookup(h).data
                w = self.http_get(h).data
                ping_ok = p.get("loss_pct", 100) <= 50
                dns_ok = d.get("status") == "NOERROR" and d.get("answer") == self.primary_ip("WEB")
                http_ok = w.get("status") == 200
                checks += [ping_ok, dns_ok, http_ok]
                losses.append(p.get("loss_pct", 100.0))
                if p.get("received"):
                    rtts.append(p["rtt_avg"])
                detail[h] = {"ping": ping_ok, "dns": dns_ok, "http": http_ok,
                             "loss_pct": p.get("loss_pct", 100.0), "rtt_ms": p.get("rtt_avg")}
            return {"availability": sum(checks) / len(checks),
                    "loss_pct": sum(losses) / len(losses),
                    "rtt_ms": (sum(rtts) / len(rtts)) if rtts else None,
                    "hosts": detail}

    # ------------------------------------------------------------------
    # state for the web UI
    # ------------------------------------------------------------------
    def ui_state(self) -> dict:
        with self.lock:
            s, t = self.state, self.topo
            stats = self.link_stats()
            links = {}
            for lid, l in t.links.items():
                st = stats.get(lid, {})
                links[lid] = {"up": s.link_up[lid], "ok": self.link_ok(lid), "cap": l.capacity,
                              "util_ab": st.get("util_ab", 0.0), "util_ba": st.get("util_ba", 0.0),
                              "load_ab": st.get("load_ab", 0.0), "load_ba": st.get("load_ba", 0.0),
                              "loss": max(st.get("loss_ab", 0.0), st.get("loss_ba", 0.0))}
            nodes = {}
            for name in t.devices:
                n = {"up": s.node_up[name]}
                if name in s.services:
                    svc = s.services[name]
                    n["service"] = {"kind": svc["kind"], "running": svc["running"], "mode": svc.get("mode", "ok"),
                                    "wrong_record": svc["kind"] == "dns" and svc["records"].get(DNS_NAME) != "192.168.100.10"}
                if name in s.fw:
                    n["fw_rules"] = [{"id": r["id"], "text": render.rule_text(r), "tag": r["tag"]} for r in s.fw[name]]
                    n["statics"] = dict(s.statics[name])
                if name in s.rate_limits:
                    n["rate_limit"] = s.rate_limits[name]
                nodes[name] = n
            return {"backend": self.name, "nodes": nodes, "links": links, "resolver": s.resolver,
                    "flows": [{k: f[k] for k in ("id", "src", "dst", "mbps", "label", "kind")} for f in s.flows]}
