"""The SQU campus network: devices, links and the IPv4 addressing plan.

Design (see DESIGN.md, Step 1):
  * three LANs named after SQU buildings: Engineering, Library, Data Center
  * four routers R1..R4 in a square plus one slow diagonal (R2-R3)
  * /24 for LANs, /30 for point-to-point router links, /32 loopbacks
  * subnet 10.0.XY.0/30 joins router X and router Y (lower router gets .1)
  * OSPF cost = reference bandwidth (100 Mbps) / link bandwidth
"""
from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field

REFERENCE_BW = 100.0  # Mbps, the OSPF reference bandwidth
DNS_NAME = "www.squ.lab"


@dataclass(frozen=True)
class Device:
    name: str
    kind: str                 # router | switch | host | server
    zone: str                 # engineering | library | datacenter | core
    ip: str = ""              # primary IP (hosts/servers), loopback (routers)
    gateway: str = ""         # default gateway IP (hosts/servers)
    role: str = ""
    pos: tuple = (0, 0)       # 2D layout position (x, y) in a 1000 x 620 canvas


@dataclass(frozen=True)
class Link:
    id: str                   # "A-B"
    a: str
    b: str
    kind: str                 # core | uplink | lan
    capacity: float           # Mbps
    delay_ms: float           # one-way propagation delay
    cost: int = 0             # OSPF cost (router-router links only)
    subnet: str = ""          # for router-router links
    a_ip: str = ""
    b_ip: str = ""

    def other(self, dev: str) -> str:
        return self.b if dev == self.a else self.a


@dataclass(frozen=True)
class Interface:
    router: str
    name: str                 # Gi0/0 ...
    ip: str
    subnet: str               # CIDR
    link_id: str
    peer: str                 # neighbour device (router or switch)
    bandwidth: float


@dataclass
class Topology:
    devices: dict = field(default_factory=dict)
    links: dict = field(default_factory=dict)
    interfaces: dict = field(default_factory=dict)   # router -> [Interface]
    lans: dict = field(default_factory=dict)         # cidr -> {name, router, switch, zone}
    zones: dict = field(default_factory=dict)

    # ---- lookups -----------------------------------------------------
    def link_between(self, a: str, b: str):
        return self.links.get(f"{a}-{b}") or self.links.get(f"{b}-{a}")

    def canonical_link_id(self, text: str):
        """Accept 'R4-R2', 'r2 - r4', 'R2<->R4' and return the stored id, or None."""
        t = text.upper().replace("<->", "-").replace("–", "-").replace("—", "-").replace(" ", "")
        parts = [p for p in t.split("-") if p]
        if len(parts) != 2:
            return None
        link = self.link_between(parts[0], parts[1])
        return link.id if link else None

    @property
    def routers(self):
        return [d.name for d in self.devices.values() if d.kind == "router"]

    @property
    def switches(self):
        return [d.name for d in self.devices.values() if d.kind == "switch"]

    @property
    def end_hosts(self):
        return [d.name for d in self.devices.values() if d.kind in ("host", "server")]

    @property
    def users(self):
        return [d.name for d in self.devices.values() if d.kind == "host"]

    def iface(self, router: str, link_id: str) -> Interface:
        for i in self.interfaces[router]:
            if i.link_id == link_id:
                return i
        raise KeyError((router, link_id))

    def iface_to(self, router: str, peer: str) -> Interface:
        for i in self.interfaces[router]:
            if i.peer == peer:
                return i
        raise KeyError((router, peer))

    def device_by_ip(self, ip: str):
        """Return the device that owns this IP (any interface), or None."""
        return self._ip_owner.get(ip)

    def lan_of(self, host: str):
        """(cidr, lan-dict) of the LAN an end host lives in."""
        ip = ipaddress.ip_address(self.devices[host].ip)
        for cidr, lan in self.lans.items():
            if ip in ipaddress.ip_network(cidr):
                return cidr, lan
        raise KeyError(host)

    def switch_of(self, host: str) -> str:
        return self.lan_of(host)[1]["switch"]

    def gateway_router(self, host: str) -> str:
        return self.lan_of(host)[1]["router"]

    def core_links(self):
        return [l for l in self.links.values() if l.kind == "core"]

    def all_prefixes(self):
        """Every routed prefix -> list of routers that are directly attached."""
        out = {}
        for cidr, lan in self.lans.items():
            out[cidr] = [lan["router"]]
        for l in self.core_links():
            out[l.subnet] = [l.a, l.b]
        for r in self.routers:
            out[self.devices[r].ip + "/32"] = [r]
        return out

    def _index(self):
        self._ip_owner = {}
        for d in self.devices.values():
            if d.ip:
                self._ip_owner[d.ip] = d.name
        for r, ifs in self.interfaces.items():
            for i in ifs:
                self._ip_owner[i.ip] = r

    # ---- documentation handed to the agent ---------------------------
    def inventory_text(self) -> str:
        lines = ["SQU CAMPUS NETWORK INVENTORY (from NOC documentation)", ""]
        lines.append("LANs:")
        for cidr, lan in self.lans.items():
            members = [f"{d.name} {d.ip}" for d in self.devices.values()
                       if d.kind in ("host", "server") and self.lan_of(d.name)[0] == cidr]
            lines.append(f"  {lan['name']:<16} {cidr:<19} gateway {lan['router']} "
                         f"({self.iface_to(lan['router'], lan['switch']).ip}) via {lan['switch']}: "
                         + ", ".join(members))
        lines.append("")
        lines.append("Routers (loopback / router-id):")
        for r in self.routers:
            lines.append(f"  {r}  {self.devices[r].ip}   interfaces: " + ", ".join(
                f"{i.name}={i.ip} to {i.peer}" for i in self.interfaces[r]))
        lines.append("")
        lines.append("Router-to-router links:")
        for l in self.core_links():
            lines.append(f"  {l.id:<6} {l.subnet:<15} {l.capacity:g} Mbps, OSPF cost {l.cost}"
                         + ("  (slow backup diagonal)" if l.cost > 1 else ""))
        lines.append("")
        lines.append("Services:")
        lines.append(f"  WEB  192.168.100.10  HTTP on tcp/80, published as {DNS_NAME}")
        lines.append("  DNS1 192.168.100.53  primary resolver (udp/53); clients use it by default")
        lines.append("  DNS2 192.168.100.54  backup resolver (udp/53)")
        lines.append(f"  Correct record: {DNS_NAME} -> 192.168.100.10")
        lines.append("")
        lines.append("Routing: a central controller runs Dijkstra and installs OSPF-style routes "
                     "(code O, AD 110) with equal-cost multipath. Static routes (code S, AD 1) "
                     "override them. Routes do NOT reconverge by themselves after a failure: "
                     "someone has to call reroute().")
        lines.append("Golden firewall config: R4 rule 10 'deny tcp any any eq 23' (baseline, must stay). "
                     "No other filter rules are expected anywhere.")
        return "\n".join(lines)


def build_topology() -> Topology:
    t = Topology()
    t.zones = {
        "engineering": {"label": "COLLEGE OF ENGINEERING", "rect": (20, 30, 230, 250)},
        "library":     {"label": "MAIN LIBRARY",           "rect": (20, 340, 230, 250)},
        "core":        {"label": "CAMPUS CORE",            "rect": (285, 60, 400, 500)},
        "datacenter":  {"label": "DATA CENTER",            "rect": (720, 150, 260, 440)},
    }

    def dev(name, kind, zone, ip="", gw="", role="", pos=(0, 0)):
        t.devices[name] = Device(name, kind, zone, ip, gw, role, pos)

    # routers (loopbacks double as router-ids)
    dev("R1", "router", "core", "10.255.0.1", role="Engineering gateway", pos=(350, 150))
    dev("R2", "router", "core", "10.255.0.2", role="Core transit",        pos=(620, 150))
    dev("R3", "router", "core", "10.255.0.3", role="Library gateway",     pos=(350, 470))
    dev("R4", "router", "core", "10.255.0.4", role="Data Center gateway", pos=(620, 470))
    # switches
    dev("SW1", "switch", "engineering", role="Engineering access switch", pos=(190, 150))
    dev("SW2", "switch", "library",     role="Library access switch",     pos=(190, 470))
    dev("SW3", "switch", "datacenter",  role="Data Center switch",        pos=(790, 370))
    # users
    dev("H1", "host", "engineering", "192.168.10.11", "192.168.10.1", "Engineering lab PC", (75, 90))
    dev("H2", "host", "engineering", "192.168.10.12", "192.168.10.1", "Engineering staff PC", (75, 220))
    dev("H3", "host", "library", "192.168.20.11", "192.168.20.1", "Library study PC", (75, 410))
    dev("H4", "host", "library", "192.168.20.12", "192.168.20.1", "Library kiosk", (75, 540))
    # servers
    dev("WEB",  "server", "datacenter", "192.168.100.10", "192.168.100.1", "Web server (www.squ.lab)", (915, 230))
    dev("DNS1", "server", "datacenter", "192.168.100.53", "192.168.100.1", "Primary DNS", (915, 370))
    dev("DNS2", "server", "datacenter", "192.168.100.54", "192.168.100.1", "Backup DNS", (915, 510))

    t.lans = {
        "192.168.10.0/24":  {"name": "Engineering LAN", "router": "R1", "switch": "SW1", "zone": "engineering"},
        "192.168.20.0/24":  {"name": "Library LAN",     "router": "R3", "switch": "SW2", "zone": "library"},
        "192.168.100.0/24": {"name": "Data Center LAN", "router": "R4", "switch": "SW3", "zone": "datacenter"},
    }

    def core(a, b, cap, delay):
        x, y = a[1], b[1]
        subnet = f"10.0.{x}{y}.0/30"
        t.links[f"{a}-{b}"] = Link(f"{a}-{b}", a, b, "core", cap, delay,
                                   cost=max(1, round(REFERENCE_BW / cap)), subnet=subnet,
                                   a_ip=f"10.0.{x}{y}.1", b_ip=f"10.0.{x}{y}.2")

    core("R1", "R2", 100, 1.0)
    core("R1", "R3", 100, 1.0)
    core("R2", "R4", 100, 1.0)
    core("R3", "R4", 100, 1.0)
    core("R2", "R3", 10, 2.0)       # the slow diagonal: cost 10, backup only

    for cidr, lan in t.lans.items():
        r, s = lan["router"], lan["switch"]
        t.links[f"{r}-{s}"] = Link(f"{r}-{s}", r, s, "uplink", 1000, 0.1)
    for h in ("H1", "H2"):
        t.links[f"SW1-{h}"] = Link(f"SW1-{h}", "SW1", h, "lan", 1000, 0.05)
    for h in ("H3", "H4"):
        t.links[f"SW2-{h}"] = Link(f"SW2-{h}", "SW2", h, "lan", 1000, 0.05)
    for h in ("WEB", "DNS1", "DNS2"):
        t.links[f"SW3-{h}"] = Link(f"SW3-{h}", "SW3", h, "lan", 1000, 0.05)

    # router interfaces: LAN first, then core links in declaration order
    for r in t.routers:
        ifs = []
        for cidr, lan in t.lans.items():
            if lan["router"] == r:
                gw = str(ipaddress.ip_network(cidr).network_address + 1)
                ifs.append((gw, cidr, f"{r}-{lan['switch']}", lan["switch"], 1000))
        for l in t.core_links():
            if r == l.a:
                ifs.append((l.a_ip, l.subnet, l.id, l.b, l.capacity))
            elif r == l.b:
                ifs.append((l.b_ip, l.subnet, l.id, l.a, l.capacity))
        t.interfaces[r] = [Interface(r, f"Gi0/{k}", ip, sub, lid, peer, bw)
                           for k, (ip, sub, lid, peer, bw) in enumerate(ifs)]
    t._index()
    return t
