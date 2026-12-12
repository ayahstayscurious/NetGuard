# NetGuard design document

Every decision below was taken in the design session of 12 December 2026, step by step.

## 1. Topology and addressing
- **SQU campus**: College of Engineering LAN, Main Library LAN, Data Center LAN.
- **4 routers** (R1-R4) in a square plus a slow diagonal R2-R3; 4 PCs; WEB, DNS1, DNS2.
- **IPv4 only**: /24 LANs, /30 point-to-point links (`10.0.XY.0/30` joins RX and RY), /32 loopbacks.
- **Why a mesh**: three different paths from Engineering to the Data Center. Without redundancy
  there is nothing to recover to.
- **OSPF cost** = 100 Mbps / bandwidth. Core links cost 1, the 10 Mbps diagonal costs 10, so Dijkstra
  only uses the diagonal as a last resort.
- **Routing = SDN-style controller**: one program runs Dijkstra and installs next hops in every
  router. Routes do not heal by themselves; the agent must call `reroute()`. Story: *the agent is
  the network's brain*.
- **ECMP**: when two next hops tie on cost, both are installed and a hash of the flow picks one.
- Routers do react locally to a dead interface (they stop using next hops over it), exactly as the
  Linux kernel does. Routers further away keep their stale routes until a reroute.

## 2. Real backend
Linux namespaces (devices), veth pairs (cables), bridges (switches), IP forwarding (routers),
`tc tbf` (bandwidth), `iptables` (firewall), dnsmasq (DNS), a Python HTTP server (WEB),
iperf3 UDP (heavy traffic). Links run at 1:10 scale; rates are reported in nominal units.
Delay is real queueing delay only (`tc netem` is unavailable in the build environment).

## 3. Simulator backend
- NetworkX graph; **every router forwards from its own table**, so loops and black holes are real.
- Order of checks in a router matches Linux: route lookup, TTL, firewall.
- **Traffic**: a campus day. Fixed logic (PCs browse WEB, resolve names, share files between
  buildings, nightly backup) with a random hour of day and random per-flow rates from a seeded RNG.
- **Link model: M/M/1/K** (M/M/1 with a finite buffer of K = 250 packets, mean packet 1000 bytes).
  rho = load / capacity. Delay bends upward as rho approaches 1; when overloaded, loss tends to 1 - 1/rho.
- A flow that cannot be delivered backs off to a 2 % trickle (TCP gets no ACKs).
- **Noise**: +-7 % RTT jitter and 0.2 % random probe loss.
- **Calibration**: `eval/calibrate.py` injects the same faults on both backends and compares symptoms,
  baseline diagnoses and recovery.

## 4. Faults
Seven types x two severities, single and compound (2-3 at once), plus healthy controls.
See README for the table. Compound scenarios avoid pairs that hide each other (for example a tcp/80
filter in front of a stopped web server).
Physical faults (cable, power) cannot be fixed remotely: the right answer is reroute if possible,
then escalate.

## 5. Backend API (the agent's eyes and hands)
Observation tools (read-only): `ping`, `traceroute`, `dns_lookup`, `http_get`, `show_ip_route`,
`show_interfaces`, `show_firewall`, `show_top_talkers`. Output is Cisco IOS-style text for the agent
and JSON for the baseline and the scorer. NOC access: tools can run from any device.
Budget: 15 observations per incident.

Action tools: `reroute`, `remove_static_route`, `restart_service`, `set_dns_server`,
`remove_firewall_rule`, `rate_limit`.

## 6. Agent
- **Claude (Sonnet)** through the Anthropic API with tool calling, in a ReAct loop.
- Writes a sentence of reasoning before each tool call (this is the live explanation).
- `update_hypotheses` records ranked hypotheses for the UI.
- `submit_report` produces the structured incident report: summary, faults with location,
  confidence and quoted evidence, root-cause chain, ruled-out hypotheses, actions, verification,
  escalation, overall confidence.
- Temperature 0. Below 60 % confidence actions are refused and the agent escalates.
- No offline fallback brain (decision: Claude only). The demo safety net is **replay mode**.

## 7. Safety layer
Allow-list -> policy (golden firewall rules protected, rate limits bounded, max 6 actions) ->
confidence floor -> human approval (in Approve mode) -> execute -> health check -> rollback if worse.
Switchable in the UI: **Auto** for experiments, **Approve** for the live demo.

## 8. Evaluation
- 50 scenarios (28 single, 16 compound, 6 healthy), fixed seeds.
- Compared with a rule baseline: a fixed 12-test checklist and first-match if/else rules.
- Metrics: exact diagnosis, fault localisation, recovery versus the best achievable ("oracle"),
  correct escalation, false alarms on healthy networks, observations used, time, tokens,
  actions blocked or rolled back by the safety layer.
- **Consistency**: 10 scenarios x 3 runs; how often the diagnosis is identical.
- **Explanation quality**: LLM-as-judge with a 5-criterion rubric, a different model from the agent,
  ground truth and transcript supplied, one-sentence justification per score. Validate by
  hand-scoring about 10 reports.

## 9. Web UI
FastAPI + one WebSocket + Three.js. Dark NOC theme with SQU-style gold accents.
- **3D twin**: isometric campus, building pads, device models, links coloured by load, moving
  packets, red blinking failures, gold "investigation beam" along the path of each agent probe.
- **2D schematic**: GNS3-style logical diagram with subnets, costs, interface status dots.
- Click a device or link to break or repair it; side panel for presets and random scenarios.
- Agent console (reasoning, commands, safety decisions, hypothesis bars), incident report,
  before/after metrics, list of injected faults, replay of recorded sessions.

## 10. Delivery
GitHub-ready repository + zip, `pip` and Docker, discussion Q&A sheet (`docs/QA_PREP.md`).
The 10-page report is written after the Claude results are in.

## Known limits (say these before someone asks)
- The simulator is flow-level, not packet-level; ns-3 or GNS3 would be more faithful.
- ECMP hashing differs between the simulator and the Linux kernel, so which PC is affected by a
  partial failure can differ.
- On the real backend small pings survive congestion better than the model predicts (the shaper's
  byte-based queue favours small packets); delay rises on both.
- The real backend generates only the fault traffic, not the background campus load.
- LLM answers vary between runs; that is why consistency is measured.
