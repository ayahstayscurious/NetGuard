"""Background traffic: a campus day with controlled randomness.

Logical part: who talks to whom is fixed by how a campus works (PCs browse the
web server, resolve names, share files between buildings, backups run at night).
Random part: the hour of day and each flow's exact rate, drawn from a seeded RNG
so every scenario is different but reproducible.
"""
from __future__ import annotations

import math
import random

HOURS = [8, 9, 10, 11, 12, 13, 14, 15, 16, 18, 20, 22]


def diurnal(hour: int) -> float:
    """Load multiplier 0.25..1.0: quiet at night, peak around midday lectures."""
    return 0.25 + 0.75 * math.exp(-((hour - 12.5) / 4.0) ** 2)


def campus_flows(rng: random.Random, hour: int | None = None) -> list:
    hour = rng.choice(HOURS) if hour is None else hour
    m = diurnal(hour)
    flows = []

    def add(src, dst, mbps, proto, dport, label, needs=None):
        fid = f"bg{len(flows)}"
        flows.append({"id": fid, "src": src, "dst": dst, "mbps": round(mbps, 2), "proto": proto,
                      "dport": dport, "label": label, "kind": "background", "needs": needs})
        return fid

    for h in ("H1", "H2", "H3", "H4"):
        rate = rng.uniform(6, 14) * m
        req = add(h, "WEB", 0.1 * rate, "tcp", 80, "web requests (LMS, portal)")
        add("WEB", h, rate, "tcp", 0, "web downloads", needs=req)      # replies stop if requests cannot get through
        add(h, "DNS1", 0.05, "udp", 53, "name lookups")
    share = rng.uniform(3, 8) * m
    add("H1", "H3", share, "tcp", 445, "Engineering-Library file share")
    add("H3", "H1", share * rng.uniform(0.3, 0.9), "tcp", 445, "Library-Engineering file share")
    if hour >= 20:
        add("H4", "WEB", rng.uniform(15, 25), "tcp", 873, "nightly catalogue backup")
    add("WEB", "DNS2", 2.0, "tcp", 5432, "data-center replication")
    return flows
