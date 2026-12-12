"""Simulated backend: NetworkX topology + hop-by-hop forwarding + a queueing model.

How a packet moves here (same logic a real router uses):
  1. the source host hands the packet to its default gateway through its switch
  2. every router decrements TTL, checks its firewall, then looks the destination
     up in ITS OWN routing table (connected > static > OSPF) and forwards it
  3. with several equal-cost next hops, a hash of the flow picks one (ECMP)

Because each router decides alone, wrong tables create real loops and black holes.

Link performance uses the M/M/1/K queue (M/M/1 with a finite buffer of K packets):
  rho = offered load / capacity
  queueing delay and loss follow the closed-form M/M/1/K results, so delay bends
  upward as rho -> 1 and loss approaches 1 - 1/rho when the link is overloaded.
"""
from __future__ import annotations

import ipaddress
import random
import zlib
from dataclasses import dataclass, field

from .base import Backend

PKT_BITS = 8000        # mean packet size: 1000 bytes
BUFFER_PKTS = 250      # K: router output buffer (packets)
BASE_LOSS = 0.002      # tiny random loss on every probe (real networks are never perfect)
JITTER = 0.07          # +-7 % RTT measurement noise


def mm1k(load_mbps: float, cap_mbps: float, k: int = BUFFER_PKTS) -> tuple[float, float]:
    """Mean time in system (ms) and blocking probability for an M/M/1/K queue."""
    mu = cap_mbps * 1e6 / PKT_BITS            # packets/s the link can send
    lam = load_mbps * 1e6 / PKT_BITS          # packets/s arriving
    if lam <= 0:
        return 1000.0 / mu, 0.0
    rho = lam / mu
    if abs(rho - 1.0) < 1e-9:
        p_block, n = 1.0 / (k + 1), k / 2.0
    elif rho < 1.0:
        rk = rho ** k
        p_block = (1 - rho) * rk / (1 - rk * rho)
        n = rho / (1 - rho) - (k + 1) * rk * rho / (1 - rk * rho)
    else:                                     # overload: use 1/rho powers to stay numerically stable
        inv = rho ** -k
        p_block = (rho - 1) / (rho - inv)
        n = rho / (1 - rho) + (k + 1) / (1 - inv / rho)
    t = n / (lam * (1 - p_block))
    return max(t, 1.0 / mu) * 1000.0, p_block


@dataclass
class Trace:
    outcome: str = "delivered"   # delivered | ttl_exceeded | net_unreachable | host_unreachable | fw_drop | no_gateway
    at: str = ""                 # device where the packet ended
    hops: list = field(default_factory=list)   # [(device, ip shown)] layer-3 hops
    segs: list = field(default_factory=list)   # [(link_id, from_device)] every link crossed
    path: list = field(default_factory=list)   # every device touched, switches included


class SimBackend(Backend):
    name = "sim"

    def __init__(self, topo=None, seed: int = 0):
        super().__init__(topo, seed)
        self.rng = random.Random(seed)
        self._dirty = True
        self._rib = {}
        self._perf = {}
        self._load = {}
        self._flow_traces = []
        self._fw_probe_hits = {}
        self._fw_flow_hits = {}

    # ---- cache handling ------------------------------------------------
    def _changed(self, what, target=None):
        self._dirty = True
        self._rib = {}
        if what == "all":
            self._fw_probe_hits = {}

    def _routes(self, router):
        if router not in self._rib:
            self._rib[router] = [(ipaddress.ip_network(r["prefix"]), r) for r in self.route_table(router)]
        return self._rib[router]

    def _lookup(self, router, dst_ip):
        """Longest-prefix match; ties go to the lower administrative distance."""
        ip = ipaddress.ip_address(dst_ip)
        best = None
        for net, r in self._routes(router):
            if ip in net and (best is None or net.prefixlen > best[0].prefixlen
                              or (net.prefixlen == best[0].prefixlen and r["ad"] < best[1]["ad"])):
                best = (net, r)
        return best[1] if best else None

    # ---- firewall ------------------------------------------------------
    def _fw_blocks(self, router, proto, src_ip, dst_ip, dport, hits=1):
        for r in self.state.fw[router]:
            if r["proto"] not in ("ip", proto):
                continue
            if r["src"] != "any" and ipaddress.ip_address(src_ip) not in ipaddress.ip_network(r["src"], strict=False):
                continue
            if r["dst"] != "any" and ipaddress.ip_address(dst_ip) not in ipaddress.ip_network(r["dst"], strict=False):
                continue
            if r.get("dport") and r["dport"] != dport:
                continue
            if hits:
                key = (router, r["id"])
                self._fw_probe_hits[key] = self._fw_probe_hits.get(key, 0) + hits
            return r["id"]
        return None

    # ---- forwarding ----------------------------------------------------
    def _trace(self, src, dst_ip, proto="icmp", dport=0, ttl=64, hits=1) -> Trace:
        t = self.topo
        tr = Trace(path=[src])
        src_ip = self.primary_ip(src)
        dst_dev = t.device_by_ip(dst_ip)
        kind = t.devices[src].kind

        if kind in ("host", "server"):
            cidr, lan = t.lan_of(src)
            sw, gw = lan["switch"], lan["router"]
            if not self.link_ok(f"{sw}-{src}"):
                tr.outcome, tr.at = "no_gateway", src
                return tr
            tr.segs.append((f"{sw}-{src}", src))
            tr.path.append(sw)
            gw_ip = t.iface_to(gw, sw).ip
            if ipaddress.ip_address(dst_ip) in ipaddress.ip_network(cidr) and dst_ip != gw_ip:
                # same LAN: switched at layer 2, no router involved
                if dst_dev and dst_dev != src and self.link_ok(f"{sw}-{dst_dev}"):
                    tr.segs.append((f"{sw}-{dst_dev}", sw))
                    tr.path.append(dst_dev)
                    tr.hops.append((dst_dev, dst_ip))
                    tr.at = dst_dev
                else:
                    tr.outcome, tr.at = "host_unreachable", src
                return tr
            if not self.link_ok(f"{gw}-{sw}"):
                tr.outcome, tr.at = "no_gateway", src
                return tr
            tr.segs.append((f"{gw}-{sw}", sw))
            tr.path.append(gw)
            cur, ingress_ip, originated = gw, gw_ip, False
        else:
            cur, ingress_ip, originated = src, src_ip, True

        key = zlib.crc32(f"{src_ip}|{dst_ip}|{proto}|{dport}".encode())
        while True:
            if dst_dev == cur:                       # addressed to this router itself
                tr.hops.append((cur, dst_ip))
                tr.at = cur
                return tr
            # order matches the Linux kernel: route lookup, then TTL, then the FORWARD filter
            route = self._lookup(cur, dst_ip)
            if not originated:
                tr.hops.append((cur, ingress_ip))
            if route is None:
                tr.outcome, tr.at = "net_unreachable", cur
                return tr
            if not originated:
                ttl -= 1
                if ttl <= 0:
                    tr.outcome, tr.at = "ttl_exceeded", cur
                    return tr
                if self._fw_blocks(cur, proto, src_ip, dst_ip, dport, hits):
                    tr.outcome, tr.at = "fw_drop", cur
                    return tr
            originated = False
            if route["code"] == "C":
                iface = next(i for i in t.interfaces[cur] if i.name == route["iface"])
                peer = iface.peer
                if t.devices[peer].kind == "switch":   # destination is on our LAN
                    if (dst_dev and t.devices[dst_dev].kind in ("host", "server")
                            and self.link_ok(f"{peer}-{dst_dev}")):
                        tr.segs += [(iface.link_id, cur), (f"{peer}-{dst_dev}", peer)]
                        tr.path += [peer, dst_dev]
                        tr.hops.append((dst_dev, dst_ip))
                        tr.at = dst_dev
                    else:
                        tr.outcome, tr.at = "host_unreachable", cur
                    return tr
                nxt, link_id = peer, iface.link_id   # point-to-point subnet: the peer router
            else:
                hop = route["nexthops"][key % len(route["nexthops"])]
                nxt = hop["router"]
                link_id = t.link_between(cur, nxt).id
            tr.segs.append((link_id, cur))
            tr.path.append(nxt)
            ingress_ip = t.iface(nxt, link_id).ip
            cur = nxt

    # ---- traffic and link performance ---------------------------------
    def _effective_flows(self):
        per_src = {}
        for f in self.state.flows:
            per_src[f["src"]] = per_src.get(f["src"], 0.0) + f["mbps"]
        out = []
        for f in self.state.flows:
            limit = self.state.rate_limits.get(f["src"])
            scale = min(1.0, limit / per_src[f["src"]]) if limit and per_src[f["src"]] > 0 else 1.0
            out.append((f, f["mbps"] * scale))
        return out

    def _compute(self):
        if not self._dirty:
            return
        t = self.topo
        self._fw_flow_hits = {}
        traces = []
        for f, rate in self._effective_flows():
            if not self.state.node_up[f["src"]]:
                continue
            before = dict(self._fw_probe_hits)
            tr = self._trace(f["src"], self.primary_ip(f["dst"]), f["proto"], f["dport"], hits=int(rate * 100) + 5)
            for k, v in self._fw_probe_hits.items():       # move flow hits out of the probe counter
                if v != before.get(k, 0):
                    self._fw_flow_hits[k] = self._fw_flow_hits.get(k, 0) + v - before.get(k, 0)
            self._fw_probe_hits = before
            # a flow that cannot be delivered backs off (TCP gets no ACKs): keep a 2 % trickle of retries
            traces.append((f, rate, tr))
        delivered = {f["id"] for f, _, tr in traces if tr.outcome == "delivered"}
        traces = [(f, rate * (1.0 if f["id"] in delivered and (not f.get("needs") or f["needs"] in delivered)
                              else 0.02), tr) for f, rate, tr in traces]
        self._flow_traces = traces

        def perf_from(load):
            out = {}
            for lid, l in t.links.items():
                for frm in (l.a, l.b):
                    q_ms, loss = mm1k(load.get((lid, frm), 0.0), l.capacity)
                    out[(lid, frm)] = (l.delay_ms + q_ms, loss)
            return out

        load = {}
        for f, rate, tr in traces:
            for seg in tr.segs:
                load[seg] = load.get(seg, 0.0) + rate
        perf = perf_from(load)
        # second pass: traffic lost at a bottleneck does not load the links after it
        load2 = {}
        for f, rate, tr in traces:
            carried = rate
            for seg in tr.segs:
                load2[seg] = load2.get(seg, 0.0) + carried
                carried *= 1 - perf[seg][1]
        self._load = load2
        self._perf = perf_from(load2)
        self._dirty = False

    def _path_perf(self, segs):
        self._compute()
        delay, ok = 0.0, 1.0
        for seg in segs:
            d, loss = self._perf[seg]
            delay += d
            ok *= 1 - loss
        return delay, 1 - ok

    def link_stats(self):
        self._compute()
        out = {}
        for lid, l in self.topo.links.items():
            la, lb = self._load.get((lid, l.a), 0.0), self._load.get((lid, l.b), 0.0)
            out[lid] = {"load_ab": la, "load_ba": lb, "util_ab": la / l.capacity, "util_ba": lb / l.capacity,
                        "loss_ab": self._perf[(lid, l.a)][1], "loss_ba": self._perf[(lid, l.b)][1]}
        return out

    def _noisy(self, ms):
        return max(0.05, ms * (1 + self.rng.gauss(0, JITTER)))

    # ---- observation hooks --------------------------------------------
    def _icmp_error_returns(self, at, src):
        if at == src:
            return True
        return self._trace(at, self.primary_ip(src), "icmp", hits=0).outcome == "delivered"

    def _ping(self, src, dst_ip, count, size):
        fwd = self._trace(src, dst_ip, "icmp", hits=count)
        marks, rtts, icmp_from = [], [], None
        if fwd.outcome == "delivered":
            rev = self._trace(fwd.at, self.primary_ip(src), "icmp", hits=count)
            if rev.outcome == "delivered":
                delay, loss = self._path_perf(fwd.segs + rev.segs)
                for _ in range(count):
                    if self.rng.random() < loss or self.rng.random() < BASE_LOSS:
                        marks.append(".")
                    else:
                        marks.append("!")
                        rtts.append(self._noisy(delay))
            else:
                marks = ["."] * count
        elif fwd.outcome == "ttl_exceeded":
            ok = self._icmp_error_returns(fwd.at, src)
            marks, icmp_from = (["&"] if ok else ["."]) * count, fwd.at if ok else None
        elif fwd.outcome in ("net_unreachable", "host_unreachable", "no_gateway"):
            ok = self._icmp_error_returns(fwd.at, src)
            marks, icmp_from = (["U"] if ok else ["."]) * count, fwd.at if ok else None
        else:                                     # silently dropped by a filter
            marks = ["."] * count
        got = len(rtts)
        return {"marks": marks, "received": got, "loss_pct": 100.0 * (count - got) / count,
                "rtt_min": min(rtts) if rtts else None, "rtt_avg": sum(rtts) / got if rtts else None,
                "rtt_max": max(rtts) if rtts else None, "icmp_from": icmp_from,
                "path": fwd.path, "outcome": fwd.outcome}

    def _traceroute(self, src, dst_ip, max_hops):
        hops, reached, stars, path = [], False, 0, [src]
        for ttl in range(1, max_hops + 1):
            tr = self._trace(src, dst_ip, "udp", 33434, ttl=ttl, hits=1)
            path = tr.path
            delay, loss = self._path_perf(tr.segs)
            lost = self.rng.random() < loss
            star = {"ttl": ttl, "ip": None, "rtt_ms": None, "flag": ""}
            if tr.outcome in ("fw_drop", "no_gateway") or lost:
                hops.append(star)
                stars += 1
                if stars >= 3 or tr.outcome == "no_gateway":
                    break
                continue
            stars = 0
            if not self._icmp_error_returns(tr.at, src):
                hops.append(star)
                stars += 1
                continue
            ip = tr.hops[-1][1] if tr.hops else self.primary_ip(tr.at)
            flag = {"net_unreachable": "!N", "host_unreachable": "!H"}.get(tr.outcome, "")
            hops.append({"ttl": ttl, "ip": ip, "rtt_ms": self._noisy(2 * delay), "flag": flag})
            if tr.outcome == "delivered":
                reached = True
                break
            if flag:
                break
        return {"hops": hops, "reached": reached, "path": path}

    def _dns(self, src, name, server):
        sip = self.primary_ip(server)
        fwd = self._trace(src, sip, "udp", 53, hits=2)
        out = {"status": "TIMEOUT", "answer": None, "time_ms": None, "path": fwd.path}
        if fwd.outcome != "delivered":
            return out
        rev = self._trace(server, self.primary_ip(src), "udp", 0, hits=2)
        if rev.outcome != "delivered":
            return out
        delay, loss = self._path_perf(fwd.segs + rev.segs)
        svc = self.state.services[server]
        if not svc["running"]:
            return {**out, "status": "REFUSED", "time_ms": self._noisy(delay)}
        if self.rng.random() < loss ** 2:             # both tries lost
            return out
        ans = svc["records"].get(name)
        return {"status": "NOERROR" if ans else "NXDOMAIN", "answer": ans,
                "time_ms": self._noisy(delay) + 1.0, "path": fwd.path}

    def _http(self, src, dst_ip):
        fwd = self._trace(src, dst_ip, "tcp", 80, hits=3)
        out = {"status": None, "time_ms": None, "path": fwd.path}
        if fwd.outcome in ("net_unreachable", "no_gateway") or (fwd.outcome == "host_unreachable" and fwd.at == src):
            return {**out, "error": "unreachable"}        # an ICMP error comes back at once
        if fwd.outcome != "delivered":                    # filtered, looping, or a far router still waiting for ARP
            return {**out, "error": "timeout"}
        rev = self._trace(fwd.at, self.primary_ip(src), "tcp", 0, hits=3)
        if rev.outcome != "delivered":
            return {**out, "error": "timeout"}
        svc = self.state.services.get(fwd.at)
        if not svc or svc["kind"] != "web" or not svc["running"]:
            return {**out, "error": "refused"}
        delay, loss = self._path_perf(fwd.segs + rev.segs)
        if self.rng.random() < loss ** 3:             # three SYN attempts all lost
            return {**out, "error": "timeout"}
        ms = self._noisy(3 * delay) * (1 + 8 * loss) + 2.0
        return {**out, "status": 200 if svc.get("mode", "ok") == "ok" else 503, "time_ms": ms, "error": None}

    def _iface_stats(self, router):
        self._compute()
        out = {}
        for i in self.topo.interfaces[router]:
            tx = self._load.get((i.link_id, router), 0.0)
            rx = self._load.get((i.link_id, i.peer), 0.0)
            loss = self._perf[(i.link_id, router)][1]
            out[i.name] = {"tx_mbps": min(tx, i.bandwidth), "rx_mbps": min(rx, i.bandwidth),
                           "out_drops": int(loss * tx * 1e6 / PKT_BITS * 60)}   # per minute
        return out

    def _fw_hits(self, router):
        self._compute()
        out = {}
        for r in self.state.fw[router]:
            k = (router, r["id"])
            out[r["id"]] = self._fw_probe_hits.get(k, 0) + self._fw_flow_hits.get(k, 0)
        return out

    def _top_talkers(self, router):
        self._compute()
        rows = []
        for f, rate, tr in self._flow_traces:
            if router in tr.path and rate >= 0.5:
                rows.append({"src": f["src"], "dst": f["dst"], "src_ip": self.primary_ip(f["src"]),
                             "dst_ip": self.primary_ip(f["dst"]), "proto": f["proto"], "dport": f["dport"],
                             "mbps": rate})
        return sorted(rows, key=lambda r: -r["mbps"])

    def flow_path(self, src, dst, proto="tcp", dport=80):
        """Used by the fault injector to find which links a flow would cross."""
        return self._trace(src, self.primary_ip(dst), proto, dport, hits=0)
