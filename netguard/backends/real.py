"""Real backend: the same campus network built from Linux kernel pieces.

  device            -> network namespace (its own interfaces, ARP and routing table)
  cable             -> veth pair
  switch            -> Linux bridge inside the switch's namespace
  router            -> namespace with IP forwarding switched on
  routing table     -> kernel routes installed by our controller (ECMP = multipath routes)
  link bandwidth    -> tc tbf (token bucket) on the router's outgoing interface
  firewall          -> iptables FORWARD chain
  DNS / web servers -> dnsmasq and a small Python HTTP server
  heavy traffic     -> iperf3 UDP streams

Every ping, traceroute, DNS query and HTTP request is a real packet handled by the
Linux TCP/IP stack. Needs Linux and root. Links run at 1:10 scale (a "100 Mbps" core
link is shaped to 10 Mbps) to keep CPU use low; all rates are reported in nominal units
so both backends read the same.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time

from .base import Backend

NS = "ng-"
SCALE = 0.1
WEB_SCRIPT = os.path.join(os.path.dirname(__file__), "_webserver.py")


def _run(cmd, timeout=15):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"


class RealBackend(Backend):
    name = "real"

    def __init__(self, topo=None, seed: int = 0):
        if not sys.platform.startswith("linux") or os.geteuid() != 0:
            raise RuntimeError("the real backend needs Linux and root (network namespaces)")
        for tool in ("ip", "tc", "iptables", "ping", "traceroute", "dig", "curl", "dnsmasq", "iperf3"):
            if not shutil.which(tool):
                raise RuntimeError(f"the real backend needs '{tool}' (apt install iproute2 iptables iputils-ping "
                                   f"traceroute dnsutils curl dnsmasq-base iperf3)")
        super().__init__(topo, seed)
        self._procs = {}          # key -> Popen
        self._drop_base = {}
        self._build()

    # ---- shell helpers ---------------------------------------------------
    def _sh(self, dev, *cmd, timeout=15):
        return _run(["ip", "netns", "exec", NS + dev, *cmd], timeout)

    def _ip(self, dev, *args):
        return _run(["ip", "-n", NS + dev, *args])

    def _ifname(self, dev, peer):
        return f"to-{peer}"

    # ---- construction ----------------------------------------------------
    def _cleanup(self):
        for key in list(self._procs):
            self._stop(key)
        _run(["pkill", "-f", "netguard-real-marker"])
        rc, out, _ = _run(["ip", "netns", "list"])
        for line in out.splitlines():
            name = line.split()[0]
            if name.startswith(NS):
                _run(["ip", "netns", "del", name])

    def _build(self):
        t = self.topo
        self._cleanup()
        for d in t.devices:
            _run(["ip", "netns", "add", NS + d])
            self._ip(d, "link", "set", "lo", "up")
        for l in t.links.values():
            _run(["ip", "link", "add", self._ifname(l.a, l.b), "netns", NS + l.a, "type", "veth",
                  "peer", "name", self._ifname(l.b, l.a), "netns", NS + l.b])
        for sw in t.switches:
            self._ip(sw, "link", "add", "br0", "type", "bridge")
            self._ip(sw, "link", "set", "br0", "up")
            for l in t.links.values():
                if sw in (l.a, l.b):
                    self._ip(sw, "link", "set", self._ifname(sw, l.other(sw)), "master", "br0")
        for r in t.routers:
            for k in ("net.ipv4.ip_forward=1", "net.ipv4.conf.all.rp_filter=0", "net.ipv4.conf.default.rp_filter=0",
                      "net.ipv4.icmp_ratelimit=0", "net.ipv4.conf.all.ignore_routes_with_linkdown=1",
                      "net.ipv4.conf.default.ignore_routes_with_linkdown=1", "net.ipv4.fib_multipath_hash_policy=0"):
                self._sh(r, "sysctl", "-qw", k)
            self._ip(r, "addr", "add", t.devices[r].ip + "/32", "dev", "lo")
            for i in t.interfaces[r]:
                dev = self._ifname(r, i.peer)
                self._ip(r, "addr", "add", f"{i.ip}/{i.subnet.split('/')[1]}", "dev", dev)
                self._sh(r, "sysctl", "-qw", f"net.ipv4.conf.{dev}.ignore_routes_with_linkdown=1")
                self._sh(r, "sysctl", "-qw", f"net.ipv4.conf.{dev}.rp_filter=0")
                rate = i.bandwidth * SCALE
                burst = max(int(rate * 1e6 / 8 / 50), 3200)
                self._sh(r, "tc", "qdisc", "replace", "dev", dev, "root", "tbf", "rate", f"{rate}mbit",
                         "burst", str(burst), "latency", "60ms")
            # accounting chain: one counting rule per ordered pair of end hosts (for top talkers)
            self._sh(r, "iptables", "-N", "NGACCT")
            for a in t.end_hosts:
                for b in t.end_hosts:
                    if a != b:
                        self._sh(r, "iptables", "-A", "NGACCT", "-s", t.devices[a].ip, "-d", t.devices[b].ip)
        for h in t.end_hosts:
            self._ip(h, "addr", "add", t.devices[h].ip + "/24", "dev", self._ifname(h, t.switch_of(h)))
        self._sync_phys()
        for h in t.end_hosts:
            self._ip(h, "route", "replace", "default", "via", t.devices[h].gateway)
        self._changed("all_config")
        time.sleep(0.4)
        self._drop_base = self._read_drops()

    def close(self):
        self._cleanup()

    # ---- pushing state into the kernel -------------------------------------
    def _changed(self, what, target=None):
        t = self.topo
        if what in ("links", "nodes", "all"):
            self._sync_phys()
            for h in t.end_hosts:
                if self.state.node_up[h]:
                    self._ip(h, "route", "replace", "default", "via", t.devices[h].gateway)
        if what in ("routes", "links", "nodes", "all", "all_config"):
            for r in ([target] if what == "routes" and target else t.routers):
                self._sync_routes(r)
        if what in ("fw", "all", "all_config"):
            for r in ([target] if what == "fw" and target else t.routers):
                self._sync_fw(r)
        if what in ("services", "nodes", "all", "all_config"):
            for s in ([target] if what == "services" and target else list(self.state.services)):
                if s in self.state.services:
                    self._sync_service(s)
        if what in ("rate_limits", "all", "all_config"):
            self._sync_rate_limits()
        if what in ("flows", "nodes", "all"):
            self._sync_flows()
        if what == "all":
            time.sleep(0.3)
            self._drop_base = self._read_drops()

    def _sync_phys(self):
        t, s = self.topo, self.state
        for l in t.links.values():
            up = s.link_up[l.id] and s.node_up[l.a] and s.node_up[l.b]
            for me, peer in ((l.a, l.b), (l.b, l.a)):
                self._ip(me, "link", "set", self._ifname(me, peer), "up" if up else "down")

    def _sync_routes(self, r):
        t, s = self.topo, self.state
        if not s.node_up[r]:
            return
        self._ip(r, "route", "flush", "proto", "ospf")
        self._ip(r, "route", "flush", "proto", "static")

        def hop(peer):
            link = t.link_between(r, peer)
            return t.iface(peer, link.id).ip, self._ifname(r, peer)

        for prefix, entry in s.ospf[r].items():
            hops = [hop(p) for p in entry["nexthops"] if self.link_ok(t.link_between(r, p).id)]
            if not hops:
                continue
            cmd = ["route", "replace", prefix, "proto", "ospf", "metric", "110"]
            if len(hops) == 1:
                cmd += ["via", hops[0][0], "dev", hops[0][1]]
            else:
                for ip, dev in hops:
                    cmd += ["nexthop", "via", ip, "dev", dev, "weight", "1"]
            self._ip(r, *cmd)
        for prefix, peer in s.statics[r].items():
            if self.link_ok(t.link_between(r, peer).id):
                ip, dev = hop(peer)
                self._ip(r, "route", "replace", prefix, "proto", "static", "metric", "1", "via", ip, "dev", dev)

    def _sync_fw(self, r):
        self._sh(r, "iptables", "-F", "FORWARD")
        self._sh(r, "iptables", "-A", "FORWARD", "-j", "NGACCT")
        for rule in self.state.fw[r]:
            cmd = ["iptables", "-A", "FORWARD"]
            if rule["proto"] != "ip":
                cmd += ["-p", rule["proto"]]
            if rule["src"] != "any":
                cmd += ["-s", rule["src"]]
            if rule["dst"] != "any":
                cmd += ["-d", rule["dst"]]
            if rule.get("dport"):
                cmd += ["--dport", str(rule["dport"])]
            self._sh(r, *cmd, "-j", "DROP")

    def _stop(self, key):
        p = self._procs.pop(key, None)
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                p.kill()

    def _spawn(self, key, dev, *cmd):
        self._stop(key)
        self._procs[key] = subprocess.Popen(["ip", "netns", "exec", NS + dev, *cmd],
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _sync_service(self, dev):
        svc = self.state.services[dev]
        key = f"svc-{dev}"
        self._stop(key)
        if not (svc["running"] and self.state.node_up[dev]):
            return
        ip = self.primary_ip(dev)
        if svc["kind"] == "dns":
            args = [f"--address=/{n}/{a}" for n, a in svc["records"].items()]
            self._spawn(key, dev, "dnsmasq", "--keep-in-foreground", "--no-resolv", "--no-hosts", "--bind-interfaces",
                        f"--listen-address={ip}", "--user=root", "--pid-file=", "--cache-size=0", *args)
        else:
            self._spawn(key, dev, sys.executable, WEB_SCRIPT, ip, "80", svc.get("mode", "ok"))
            for _ in range(30):                       # wait until the server really listens
                rc, _, _ = self._sh(dev, "curl", "-s", "-o", "/dev/null", "--max-time", "1", f"http://{ip}/")
                if rc == 0:
                    break
                time.sleep(0.1)
        time.sleep(0.2)

    def _sync_rate_limits(self):
        for h in self.topo.end_hosts:
            dev = self._ifname(h, self.topo.switch_of(h))
            limit = self.state.rate_limits.get(h)
            if limit:
                rate = limit * SCALE
                self._sh(h, "tc", "qdisc", "replace", "dev", dev, "root", "tbf", "rate", f"{rate}mbit",
                         "burst", str(max(int(rate * 1e6 / 8 / 50), 3200)), "latency", "60ms")
            else:
                self._sh(h, "tc", "qdisc", "del", "dev", dev, "root")

    def _sync_flows(self):
        """Only fault flows (the heavy UDP streams) are generated for real; background load is not."""
        want = {f["id"]: f for f in self.state.flows if f["kind"] == "fault"
                and self.state.node_up[f["src"]] and self.state.node_up[f["dst"]]}
        for key in [k for k in self._procs if k.startswith("flow-") and k.split(":")[0][5:] not in want]:
            self._stop(key)
        for fid, f in want.items():
            if f"flow-{fid}:c" in self._procs and self._procs[f"flow-{fid}:c"].poll() is None:
                continue
            port = str(f["dport"] or 5001)
            self._spawn(f"flow-{fid}:s", f["dst"], "iperf3", "-s", "-p", port)
            time.sleep(0.3)
            self._spawn(f"flow-{fid}:c", f["src"], "iperf3", "-c", self.primary_ip(f["dst"]), "-p", port, "-u",
                        "-b", f"{f['mbps'] * SCALE}M", "-l", "1200", "-t", "86400")
            time.sleep(0.8)

    # ---- observation hooks ---------------------------------------------------
    def _src_opt(self, src, flag):
        return [flag, self.primary_ip(src)] if src in self.topo.routers else []

    def _ping(self, src, dst_ip, count, size):
        rc, out, err = self._sh(src, "ping", "-n", "-c", str(count), "-i", "0.05", "-W", "1",
                                "-s", str(max(size - 28, 0)), *self._src_opt(src, "-I"), dst_ip, timeout=count * 2 + 5)
        marks, rtts, icmp_from = ["."] * count, [], None
        for line in out.splitlines():
            m = re.search(r"icmp_seq=(\d+)", line)
            if not m or not (1 <= int(m.group(1)) <= count):
                continue
            i = int(m.group(1)) - 1
            if "time=" in line:
                marks[i] = "!"
                rtts.append(float(re.search(r"time=([\d.]+)", line).group(1)))
            elif "Time to live exceeded" in line or "Unreachable" in line:
                marks[i] = "&" if "Time to live" in line else "U"
                frm = re.search(r"From ([\d.]+)", line)
                icmp_from = (self.name_of_ip(frm.group(1)) or frm.group(1)) if frm else None
        got = len(rtts)
        return {"marks": marks, "received": got, "loss_pct": 100.0 * (count - got) / count,
                "rtt_min": min(rtts) if rtts else None, "rtt_avg": sum(rtts) / got if rtts else None,
                "rtt_max": max(rtts) if rtts else None, "icmp_from": icmp_from, "path": None}

    def _traceroute(self, src, dst_ip, max_hops):
        # read the output line by line so we can stop early after three silent hops
        proc = subprocess.Popen(["ip", "netns", "exec", NS + src, "traceroute", "-n", "-q", "1", "-w", "1", "-N", "1",
                                 "-m", str(max_hops), *self._src_opt(src, "-s"), dst_ip],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        hops, reached, stars = [], False, 0
        try:
            for line in proc.stdout:
                m = re.match(r"\s*(\d+)\s+(.*)", line)
                if not m or line.startswith("traceroute"):
                    continue
                ttl, rest = int(m.group(1)), m.group(2)
                ipm = re.match(r"([\d.]+)\s+([\d.]+) ms\s*(!\w)?", rest)
                if not ipm:
                    hops.append({"ttl": ttl, "ip": None, "rtt_ms": None, "flag": ""})
                    stars += 1
                    if stars >= 3:
                        break
                    continue
                stars = 0
                flag = ipm.group(3) or ""
                hops.append({"ttl": ttl, "ip": ipm.group(1), "rtt_ms": float(ipm.group(2)), "flag": flag})
                if ipm.group(1) == dst_ip and not flag:
                    reached = True
                    break
                if flag:
                    break
        finally:
            proc.kill()
            proc.wait()
        names = [self.name_of_ip(h["ip"]) for h in hops if h["ip"]]
        return {"hops": hops, "reached": reached, "path": [src] + [n for n in names if n]}

    def _dns(self, src, name, server):
        sip = self.primary_ip(server)
        rc, out, err = self._sh(src, "dig", "+time=1", "+tries=1", f"@{sip}", name, "A", timeout=8)
        text = out + err
        st = re.search(r"status: (\w+)", text)
        if st:
            ans = re.search(r"\sIN\s+A\s+([\d.]+)", text)
            ms = re.search(r"Query time: (\d+) msec", text)
            status = st.group(1) if st.group(1) in ("NOERROR", "NXDOMAIN", "REFUSED") else "REFUSED"
            if status == "NOERROR" and not ans:
                status = "NXDOMAIN"
            return {"status": status, "answer": ans.group(1) if ans and status == "NOERROR" else None,
                    "time_ms": float(ms.group(1)) if ms else 0.0, "path": None}
        if "refused" in text.lower():
            return {"status": "REFUSED", "answer": None, "time_ms": None, "path": None}
        return {"status": "TIMEOUT", "answer": None, "time_ms": None, "path": None}

    def _http(self, src, dst_ip):
        rc, out, err = self._sh(src, "curl", "-sS", "-o", "/dev/null", "-w", "%{http_code} %{time_total}",
                                "--connect-timeout", "2", "--max-time", "3", f"http://{dst_ip}/", timeout=8)
        base = {"status": None, "time_ms": None, "path": None}
        if rc == 0 and out.strip():
            code, secs = out.split()
            return {**base, "status": int(code), "time_ms": float(secs) * 1000, "error": None}
        low = err.lower()
        if rc == 28 or "timed out" in low:
            return {**base, "error": "timeout"}
        if "no route" in low or "unreachable" in low:
            return {**base, "error": "unreachable"}
        if rc == 7:                                   # the host answered with a TCP reset: nothing listens on the port
            return {**base, "error": "refused"}
        return {**base, "error": "timeout"}

    # ---- counters ------------------------------------------------------------
    def _read_bytes(self, r):
        rc, out, _ = _run(["ip", "-n", NS + r, "-s", "-j", "link", "show"])
        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            return {}
        return {d["ifname"].split("@")[0]: (d["stats64"]["tx"]["bytes"], d["stats64"]["rx"]["bytes"]) for d in data}

    def _read_drops(self):
        out = {}
        for r in self.topo.routers:
            if not self.state.node_up[r]:
                continue
            rc, text, _ = self._sh(r, "tc", "-s", "qdisc", "show")
            for m in re.finditer(r"qdisc tbf \S+ dev (\S+).*?dropped (\d+)", text, re.S):
                out[(r, m.group(1))] = int(m.group(2))
        return out

    def _rates(self, routers, window=0.5):
        a = {r: self._read_bytes(r) for r in routers}
        time.sleep(window)
        b = {r: self._read_bytes(r) for r in routers}
        out = {}
        for r in routers:
            for dev, (tx, rx) in b[r].items():
                tx0, rx0 = a[r].get(dev, (tx, rx))
                out[(r, dev)] = ((tx - tx0) * 8 / 1e6 / window / SCALE, (rx - rx0) * 8 / 1e6 / window / SCALE)
        return out

    def _iface_stats(self, router):
        rates = self._rates([router])
        drops = self._read_drops()
        out = {}
        for i in self.topo.interfaces[router]:
            dev = self._ifname(router, i.peer)
            tx, rx = rates.get((router, dev), (0.0, 0.0))
            out[i.name] = {"tx_mbps": tx, "rx_mbps": rx,
                           "out_drops": max(0, drops.get((router, dev), 0) - self._drop_base.get((router, dev), 0))}
        return out

    def _fw_hits(self, router):
        rc, out, _ = self._sh(router, "iptables", "-L", "FORWARD", "-v", "-x", "-n")
        counts = [int(line.split()[0]) for line in out.splitlines()[2:] if line.split() and "NGACCT" not in line]
        return {rule["id"]: (counts[k] if k < len(counts) else 0) for k, rule in enumerate(self.state.fw[router])}

    def _acct(self, router):
        rc, out, _ = self._sh(router, "iptables", "-L", "NGACCT", "-v", "-x", "-n")
        res = {}
        for line in out.splitlines()[2:]:
            p = line.split()
            if len(p) >= 8:
                res[(p[-2], p[-1])] = int(p[1])
        return res

    def _top_talkers(self, router):
        a = self._acct(router)
        time.sleep(0.6)
        b = self._acct(router)
        rows = []
        for (s, d), nbytes in b.items():
            mbps = (nbytes - a.get((s, d), nbytes)) * 8 / 1e6 / 0.6 / SCALE
            if mbps >= 0.5:
                rows.append({"src": self.name_of_ip(s), "dst": self.name_of_ip(d), "src_ip": s, "dst_ip": d,
                             "proto": "ip", "dport": None, "mbps": mbps})
        return sorted(rows, key=lambda r: -r["mbps"])

    def link_stats(self):
        t = self.topo
        live = [r for r in t.routers if self.state.node_up[r]]
        rates = self._rates(live, 0.4)
        out = {}
        for l in t.links.values():
            if l.kind == "lan":
                continue
            ab = rates.get((l.a, self._ifname(l.a, l.b)), (0.0, 0.0))[0] if l.a in live else 0.0
            if l.b in live:
                ba = rates.get((l.b, self._ifname(l.b, l.a)), (0.0, 0.0))[0]
            else:
                ba = rates.get((l.a, self._ifname(l.a, l.b)), (0.0, 0.0))[1] if l.a in live else 0.0
            if l.kind == "uplink":                    # the switch side is not measured: use the router's receive counter
                ba = rates.get((l.a, self._ifname(l.a, l.b)), (0.0, 0.0))[1]
            out[l.id] = {"load_ab": ab, "load_ba": ba, "util_ab": ab / l.capacity, "util_ba": ba / l.capacity,
                         "loss_ab": 0.0, "loss_ba": 0.0}
        return out
