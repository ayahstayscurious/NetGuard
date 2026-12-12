"""Sim-vs-real calibration: inject the same faults on both backends and compare what the tools see.

usage (Linux, root):  python -m netguard.eval.calibrate [--out results/calibration.json]

For each of 14 single-fault scenarios (7 types x 2 severities) plus a healthy one, the same
fault parameters are applied to the simulator and to the Linux-namespace network. We compare:
  * per-LAN symptoms: does any PC lose pings / fail traceroute / fail DNS / fail HTTP, and how
  * the rule baseline's diagnosis and whether its recovery restored service
ECMP hashing differs between our simulator and the Linux kernel, so symptoms are compared per
LAN ("is any PC in this building affected") rather than per PC.
"""
from __future__ import annotations

import argparse
import json
import os
import time

from ..agent import SafetyLayer
from ..backends import SimBackend
from ..baseline import RuleBaseline
from ..faults import FAULT_TYPES, apply_scenario, build_scenario

LANS = {"engineering": ("H1", "H2"), "library": ("H3", "H4")}


def signature(b) -> dict:
    sig = {}
    for lan, hosts in LANS.items():
        ping = [b.ping(h, "WEB", count=4).data for h in hosts]
        trace = [b.traceroute(h, "WEB").data for h in hosts]
        dns = [b.dns_lookup(h).data for h in hosts]
        http = [b.http_get(h).data for h in hosts]
        sig[lan] = {
            "ping_fail": any(p["received"] == 0 for p in ping),
            "ttl_expired": any("&" in p.get("marks", []) for p in ping),
            "trace_fail": any(not t["reached"] for t in trace),
            "dns": sorted({d["status"] if d.get("answer") in (None, "192.168.100.10") else "WRONG" for d in dns}),
            "http": sorted({str(w.get("status") or w.get("error")) for w in http}),
        }
    return sig


def run_one(b, sc, settle=0.0):
    apply_scenario(b, sc)
    time.sleep(settle)
    sig = signature(b)
    h0 = b.health()
    res = RuleBaseline(b, SafetyLayer(b)).run()
    return {"signature": sig, "availability_before": h0["availability"], "rtt_before": h0["rtt_ms"],
            "loss_before": h0["loss_pct"],
            "diagnosis": [(f["fault_type"], f["location"]) for f in res.faults],
            "availability_after": res.health_after["availability"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="results/calibration.json")
    args = ap.parse_args()
    from ..backends.real import RealBackend

    sim, real = SimBackend(seed=1), RealBackend()
    rows = []
    try:
        specs = [(ft, sev) for ft in FAULT_TYPES for sev in ("mild", "severe")] + [(None, None)]
        for k, (ft, sev) in enumerate(specs):
            sc = build_scenario(sim, 1000 + k, "single" if ft else "healthy", ft, sev,
                                sid=f"C{k + 1:02d}-{ft or 'healthy'}-{sev or ''}".rstrip("-"))
            s = run_one(sim, sc)
            r = run_one(real, sc, settle=1.5 if ft == "congestion" else 0.3)
            fields = [(lan, key) for lan in LANS for key in s["signature"][lan]]
            same = sum(s["signature"][lan][key] == r["signature"][lan][key] for lan, key in fields)
            row = {"scenario": sc.id, "truth": [(f.type, f.location) for f in sc.faults],
                   "symptom_agreement": same / len(fields),
                   "diagnosis_agrees": s["diagnosis"] == r["diagnosis"],
                   "recovery_agrees": abs(s["availability_after"] - r["availability_after"]) < 0.1,
                   "sim": s, "real": r}
            rows.append(row)
            print(f"{sc.id:34s} symptoms {same}/{len(fields)}  diagnosis sim={s['diagnosis']} real={r['diagnosis']}  "
                  f"avail after sim={s['availability_after']:.2f} real={r['availability_after']:.2f}")
    finally:
        real.close()
    n = len(rows)
    summary = {"scenarios": n,
               "mean_symptom_agreement": sum(r["symptom_agreement"] for r in rows) / n,
               "diagnosis_agreement": sum(r["diagnosis_agrees"] for r in rows) / n,
               "recovery_agreement": sum(r["recovery_agrees"] for r in rows) / n}
    print(json.dumps(summary, indent=2))
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w") as f:
        json.dump({"summary": summary, "rows": rows}, f, indent=2)


if __name__ == "__main__":
    main()
