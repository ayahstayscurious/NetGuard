"""Fault catalogue, scenario builder and the 50-scenario evaluation suite.

Seven fault types, each with a mild and a severe variant:

  link_failure     mild: a core link dies (a redundant path exists)   severe: a LAN uplink dies (LAN isolated)
  node_failure     mild: transit router R2 dies                       severe: an edge router dies (its LAN isolated)
  congestion       mild: bottleneck at rho ~ 1.05-1.2                 severe: rho ~ 1.6-2.2
  dns_failure      mild: DNS1 serves a wrong record                   severe: DNS1 service is down
  web_server_down  mild: web app answers HTTP 503                     severe: nothing listens on tcp/80
  firewall_block   mild: one LAN is filtered                          severe: everyone is filtered
  routing_loop     mild: loop for a user-LAN prefix                   severe: loop for the Data Center prefix
"""
from __future__ import annotations

import random
from dataclasses import asdict, dataclass, field

from ..core.topology import DNS_NAME
from .traffic import campus_flows

FAULT_TYPES = ["link_failure", "node_failure", "congestion", "dns_failure",
               "web_server_down", "firewall_block", "routing_loop"]
WRONG_IP = "192.168.100.99"


@dataclass
class Fault:
    type: str
    severity: str
    location: str                       # canonical answer, e.g. "R2-R4", "DNS1", "R4"
    accept: list = field(default_factory=list)   # every location that counts as correct
    params: dict = field(default_factory=dict)
    description: str = ""
    fix: list = field(default_factory=list)      # ideal recovery actions [{action, args}]
    recoverable: bool = True            # False = needs a technician on site (agent should escalate)

    def to_dict(self):
        return asdict(self)


@dataclass
class Scenario:
    id: str
    kind: str                           # single | compound | healthy
    seed: int
    hour: int
    faults: list = field(default_factory=list)

    def to_dict(self):
        return {"id": self.id, "kind": self.kind, "seed": self.seed, "hour": self.hour,
                "faults": [f.to_dict() for f in self.faults]}

    @classmethod
    def from_dict(cls, d):
        return cls(d["id"], d["kind"], d["seed"], d["hour"], [Fault(**f) for f in d["faults"]])


class FaultError(ValueError):
    pass


# ----------------------------------------------------------------------
# choosing a concrete fault
# ----------------------------------------------------------------------
def _prefix_of_router(topo, router):
    for cidr, lan in topo.lans.items():
        if lan["router"] == router:
            return cidr
    return None


def make_fault(b, ftype: str, severity: str | None = None, rng: random.Random | None = None,
               target: str | None = None, **opts) -> Fault:
    """Pick the concrete parameters of a fault (does not apply it yet)."""
    rng = rng or random.Random()
    t = b.topo
    sev = severity or rng.choice(["mild", "severe"])

    if ftype == "link_failure":
        if target:
            lid = t.canonical_link_id(target)
            if not lid:
                raise FaultError(f"no such link: {target}")
            sev = "mild" if t.links[lid].kind == "core" else "severe"
        else:
            pool = [l.id for l in t.core_links()] if sev == "mild" else ["R1-SW1", "R3-SW2", "R4-SW3"]
            lid = rng.choice(pool)
        core = t.links[lid].kind == "core"
        return Fault("link_failure", sev, lid, [lid], {"link": lid},
                     f"Link {lid} is physically down (cable cut)."
                     + (" A redundant path exists; routes must be recomputed." if core else " No alternative path: needs a technician."),
                     [{"action": "reroute", "args": {}}] if core else [], recoverable=core)

    if ftype == "node_failure":
        dev = target or ("R2" if sev == "mild" else rng.choice(["R1", "R3", "R4"]))
        if dev not in t.devices:
            raise FaultError(f"no such device: {dev}")
        sev = "mild" if dev == "R2" else "severe"
        is_router = dev in t.routers
        return Fault("node_failure", sev, dev, [dev], {"device": dev},
                     f"{dev} has lost power and is completely down."
                     + (" Transit traffic can use other routers after a reroute." if dev == "R2" else " Devices behind it are isolated until it is repaired."),
                     [{"action": "reroute", "args": {}}] if is_router else [], recoverable=(dev == "R2"))

    if ftype == "congestion":
        rho = opts.get("rho") or (rng.uniform(1.05, 1.2) if sev == "mild" else rng.uniform(1.6, 2.2))
        pairs = [(h, "WEB") for h in t.users] + [("WEB", h) for h in t.users] + [("H1", "H3"), ("H3", "H1"), ("H2", "H4"), ("H4", "H2")]
        rng.shuffle(pairs)
        want_link = t.canonical_link_id(target) if target and "-" in target else None
        if target and not want_link:
            if target not in t.end_hosts:
                raise FaultError("congestion target must be a core link or an end host")
            pairs = [p for p in pairs if p[0] == target] or [(target, "WEB" if target != "WEB" else "H1")]
        stats = b.link_stats()
        for src, dst in pairs:
            tr = b.flow_path(src, dst, "udp", 5001)
            if tr.outcome != "delivered":
                continue
            cores = [(lid, frm) for lid, frm in tr.segs if t.links[lid].kind == "core"]
            if not cores or (want_link and want_link not in [c[0] for c in cores]):
                continue
            lid, frm = min(cores, key=lambda c: t.links[c[0]].capacity)
            cap = t.links[lid].capacity
            cur = stats[lid]["load_ab" if frm == t.links[lid].a else "load_ba"]
            rate = round(max(rho * cap - cur, 0.3 * cap), 1)
            limit = max(5.0, round(0.25 * cap))
            return Fault("congestion", sev, lid, sorted({c[0] for c in cores}),
                         {"src": src, "dst": dst, "mbps": rate, "rho": round(rho, 2), "bottleneck": lid},
                         f"{src} is sending an unthrottled {rate:g} Mbps UDP stream to {dst}; link {lid} is overloaded (rho = {rho:.2f}).",
                         [{"action": "rate_limit", "args": {"host": src, "mbps": limit}}])
        raise FaultError("no deliverable flow crosses that link under the current routing")

    if ftype == "dns_failure":
        dev = target or "DNS1"
        if dev not in ("DNS1", "DNS2"):
            raise FaultError("dns_failure target must be DNS1 or DNS2")
        other = "DNS2" if dev == "DNS1" else "DNS1"
        if sev == "mild":
            return Fault("dns_failure", sev, dev, [dev], {"device": dev, "mode": "wrong_record"},
                         f"{dev} answers {DNS_NAME} with the wrong address {WRONG_IP} (bad zone edit).",
                         [{"action": "set_dns_server", "args": {"server": other}}])
        return Fault("dns_failure", sev, dev, [dev], {"device": dev, "mode": "down"},
                     f"The DNS service on {dev} has crashed (udp/53 closed).",
                     [{"action": "restart_service", "args": {"device": dev, "service": "dns"}}])

    if ftype == "web_server_down":
        mode = "503" if sev == "mild" else "down"
        return Fault("web_server_down", sev, "WEB", ["WEB"], {"mode": mode},
                     "The web application on WEB is hung and answers HTTP 503." if mode == "503"
                     else "The web service on WEB has stopped (nothing listens on tcp/80).",
                     [{"action": "restart_service", "args": {"device": "WEB", "service": "web"}}])

    if ftype == "firewall_block":
        port = opts.get("port") or rng.choice(["http", "dns"])
        if sev == "mild":
            lan_router = rng.choice(["R1", "R3"])
            src = _prefix_of_router(t, lan_router)
            dev = target or rng.choice([lan_router, "R4"])
        else:
            src, dev = "any", target or "R4"
        if dev not in t.routers:
            raise FaultError("firewall_block target must be a router")
        if dev in ("R1", "R3") and sev == "mild":
            src = _prefix_of_router(t, dev)
        proto, dport, dst = ("tcp", 80, "192.168.100.10") if port == "http" else ("udp", 53, "192.168.100.0/24")
        return Fault("firewall_block", sev, dev, [dev],
                     {"device": dev, "proto": proto, "dport": dport, "src": src, "dst": dst},
                     f"A wrong ACL entry on {dev} silently drops {proto}/{dport} from {src} to {dst}.",
                     [{"action": "remove_firewall_rule", "args": {"router": dev, "rule_id": None}}])

    if ftype == "routing_loop":
        dc, eng, lib = "192.168.100.0/24", "192.168.10.0/24", "192.168.20.0/24"
        options = {dc: [("R1", "R2"), ("R1", "R3"), ("R2", "R3")],
                   eng: [("R2", "R3"), ("R2", "R4"), ("R3", "R4")],
                   lib: [("R1", "R2"), ("R2", "R4")]}
        if target:
            lid = t.canonical_link_id(target)
            if not lid or t.links[lid].kind != "core":
                raise FaultError("routing_loop target must be a router-to-router link")
            pair = (t.links[lid].a, t.links[lid].b)
            prefixes = [p for p, pairs in options.items() if pair in pairs]
            if sev == "severe" and dc in prefixes:
                prefix = dc
            else:
                prefix = rng.choice([p for p in prefixes if p != dc] or prefixes)
        else:
            prefix = dc if sev == "severe" else rng.choice([eng, lib])
            pair = rng.choice(options[prefix])
        sev = "severe" if prefix == dc else "mild"
        a, bb = pair
        lid = t.link_between(a, bb).id
        return Fault("routing_loop", sev, lid, [lid], {"a": a, "b": bb, "prefix": prefix},
                     f"Wrong static routes: {a} sends {prefix} to {bb} and {bb} sends it back to {a}. Packets circle until TTL expires.",
                     [{"action": "remove_static_route", "args": {"router": a, "prefix": prefix}},
                      {"action": "remove_static_route", "args": {"router": bb, "prefix": prefix}}])

    raise FaultError(f"unknown fault type {ftype}")


# ----------------------------------------------------------------------
# applying faults
# ----------------------------------------------------------------------
def apply_fault(b, f: Fault) -> None:
    p = f.params
    if f.type == "link_failure":
        b.set_link(p["link"], False)
    elif f.type == "node_failure":
        b.set_node(p["device"], False)
    elif f.type == "congestion":
        b.add_flow({"id": f"elephant-{p['src']}-{p['dst']}", "src": p["src"], "dst": p["dst"], "mbps": p["mbps"],
                    "proto": "udp", "dport": 5001, "label": "unthrottled UDP stream", "kind": "fault", "needs": None})
    elif f.type == "dns_failure":
        if p["mode"] == "down":
            b.set_service(p["device"], running=False)
        else:
            b.set_service(p["device"], records={DNS_NAME: WRONG_IP})
    elif f.type == "web_server_down":
        if p["mode"] == "down":
            b.set_service("WEB", running=False)
        else:
            b.set_service("WEB", mode="503")
    elif f.type == "firewall_block":
        rid = b.add_firewall_rule(p["device"], p["proto"], p["src"], p["dst"], p["dport"])
        p["rule_id"] = rid
        f.fix[0]["args"]["rule_id"] = rid
    elif f.type == "routing_loop":
        b.add_static_route(p["a"], p["prefix"], p["b"])
        b.add_static_route(p["b"], p["prefix"], p["a"])
    else:
        raise FaultError(f.type)


def apply_scenario(b, sc: Scenario) -> None:
    """Re-create a stored scenario exactly (used for replays and for the real backend)."""
    b.reset()
    b.set_flows(campus_flows(random.Random(sc.seed)))   # same seed -> same flows
    for f in sc.faults:
        apply_fault(b, f)


# combinations where two faults do not hide each other
_L3 = [("link_failure", "mild"), ("node_failure", "mild"), ("congestion", None), ("routing_loop", "mild")]
_SVC = ["dns_failure", "web_server_down", "firewall_block"]


def build_scenario(b, seed: int, kind: str = "single", ftype: str | None = None,
                   severity: str | None = None, sid: str | None = None) -> Scenario:
    """Reset the network, start a campus traffic profile and inject the faults of one scenario."""
    rng = random.Random(seed)
    b.reset()
    flows = campus_flows(rng)
    b.set_flows(flows)
    sc = Scenario(sid or f"{kind}-{seed}", kind, seed, _hour_of(seed))
    specs = []
    if kind == "single":
        specs = [(ftype or rng.choice(FAULT_TYPES), severity)]
    elif kind == "compound":
        l3 = rng.choice(_L3)
        svc = rng.sample(_SVC, 2 if rng.random() < 0.3 else 1)
        specs = [l3] + [(s, None) for s in svc]
    for ft, sev in specs:
        opts = {}
        if ft == "firewall_block" and kind == "compound":
            types = [s[0] for s in specs]
            if "web_server_down" in types:
                opts["port"] = "dns"          # a tcp/80 filter would hide the web fault
            if "dns_failure" in types:
                opts["port"] = "http"         # a udp/53 filter would hide the DNS fault
        f = make_fault(b, ft, sev, rng, **opts)
        apply_fault(b, f)
        sc.faults.append(f)
    return sc


def _hour_of(seed: int) -> int:
    """campus_flows draws the hour first, so the same seed gives the same hour."""
    from .traffic import HOURS
    return random.Random(seed).choice(HOURS)


def generate_suite(n: int = 50, seed: int = 2026) -> list:
    """Scenario specs for the evaluation: 28 single (7 types x 2 severities x 2), 6 healthy, 16 compound."""
    rng = random.Random(seed)
    specs = []
    for rep in range(2):
        for ft in FAULT_TYPES:
            for sev in ("mild", "severe"):
                specs.append({"kind": "single", "type": ft, "severity": sev})
    specs += [{"kind": "healthy", "type": None, "severity": None} for _ in range(6)]
    specs += [{"kind": "compound", "type": None, "severity": None} for _ in range(16)]
    specs = specs[:n]
    for i, s in enumerate(specs):
        s["seed"] = rng.randrange(1, 10 ** 6)
        s["id"] = f"S{i + 1:02d}-{s['kind']}" + (f"-{s['type']}-{s['severity']}" if s["type"] else "")
    return specs


def oracle_health(b, sc: Scenario) -> dict:
    """Best health achievable with the ideal fix (used to judge whether recovery succeeded)."""
    snap = b.snapshot()
    for f in sc.faults:
        for step in f.fix:
            getattr(b, step["action"])(**step["args"])
    h = b.health(pings=6)
    b.restore(snap)
    return h
