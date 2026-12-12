# NetGuard: discussion Q&A prep

Short model answers to the questions an instructor is most likely to ask. Learn the idea, then say
it in your own words.

## The big picture

**Q1. What does NetGuard do, in one sentence?**
It is an AI agent that troubleshoots a virtual campus network: it runs diagnostic commands, finds
what failed and where, explains why, and applies a safe fix.

**Q2. Why is it an "agent" and not a classifier?**
A classifier gets a fixed set of measurements and outputs a label. NetGuard decides *which test to
run next* based on what it has seen so far (the ReAct loop: reason, act, observe), and it can act on
the network. The fault is never given to it; it has to investigate.

**Q3. What is new compared with a rule-based script?**
Rules run a fixed checklist and stop at the first match. That works for one obvious fault (89 % of
our single-fault cases) but finds none of the compound incidents, cannot tell a filter from a dead
service unless someone wrote that rule, and never escalates. The agent adapts its tests, handles
several faults, and explains itself.

## Network layer

**Q4. How are the routing tables built?**
A controller builds a graph of routers and live links and runs Dijkstra's shortest-path algorithm
with OSPF costs (100 Mbps / bandwidth). Each router gets the next hop towards every prefix. This is
what OSPF computes, done centrally like an SDN controller.

**Q5. If Dijkstra never produces loops, how can a routing loop exist?**
Dijkstra gives loop-free paths only if every router follows it. A static route has a lower
administrative distance (1) than OSPF (110), so it overrides the computed route. Two routers with
wrong static routes pointing at each other bounce the packet until its TTL reaches zero.

**Q6. What stops a looping packet from circulating forever?**
TTL. Every router decrements it; at zero the router drops the packet and sends ICMP "time exceeded".
Traceroute uses the same mechanism on purpose (TTL = 1, 2, 3, ...) to list the hops, which is why a
loop shows up as the same two routers repeating.

**Q7. The R1-R2 link fails. Which path does H1 take to WEB after a reroute?**
R1 -> R3 -> R4, cost 2. The path over the diagonal (R1 -> R3 -> R2 -> R4) costs 1 + 10 + 1 = 12, so
Dijkstra does not choose it.

**Q8. What is ECMP and what does it change for troubleshooting?**
Equal-cost multipath: when two next hops have the same cost, the router keeps both and hashes each
flow onto one. So two PCs in the same room can take different paths, and a fault on one path hits
only some users. The agent is told to test from more than one host.

**Q9. Why /30 between routers?**
A point-to-point link needs two addresses. A /30 has four (network, two hosts, broadcast), so
nothing is wasted.

**Q10. Why does traffic fail after a link dies, if another path exists?**
The router next to the dead link notices and stops using it, but routers further away still hold
routes that lead to it. Until the controller recomputes (`reroute`), some flows hit a router with no
valid next hop and get "network unreachable" (`!N`).

## Application and transport

**Q11. Ping to the web server works but the website does not open. What do you check?**
Ping proves layer 3 is fine. Then: does the name resolve (DNS)? If yes, what does the TCP connection
do? "Connection refused" means the host answered with a reset: nothing listens on port 80 (service
down). "Timed out" means no answer at all: something on the path is dropping the packets (firewall).

**Q12. Ping by IP works but by name fails. Where is the fault?**
DNS. Either the resolver is down (query refused), unreachable or filtered (timeout), or it returns a
wrong address. Testing the backup server directly separates "DNS1 is broken" from "DNS is blocked".

**Q13. How do you tell a dead DNS service from a firewall blocking DNS?**
A dead service answers with ICMP port unreachable, so the lookup fails immediately with "refused".
A filter silently drops the query, so it times out, and both DNS servers behind the filter fail.

## Performance

**Q14. How do you model delay and loss?**
Each link direction is an M/M/1/K queue: Poisson arrivals, exponential service, one server, a buffer
of K packets. With rho = load / capacity, delay grows sharply as rho approaches 1, and above 1 the
buffer overflows so the loss rate approaches 1 - 1/rho. Example: 200 Mbps offered to a 100 Mbps
link loses about half the packets.

**Q15. Why M/M/1/K and not plain M/M/1?**
M/M/1 assumes an infinite buffer, so at rho >= 1 its delay is infinite and it never loses a packet.
Real routers have finite buffers: delay saturates and packets are dropped. M/M/1/K gives both.

**Q16. How does the agent fix congestion?**
It finds the saturated interface (load near 100 % with output drops), asks that router for its top
talkers, and rate-limits the offending host. It reports the saturated link as the location and the
host as the cause.

## The AI part

**Q17. How does Claude "use" ping?**
Through tool calling. We describe each tool in JSON (name, purpose, parameters). Claude replies with
a request such as `traceroute(src=H1, dst=WEB)`; our code runs it and sends the text back. Claude
never has direct access to the network, only to these functions.

**Q18. How do you know the explanation is true and not made up?**
Three ways. The report must quote tool output as evidence. Accuracy is scored by code against the
injected faults, not by the model. And a second, different model grades each report against the
transcript with a rubric, with a written justification per score; we hand-check a sample.

**Q19. LLMs are not deterministic. Is that a problem?**
It is a limit we measure rather than hide: temperature 0, and 10 scenarios are run three times to
report how often the diagnosis is identical.

**Q20. What if the AI is wrong and breaks the network?**
It cannot act freely. Only six actions exist; golden firewall rules are protected; below 60 %
confidence actions are refused; in Approve mode a human confirms each one; and after every change a
health check runs from all PCs and the change is rolled back automatically if things got worse.

**Q21. When does the agent escalate to a human?**
When the fault is physical (cut cable, dead router: nothing can be fixed remotely), when it is not
confident, or when service is still degraded after its actions.

## Methodology

**Q22. Is the simulation realistic?**
We built the same network twice: once as a simulator and once from Linux kernel namespaces with real
packets. The same faults are injected in both and the symptoms and diagnoses are compared
(`results/calibration.json`). Where they differ we say so (ECMP hashing, small pings under congestion).

**Q23. Why not GNS3 or Packet Tracer?**
Packet Tracer is closed and cannot be automated or modified legally. GNS3 is open but heavy: it
needs a VM and router images. Linux namespaces give real kernel networking with no VM, and the
agent's backend interface means a GNS3 adapter could be added without changing the agent.

**Q24. What would you do next?**
Run real OSPF (FRRouting) so the network heals itself and the agent only handles what OSPF cannot;
more fault types (MTU, duplicate IP, flapping links); IPv6; telemetry instead of polling.

**Q25. How does this connect to resilient network design?**
Every recovery relies on redundancy that was designed in: a second path (mesh), a second DNS server,
a controller that can recompute. The experiments show which failures the design survives (core link,
transit router) and which it does not (a single uplink or edge router isolates a whole LAN).
