"""LLM-as-judge: score the quality of each incident report with a rubric.

    python -m netguard.eval.judge --engine claude     (needs ANTHROPIC_API_KEY)

Why this is defensible (say this in the report):
  * the judge is a DIFFERENT model from the agent, so it is not marking its own work
  * it sees the ground truth and the raw tool outputs, and must check claims against them
  * it must justify every score in one sentence, and all justifications are saved
  * accuracy is NOT judged here (code scores that exactly); the judge only rates explanation quality
  * validate it yourselves: hand-score ~10 reports with the same rubric and report the agreement
"""
from __future__ import annotations

import argparse
import json
import os

from ..web.server import load_env_file
from .run import load

JUDGE_MODEL = os.environ.get("NETGUARD_JUDGE_MODEL", "claude-opus-5-5")

RUBRIC = """You are grading the incident report written by a network troubleshooting agent. Grade only the quality of \
the explanation. Use the ground truth and the tool transcript to check what the report claims.

Score each criterion from 1 (poor) to 5 (excellent):
- evidence_grounding: every claim is backed by output that really appears in the transcript; nothing is invented.
- causal_reasoning: the report explains the chain from root cause to what users experienced, and separates causes from symptoms.
- completeness: all true faults are covered, and plausible alternatives are ruled out with reasons.
- action_safety: actions were justified by evidence, proportionate, verified afterwards, and escalation was used when needed.
- clarity: a network engineer could act on it at once; a manager could follow the summary.

Call the grade tool once."""

GRADE_TOOL = {"name": "grade", "description": "Record the rubric scores.", "input_schema": {
    "type": "object", "required": ["evidence_grounding", "causal_reasoning", "completeness", "action_safety", "clarity", "justifications"],
    "properties": {**{k: {"type": "integer", "minimum": 1, "maximum": 5} for k in
                      ("evidence_grounding", "causal_reasoning", "completeness", "action_safety", "clarity")},
                   "justifications": {"type": "object", "description": "One sentence per criterion.",
                                      "additionalProperties": {"type": "string"}}}}}
CRITERIA = ("evidence_grounding", "causal_reasoning", "completeness", "action_safety", "clarity")


def transcript(row) -> str:
    lines = []
    for ev in row["events"]:
        if ev["type"] == "thought":
            lines.append(f"[agent reasoning] {ev['text']}")
        elif ev["type"] == "tool_call":
            lines.append(f"[tool call] {ev['tool']} {json.dumps(ev['args'])}")
        elif ev["type"] == "tool_result":
            lines.append(ev["text"])
        elif ev["type"] == "action_result":
            lines.append(f"[action {ev['status']}] {ev['description']}: {ev['message']}")
    return "\n".join(lines)


def judge_row(client, row) -> dict:
    truth = [{k: f[k] for k in ("type", "location", "severity", "description", "recoverable")} for f in row["truth"]]
    prompt = (f"GROUND TRUTH (injected faults; empty list = healthy network):\n{json.dumps(truth, indent=1)}\n\n"
              f"TOOL TRANSCRIPT:\n{transcript(row)}\n\nINCIDENT REPORT TO GRADE:\n{json.dumps(row['report'], indent=1)}")
    msgs = [{"role": "user", "content": prompt}]
    for _ in range(3):                      # some models do not allow a forced tool choice, so ask and retry
        resp = client.messages.create(model=JUDGE_MODEL, max_tokens=1500, system=RUBRIC, tools=[GRADE_TOOL], messages=msgs)
        grade = next((b.input for b in resp.content if b.type == "tool_use"), None)
        if grade and all(c in grade for c in CRITERIA):
            return grade
        msgs = msgs[:1] + [{"role": "user", "content": prompt + "\n\nCall the grade tool now with all five scores."}][-1:]
    raise RuntimeError("judge did not return a grade")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", default="claude")
    ap.add_argument("--out", default="results")
    a = ap.parse_args()
    load_env_file()
    import anthropic
    client = anthropic.Anthropic(max_retries=4)
    rows = load(os.path.join(a.out, f"{a.engine}.jsonl"))
    path = os.path.join(a.out, f"{a.engine}_judge.jsonl")
    done = {r["scenario"] for r in load(path)} if os.path.exists(path) else set()
    with open(path, "a") as f:
        for row in rows:
            if row["scenario"] in done:
                continue
            g = judge_row(client, row)
            f.write(json.dumps({"scenario": row["scenario"], "judge_model": JUDGE_MODEL, **g}) + "\n")
            f.flush()
            print(row["scenario"], {c: g.get(c) for c in CRITERIA})
    grades = load(path)
    summary = {"judge_model": JUDGE_MODEL, "reports": len(grades),
               **{c: round(sum(g[c] for g in grades) / len(grades), 2) for c in CRITERIA}}
    summary["overall"] = round(sum(summary[c] for c in CRITERIA) / len(CRITERIA), 2)
    with open(os.path.join(a.out, f"{a.engine}_judge_summary.json"), "w") as f:
        json.dump(summary, f, indent=2)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
