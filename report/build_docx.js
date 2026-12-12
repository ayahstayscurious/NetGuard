// Builds the Word version of the report (same text as report.tex). Run: node build_docx.js
const fs = require("fs");
const path = require("path");
const { Document, Packer, Paragraph, TextRun, ImageRun, Table, TableRow, TableCell, WidthType, AlignmentType, HeadingLevel,
        BorderStyle, LevelFormat, PageBreak, Footer, PageNumber, ShadingType } = require("docx");

const IMG = path.join(__dirname, "..", "docs", "img");
const FIG = path.join(__dirname, "..", "results", "figures");
const TEAL = "0E7C8C", INK = "14232B", SOFT = "51626B", FONT = "Arial";
const W = 9026;                                         // usable width on A4 with 1 inch margins, in DXA

const p = (text, o = {}) => new Paragraph({ spacing: { after: 140, line: 300 }, ...o,
  children: Array.isArray(text) ? text : [new TextRun({ text, font: FONT, size: 22, color: INK })] });
const r = (text, o = {}) => new TextRun({ text, font: FONT, size: 22, color: INK, ...o });
const h1 = (text) => new Paragraph({ heading: HeadingLevel.HEADING_1, children: [new TextRun({ text })] });
const h2 = (text) => new Paragraph({ heading: HeadingLevel.HEADING_2, children: [new TextRun({ text })] });
const bullet = (children) => new Paragraph({ numbering: { reference: "bullets", level: 0 }, spacing: { after: 80, line: 300 },
  children: Array.isArray(children) ? children : [r(children)] });
const centre = (text, o = {}) => new Paragraph({ alignment: AlignmentType.CENTER, spacing: { after: 60 }, children: [r(text, o)] });
const image = (file, w, h, alt) => new Paragraph({ alignment: AlignmentType.CENTER, spacing: { before: 120, after: 60 }, keepNext: true,
  children: [new ImageRun({ type: "png", data: fs.readFileSync(file), transformation: { width: w, height: h },
                            altText: { title: alt, description: alt, name: alt } })] });
const caption = (label, text) => new Paragraph({ alignment: AlignmentType.CENTER, spacing: { after: 200 },
  children: [r(label + " ", { bold: true, color: TEAL, size: 19 }), r(text, { size: 19, color: SOFT })] });

const thin = { style: BorderStyle.SINGLE, size: 4, color: "CFDDE0" };
const none = { style: BorderStyle.NONE, size: 0, color: "FFFFFF" };
function table(widths, rows, boldCols = []) {
  const total = widths.reduce((a, b) => a + b, 0);
  return new Table({ width: { size: total, type: WidthType.DXA }, columnWidths: widths, alignment: AlignmentType.CENTER,
    rows: rows.map((cells, i) => new TableRow({ tableHeader: i === 0, children: cells.map((c, j) => new TableCell({
      width: { size: widths[j], type: WidthType.DXA },
      margins: { top: 70, bottom: 70, left: 100, right: 100 },
      shading: i === 0 ? { type: ShadingType.CLEAR, fill: "E7F1F2", color: "auto" } : undefined,
      borders: { top: i === 0 ? thin : none, bottom: thin, left: none, right: none },
      children: [new Paragraph({ alignment: j > 0 && boldCols.length ? AlignmentType.CENTER : AlignmentType.LEFT,
        children: [r(c, { size: 20, bold: i === 0 || (boldCols.includes(j) && i > 0) })] })] })) })) });
}

const title = [
  centre("Sultan Qaboos University", { size: 26 }), centre("College of Engineering", { size: 26 }),
  centre("Department of Electrical and Computer Engineering", { size: 26 }),
  new Paragraph({ spacing: { before: 400 }, children: [] }),
  centre("ECCE 4242: Introduction to Computer Networks", { size: 26 }), centre("Course Project, Fall 2026", { size: 26 }),
  new Paragraph({ spacing: { before: 500, after: 200 }, alignment: AlignmentType.CENTER,
    border: { top: { style: BorderStyle.SINGLE, size: 12, color: TEAL, space: 14 } },
    children: [r("NetGuard", { size: 64, bold: true })] }),
  new Paragraph({ alignment: AlignmentType.CENTER, spacing: { after: 300 },
    border: { bottom: { style: BorderStyle.SINGLE, size: 12, color: TEAL, space: 14 } },
    children: [r("An Explainable AI Agent for Network Fault Detection and Resilient Network Design", { size: 30 })] }),
  image(path.join(IMG, "ui-3d-healthy-crop.png"), 430, 280, "NetGuard's 3D view of the campus network"),
  new Paragraph({ spacing: { before: 200 }, children: [] }),
  table([3600, 1800], [["Team member", "Student ID"], ["Ayah Ahmed Alshanfari", "144605"], ["Dana AlKhanjari", "145203"],
    ["Jeenan Al Hashemi", "145253"], ["Weaam Al-Abdulsalam", "142541"], ["Fatima Abdullah Ba-Omar", "138178"]]),
  new Paragraph({ spacing: { before: 300 }, alignment: AlignmentType.CENTER, children: [r("Instructor: Dr. Mohamed Saeed Darweesh", { size: 26 })] }),
  new Paragraph({ children: [new PageBreak()] }),
];

const body = [
  h1("1  Introduction"),
  p("When a network stops working, an engineer usually runs a few commands such as ping and traceroute, reads the output, and works out what went wrong. This takes time and experience. A fixed script is faster, but it only finds the problems it was written for."),
  p([r("In this project we built "), r("NetGuard", { bold: true }), r(", an AI agent that troubleshoots a network the way an engineer does. We break a virtual campus network on purpose, and the agent has to find the fault, say where it is, explain why, and fix it safely. The agent is never told what we broke.")]),
  p("Everything is virtual. NetGuard does not touch the university's real network."),

  h1("2  Our Network"),
  p("We designed a small campus network based on three SQU buildings (Figure 1): the College of Engineering, the Main Library and the Data Center. The Data Center has a web server and two DNS servers."),
  image(path.join(IMG, "ui-2d-healthy-crop.png"), 500, 326, "The campus network in the 2D view"),
  caption("Figure 1:", "The campus network in NetGuard's 2D view."),
  p("The main design points are:"),
  bullet("Each building has its own LAN with a /24 subnet. Links between routers use /30 subnets."),
  bullet("Four routers connect the LANs. Routes are calculated with Dijkstra's shortest-path algorithm using OSPF-style link costs."),
  bullet("There is more than one path between the buildings, and a backup DNS server. This redundancy is what allows the network to recover from a failure."),
  p("We built the network in two ways: as a simulator in Python, and as a real network using Linux network namespaces, where the pings and DNS queries are real packets. We used the simulator for our experiments and the Linux version to check that the simulator behaves realistically.", { spacing: { before: 120, after: 140, line: 300 } }),

  h1("3  How NetGuard Works"),
  p("Figure 2 shows the main parts of the system."),
  image(path.join(IMG, "architecture.png"), 540, 224, "The main parts of NetGuard"),
  caption("Figure 2:", "The main parts of NetGuard."),
  h2("3.1  Faults"),
  p("We can inject seven types of fault (Table 1), one at a time or several together."),
  caption("Table 1:", "The faults we inject and how each one shows up."),
  table([2400, 6000], [["Fault", "How it shows up"], ["Link failure", "An interface is down and traceroute stops"],
    ["Router failure", "The router does not respond"], ["Congestion", "A link is overloaded; high delay and packet loss"],
    ["DNS failure", "Ping by IP address works, but by name it fails"], ["Web server down", "Ping works, but the web connection is refused"],
    ["Firewall block", "Ping works, but the web or DNS connection times out"], ["Routing loop", "Traceroute shows the same two routers repeating"]]),
  h2("3.2  The agent"),
  p("The agent uses an AI language model (Claude). It works in a loop: it thinks about what to test, runs one command, reads the result, and decides the next step. The commands are the ones we use in the course: ping, traceroute, nslookup, curl, and show commands for routing tables, interfaces and firewall rules. At the end it writes a short incident report with the fault, its location, the evidence, and what it did."),
  h2("3.3  Safety"),
  p("The agent cannot change the network directly. It can only request a small set of actions, such as rerouting traffic or restarting a service. Each request is checked first, and a person can be asked to approve it. After every change the system tests the network again, and if things got worse the change is undone automatically."),

  h1("4  The Application"),
  p("We built a web application to control and watch everything (Figure 3). It shows the network in 3D or 2D. We can break a device or a link by clicking on it, start the agent, and follow its reasoning and commands live."),
  image(path.join(IMG, "ui-agent-report.png"), 600, 338, "NetGuard after solving an incident with two faults"),
  caption("Figure 3:", "NetGuard after solving an incident with two faults: a cut link (red) and a stopped web service. The agent's steps are on the right and its report is at the bottom."),
  p("In the example in Figure 3, the agent found the cut link between R3 and R4 and rerouted the traffic. It then noticed that the web page was still refused, restarted the web service, and confirmed that the page loaded. This took 23 seconds."),

  h1("5  Testing and Results"),
  p("We tested NetGuard on 50 scenarios: 28 with one fault, 16 with two or three faults at the same time, and 6 with no fault. Since we injected the faults ourselves, we could check every answer automatically. For comparison we also wrote a simple rule-based script that runs a fixed checklist of tests."),
  caption("Table 2:", "Results on the 50 scenarios."),
  table([4400, 2000, 2200], [["", "NetGuard agent", "Rule-based script"], ["Correct diagnosis, all scenarios", "96 %", "62 %"],
    ["Correct diagnosis, one fault", "100 %", "89 %"], ["Correct diagnosis, two or three faults", "88 %", "0 %"],
    ["Fault location correct", "93 %", "55 %"], ["Service restored", "94 %", "62 %"]], [1]),
  image(path.join(FIG, "accuracy_by_kind.png"), 400, 230, "Correct diagnoses by type of scenario"),
  caption("Figure 4:", "Correct diagnoses by type of scenario."),
  p("The main points from Table 2 and Figure 4 are:"),
  bullet("Both methods work well when there is a single fault."),
  bullet("With two or three faults, the script fails because it stops at the first problem it finds. The agent keeps checking and solved 88 % of these cases."),
  bullet("The agent gave no false alarm on the healthy networks, and it never made the network worse."),
  bullet("When we repeated the same faults on the real Linux network, the symptoms matched the simulator in 97 % of the checks."),

  h1("6  Conclusion"),
  p("NetGuard shows that an AI agent using standard networking commands can find faults in a network, explain them, and fix them safely. It diagnosed 96 % of our scenarios correctly, compared with 62 % for a rule-based script, and it handled most of the cases with several faults at once. The recoveries were possible because the network was designed with backup paths and a backup DNS server."),
  p("The agent is not perfect: it missed one fault in two of the multi-fault scenarios, and it needs an internet connection. In the future we would like to add more fault types and connect the agent to a larger network in GNS3."),
  p("The source code and results are submitted with this report."),
];

const doc = new Document({
  creator: "NetGuard team", title: "NetGuard course project report",
  styles: {
    default: {
      document: { run: { font: FONT, size: 22, color: INK } },
      heading1: { run: { font: FONT, size: 30, bold: true, color: TEAL }, paragraph: { spacing: { before: 320, after: 140 }, keepNext: true } },
      heading2: { run: { font: FONT, size: 24, bold: true, color: INK }, paragraph: { spacing: { before: 220, after: 100 }, keepNext: true } },
    },
  },
  numbering: { config: [{ reference: "bullets", levels: [{ level: 0, format: LevelFormat.BULLET, text: "•", alignment: AlignmentType.LEFT,
    style: { paragraph: { indent: { left: 500, hanging: 260 } } } }] }] },
  sections: [{
    properties: { page: { margin: { top: 1300, bottom: 1300, left: 1440, right: 1440 } } },
    footers: { default: new Footer({ children: [new Paragraph({ alignment: AlignmentType.CENTER,
      children: [new TextRun({ children: [PageNumber.CURRENT], font: FONT, size: 18, color: SOFT })] })] }) },
    children: [...title, ...body],
  }],
});
Packer.toBuffer(doc).then((buf) => { fs.writeFileSync(path.join(__dirname, "report.docx"), buf); console.log("written report.docx"); });
