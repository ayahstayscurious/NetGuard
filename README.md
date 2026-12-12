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

## Results

50 scenarios on the simulator (28 single, 16 compound, 6 healthy). Agent: `claude-sonnet-5-5`, temperature 0,
run on 12 December 2026. Reproduce with the commands above; raw traces are in `results/`.

| Metric | NetGuard agent | Rule baseline |
|---|---|---|
| Incidents diagnosed exactly | **96 %** | 62 % |
| ... single fault (28) | 100 % | 89 % |
| ... compound, 2-3 faults (16) | 88 % | 0 % |
| ... healthy, no false alarm (6) | 100 % | 100 % |
| All faults located (44 incidents with faults) | 93 % | 55 % |
| Service restored to best possible | 94 % | 62 % |
| Escalated correctly when a technician is needed (14) | 93 % | 0 % |
| Runs that made the network worse | 0 | 0 |
| Observations per incident (budget 15) | 11.7 | 12.4 |
| Time per incident | 22 s | under 0.1 s |

- **Consistency**: 10 scenarios run 3 times each; 8 of 10 gave the identical diagnosis every time.
- **Explanation quality** (judge `claude-opus-5-5`, 1-5 scale, 50 reports): evidence grounding 3.8, causal reasoning 4.2,
  completeness 4.1, action safety 4.5, clarity 4.7; overall 4.2. The weakest point is grounding: some reports
  mention details that were never tested (for example "ping worked" when no ping was run).
- **Agent misses**: a redundant-link failure hidden behind a firewall fault (S43), a one-LAN firewall rule next to
  congestion (S49), a loop located at one router instead of the link (S27), and one reroute that left a stale path (S15).
- **Safety layer**: 3 actions were rolled back in two compound scenarios. All three were correct actions undone
  because ping loss is noisy under congestion; the agent retried and still recovered. The rollback rule has since
  been changed to weigh availability first (`agent/safety.py`); the numbers above predate that change.
- **Sim vs real** (15 scenarios, `results/calibration.json`): symptoms agree 97 %; baseline diagnosis and recovery agree 15 of 15.
- Cost of the full agent run: about 0.75 M input and 0.15 M output tokens.

Figures: `results/figures/`.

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
DESIGN.md             every design decision and why
```

## Safety

The agent cannot change the network directly. Every action passes through `agent/safety.py`:
an allow-list of six actions, policy checks (golden firewall rules are protected), a 60 % confidence
floor, optional human approval, and an automatic health check that rolls the change back if things
got worse.

Keep the API key in `.env` (it is in `.gitignore`). Never commit it.

Three.js is bundled under `netguard/web/static/vendor/` (MIT licence) so the app works offline.

## Online demo (GitHub Pages)

`python tools/build_pages.py site` builds a server-free demo that plays the recorded sessions in the browser
(3D/2D view, agent console, incident report). The published copy lives on the `gh-pages` branch.
To inject faults or run the agent live, run NetGuard locally with `python run.py`.
