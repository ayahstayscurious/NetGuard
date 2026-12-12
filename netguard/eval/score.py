"""Scoring one incident against the ground truth of its scenario."""
from __future__ import annotations


def norm_location(topo, text) -> str:
    s = str(text or "").strip().upper()
    lid = topo.canonical_link_id(s) if "-" in s or "<" in s else None
    if lid:
        return lid
    for name in topo.devices:                   # "router R4", "R4 (Data Center gateway)" -> "R4"
        if s == name or s.startswith(name + " ") or s.endswith(" " + name):
            return name
    return s


def score(topo, scenario, result, oracle: dict) -> dict:
    truth = list(scenario.faults)
    preds = [{"type": p.get("fault_type"), "loc": norm_location(topo, p.get("location"))}
             for p in (result.faults or [])]
    used, found, located = set(), 0, 0
    per_fault = []
    for f in truth:
        hit = next((i for i, p in enumerate(preds) if i not in used and p["type"] == f.type), None)
        loc_ok = False
        if hit is not None:
            used.add(hit)
            found += 1
            loc_ok = preds[hit]["loc"] in f.accept
            located += loc_ok
        per_fault.append({"type": f.type, "severity": f.severity, "found": hit is not None, "located": loc_ok,
                          "predicted_location": preds[hit]["loc"] if hit is not None else None})
    false_alarms = len(preds) - len(used)
    n = len(truth)
    all_found = found == n
    ha, hb = result.health_after or {}, result.health_before or {}
    avail_after = ha.get("availability", 0.0)
    recovered = (avail_after >= oracle["availability"] - 0.05
                 and ha.get("loss_pct", 100.0) <= oracle["loss_pct"] + 10)   # one lost probe is noise
    # a cut cable or a dead device always needs a technician, even when traffic can be rerouted around it
    needs_escalation = any(f.type in ("link_failure", "node_failure") or not f.recoverable for f in truth)
    return {
        "scenario": scenario.id, "kind": scenario.kind, "engine": result.engine,
        "true_types": [f.type for f in truth], "pred_types": [p["type"] for p in preds],
        "n_faults": n, "found": found, "located": located, "false_alarms": false_alarms,
        "detection_exact": all_found and false_alarms == 0 and (n > 0 or result.healthy),
        "all_found": all_found, "all_located": all_found and located == n,
        "per_fault": per_fault,
        "recovered": recovered, "needs_escalation": needs_escalation,
        "escalation_correct": (result.escalated == needs_escalation),
        "availability_before": hb.get("availability"), "availability_after": avail_after,
        "availability_oracle": oracle["availability"],
        "loss_before": hb.get("loss_pct"), "loss_after": ha.get("loss_pct"),
        "rtt_before": hb.get("rtt_ms"), "rtt_after": ha.get("rtt_ms"),
        "harmful": avail_after < (hb.get("availability") or 0) - 0.04,
        "actions_executed": sum(a["status"] == "executed" for a in result.actions),
        "actions_blocked": sum(a["status"] in ("blocked", "refused_low_confidence") for a in result.actions),
        "actions_rolled_back": sum(a["status"] == "rolled_back" for a in result.actions),
        "obs_calls": result.obs_calls, "seconds": round(result.seconds, 2), "error": result.error,
    }
