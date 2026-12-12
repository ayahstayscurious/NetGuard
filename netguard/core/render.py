"""Turn structured tool data into Cisco IOS-style console text.

The agent reads this text (like an engineer at a terminal); the rule baseline
and the evaluation code read the structured data instead.
"""
from __future__ import annotations


def _ms(x) -> str:
    """Milliseconds: two decimals below 1 ms (real veth links answer in microseconds)."""
    return f"{x:.2f}" if x < 1 else f"{x:.1f}"


def ping(d: dict) -> str:
    head = f"{d['src']}# ping {d['target']} repeat {d['sent']} size {d['size']}"
    if d.get("error") == "unknown_host":
        return f"{head}\n% Unrecognized host or address, or DNS lookup failed for '{d['target']}'."
    if d.get("error") == "source_down":
        return f"{head}\n% {d['src']} is not responding (device unreachable)."
    lines = [head,
             f"Sending {d['sent']}, {d['size']}-byte ICMP Echos to {d['dst_ip']}, timeout is 2 seconds:",
             "".join(d["marks"])]
    stats = f"Success rate is {100 - d['loss_pct']:.0f} percent ({d['received']}/{d['sent']})"
    if d["received"]:
        stats += f", round-trip min/avg/max = {_ms(d['rtt_min'])}/{_ms(d['rtt_avg'])}/{_ms(d['rtt_max'])} ms"
    lines.append(stats)
    legend = []
    if "." in d["marks"]:
        legend.append("'.' = timed out")
    if "U" in d["marks"]:
        legend.append(f"'U' = destination unreachable reported by {d.get('icmp_from') or 'a router'}")
    if "&" in d["marks"]:
        legend.append(f"'&' = TTL expired in transit (reported by {d.get('icmp_from') or 'a router'})")
    if legend:
        lines.append("Codes: " + "; ".join(legend))
    return "\n".join(lines)


def traceroute(d: dict) -> str:
    head = f"{d['src']}# traceroute {d['target']}"
    if d.get("error") == "unknown_host":
        return f"{head}\n% Unrecognized host or address, or DNS lookup failed for '{d['target']}'."
    if d.get("error") == "source_down":
        return f"{head}\n% {d['src']} is not responding (device unreachable)."
    lines = [head, f"Tracing the route to {d['dst_ip']} (max {d['max_hops']} hops)"]
    for h in d["hops"]:
        if h["ip"] is None:
            lines.append(f"  {h['ttl']:>2}  *  *  *")
        else:
            name = f" ({h['name']})" if h.get("name") else ""
            flag = f"  {h['flag']}" if h.get("flag") else ""
            lines.append(f"  {h['ttl']:>2}  {h['ip']}{name}  {_ms(h['rtt_ms'])} msec{flag}")
    if d["reached"]:
        lines.append("Trace complete.")
    else:
        lines.append("Destination not reached.  (!N = network unreachable, !H = host unreachable, * = no reply)")
    return "\n".join(lines)


def dns(d: dict) -> str:
    head = f"{d['src']}# nslookup {d['name']} {d['server_ip']}"
    if d.get("error") == "source_down":
        return f"{head}\n% {d['src']} is not responding (device unreachable)."
    lines = [head, f"Server:  {d['server_ip']} ({d['server']})"]
    st = d["status"]
    if st == "NOERROR":
        lines += [f"Name:    {d['name']}", f"Address: {d['answer']}", f"Query time: {d['time_ms']:.0f} msec"]
    elif st == "NXDOMAIN":
        lines.append(f"** server can't find {d['name']}: NXDOMAIN")
    elif st == "REFUSED":
        lines.append(";; communications error: connection refused (udp/53 closed, ICMP port unreachable received)")
    else:
        lines.append(";; connection timed out; no servers could be reached")
    return "\n".join(lines)


def http(d: dict) -> str:
    head = f"{d['src']}# curl -sI --max-time 3 http://{d['target']}/"
    e = d.get("error")
    if e == "source_down":
        return f"{head}\n% {d['src']} is not responding (device unreachable)."
    if e == "dns_failure":
        return f"{head}\ncurl: (6) Could not resolve host: {d['target']}"
    if e == "refused":
        return f"{head}\ncurl: (7) Failed to connect to {d['dst_ip']} port 80: Connection refused"
    if e == "unreachable":
        return f"{head}\ncurl: (7) Failed to connect to {d['dst_ip']} port 80: No route to host"
    if e == "timeout":
        return f"{head}\ncurl: (28) Connection timed out after 3000 milliseconds (no reply from {d['dst_ip']}:80)"
    reason = {200: "OK", 503: "Service Unavailable"}.get(d["status"], "")
    return f"{head}\nHTTP/1.1 {d['status']} {reason}   (connected to {d['dst_ip']}:80, total {d['time_ms']:.0f} ms)"


def unreachable(dev: str, cmd: str) -> str:
    return f"{dev}# {cmd}\n% Connection timed out; {dev} is not responding on the management network."


def ip_route(d: dict) -> str:
    if d.get("error"):
        return unreachable(d["router"], "show ip route")
    lines = [f"{d['router']}# show ip route",
             "Codes: C - connected, S - static, O - OSPF (installed by controller)", ""]
    for r in d["routes"]:
        if r["code"] == "C":
            lines.append(f"C    {r['prefix']} is directly connected, {r['iface']}")
        else:
            first = True
            for nh in r["nexthops"]:
                lead = f"{r['code']}    {r['prefix']} " if first else " " * (6 + len(r["prefix"]))
                lines.append(f"{lead}[{r['ad']}/{r['metric']}] via {nh['ip']}, {nh['iface']} ({nh['router']})")
                first = False
    return "\n".join(lines)


def interfaces(d: dict) -> str:
    if d.get("error"):
        return unreachable(d["router"], "show interfaces summary")
    lines = [f"{d['router']}# show interfaces summary",
             f"{'Interface':<10}{'IP-Address':<16}{'Neighbor':<9}{'Status':<8}{'Protocol':<9}"
             f"{'BW(Mbps)':>9}{'Tx(Mbps)':>10}{'TxLoad':>8}{'Rx(Mbps)':>10}{'OutDrops':>10}"]
    for i in d["interfaces"]:
        lines.append(f"{i['name']:<10}{i['ip']:<16}{i['peer']:<9}{i['status']:<8}{i['protocol']:<9}"
                     f"{i['bw']:>9g}{i['tx_mbps']:>10.1f}{i['tx_load_pct']:>7.0f}%{i['rx_mbps']:>10.1f}"
                     f"{i['out_drops']:>10}")
    return "\n".join(lines)


def _addr(a: str) -> str:
    if a == "any":
        return "any"
    return a if "/" in a else f"host {a}"


def rule_text(r: dict) -> str:
    port = f" eq {r['dport']}" if r.get("dport") else ""
    return f"{r['action']} {r['proto']} {_addr(r['src'])} {_addr(r['dst'])}{port}"


def firewall(d: dict) -> str:
    if d.get("error"):
        return unreachable(d["router"], "show access-lists")
    lines = [f"{d['router']}# show access-lists", "Extended IP access list FORWARD (applied to transit traffic)"]
    if not d["rules"]:
        lines.append("    (no entries; all transit traffic permitted)")
    for r in d["rules"]:
        lines.append(f"    {r['id']} {rule_text(r)} ({r['hits']} matches)")
    return "\n".join(lines)


def top_talkers(d: dict) -> str:
    if d.get("error"):
        return unreachable(d["router"], "show ip flow top-talkers")
    lines = [f"{d['router']}# show ip flow top-talkers",
             f"{'SrcIPaddress':<17}{'DstIPaddress':<17}{'Pr':<5}{'DstP':<6}{'Mbps':>8}"]
    if not d["flows"]:
        lines.append("(no significant flows)")
    for f in d["flows"]:
        lines.append(f"{f['src_ip']:<17}{f['dst_ip']:<17}{f['proto']:<5}{str(f['dport'] or '-'):<6}{f['mbps']:>8.1f}"
                     f"   {f['src']}->{f['dst']}")
    return "\n".join(lines)
