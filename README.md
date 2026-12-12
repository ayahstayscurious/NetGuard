# NetGuard

**An explainable AI agent for network fault detection and resilient network design**
ECCE 4242 Introduction to Computer Networks · Sultan Qaboos University · Fall 2026

NetGuard is an AI network engineer. It watches a small campus network, and when something breaks
it investigates with real troubleshooting commands (`ping`, `traceroute`, `nslookup`, `curl`,
`show ip route`, ...), works out what failed and where, explains its reasoning, and applies a safe fix.

Everything runs on a virtual network. NetGuard never touches SQU's real infrastructure.

```
 Fault injector ──► Network (sim or real Linux kernel) ◄── tools ──► NetGuard agent (Claude)
                                 ▲                                        │
                                 └──────── safety layer ◄─────────────────┘
                    allow-list · policy · confidence · approval · verify + rollback
```

## Quick start

```bash
pip install -r requirements.txt
cp .env.example .env          # then paste your Anthropic API key into .env
python run.py                 # opens http://127.0.0.1:8000
```

In the web app: inject a fault (left panel, or click any device or link), choose an engine, press
**Run diagnosis**, and watch the agent work. Switch between the **3D twin** and the **2D schematic**
at the top. The rule baseline works without an API key.

Other ways to run it:

| Goal | Command |
|---|---|
| Docker (simulator) | `docker build -t netguard . && docker run --rm -p 8000:8000 --env-file .env netguard` |
| Real Linux network (Linux or WSL2, root) | `sudo python run.py --backend real` |
| Automated tests | `pytest -q` |
| Baseline evaluation, 50 scenarios | `python -m netguard.eval.run --engine baseline` |
| Agent evaluation, 50 scenarios | `python -m netguard.eval.run --engine claude` |
| Consistency (10 scenarios x 3 runs) | `python -m netguard.eval.run --engine claude --consistency` |
| Grade the explanations (LLM judge) | `python -m netguard.eval.judge --engine claude` |
| Figures for the report | `python -m netguard.eval.plots` |
| Sim-vs-real calibration (Linux, root) | `sudo python -m netguard.eval.calibrate` |

A cheap first trial of the agent: `python -m netguard.eval.run --engine claude --limit 5`.

## The network

Three SQU LANs joined by four routers. R1 to R4 form a square with one slow diagonal, so there are
always several paths (that redundancy is what makes recovery possible).

| LAN | Subnet | Gateway | Devices |
|---|---|---|---|
| College of Engineering | 192.168.10.0/24 | R1 | H1, H2 |
| Main Library | 192.168.20.0/24 | R3 | H3, H4 |
| Data Center | 192.168.100.0/24 | R4 | WEB (www.squ.lab), DNS1, DNS2 |

Router links are /30 subnets named `10.0.XY.0/30` for the link between RX and RY. Core links are
100 Mbps (OSPF cost 1); the R2-R3 diagonal is 10 Mbps (cost 10). A central controller runs Dijkstra
and installs routes with equal-cost multipath.

## The faults

| Fault | Mild | Severe |
|---|---|---|
| `link_failure` | a core link dies (redundant path exists) | a LAN uplink dies (LAN isolated) |
| `node_failure` | transit router R2 dies | an edge router dies |
| `congestion` | bottleneck at about 105-120 % load | 160-220 % load |
| `dns_failure` | DNS1 serves a wrong record | DNS1 service down |
| `web_server_down` | web app returns HTTP 503 | nothing listens on tcp/80 |
| `firewall_block` | one LAN filtered | everyone filtered |
| `routing_loop` | loop for a user-LAN prefix | loop for the Data Center prefix |

The evaluation suite has 50 scenarios: 28 single faults, 16 compound (2-3 faults at once) and
6 healthy controls.

## Two backends, one agent

| | Simulator (`sim`) | Real (`real`) |
|---|---|---|
| Built from | NetworkX graph, hop-by-hop forwarding, M/M/1/K queues | Linux network namespaces, veth, bridges, `tc`, `iptables`, dnsmasq, iperf3 |
| Packets | modelled | real kernel packets |
| Runs on | anything with Python | Linux or WSL2 with root |
| Used for | the 50-scenario evaluation, the demo | validation that the tools and faults behave like a real network |

The agent only sees the Backend API (`netguard/backends/base.py`), so it cannot tell which one it is
talking to. A GNS3 or Containerlab adapter would be one more class implementing the same interface.

## Results so far

Rule baseline on the 50 scenarios (reproduce with the command above):

| Metric | Baseline |
|---|---|
| Incidents diagnosed exactly | 62 % (single 89 %, compound 0 %, healthy 100 %) |
| Faults located (incidents with faults) | 55 % |
| Service restored to best possible | 62 % |
| Escalated when a technician was needed | 0 % |

The Claude agent's numbers are produced by `python -m netguard.eval.run --engine claude` once an
API key is configured. Sim-vs-real calibration (15 scenarios, `results/calibration.json`): symptoms agree 97 %, baseline diagnosis and recovery agree in 15 of 15.

## Project layout

```
netguard/core/        topology.py (SQU network), controller.py (Dijkstra + ECMP), state.py, render.py (IOS-style text)
netguard/backends/    base.py (Backend API), sim.py, real.py
netguard/faults/      injector.py (7 faults, scenarios, suite), traffic.py (campus traffic profile)
netguard/agent/       claude_agent.py (ReAct loop), tools.py (tool schemas), safety.py, result.py
netguard/baseline/    rules.py (fixed checklist + if/else)
netguard/eval/        run.py, score.py, judge.py, plots.py, calibrate.py
netguard/web/         server.py (FastAPI + WebSocket), static/ (Three.js 3D twin, SVG 2D schematic)
tests/                pytest suite (no API key needed)
docs/                 QA_PREP.md (discussion questions and answers)
DESIGN.md             every design decision and why
```

## Safety

The agent cannot change the network directly. Every action passes through `agent/safety.py`:
an allow-list of six actions, policy checks (golden firewall rules are protected), a 60 % confidence
floor, optional human approval, and an automatic health check that rolls the change back if things
got worse.

Keep the API key in `.env` (it is in `.gitignore`). Never commit it.

Three.js is bundled under `netguard/web/static/vendor/` (MIT licence) so the app works offline.
