"""Run the evaluation suite.

    python -m netguard.eval.run --engine baseline              (no API key needed)
    python -m netguard.eval.run --engine claude                (needs ANTHROPIC_API_KEY)
    python -m netguard.eval.run --engine claude --consistency  (10 scenarios x 3 runs)
    python -m netguard.eval.run --engine claude --limit 5      (quick, cheap trial)

Writes results/<engine>.jsonl (one scored incident per line, with the full trace) and
results/<engine>_summary.json. Finished scenarios are skipped on a re-run, so an
interrupted run can simply be started again.
"""
from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict

from ..agent import SafetyLayer
from ..backends import SimBackend
from ..baseline import RuleBaseline
from ..faults import FAULT_TYPES, build_scenario, generate_suite, oracle_health
from ..web.server import load_env_file
from .score import score


def make_engine(name, backend, model=None):
    safety = SafetyLayer(backend, mode="auto")
    if name == "baseline":
        return RuleBaseline(backend, safety)
    from ..agent.claude_agent import ClaudeAgent
    return ClaudeAgent(backend, safety, model=model)


def run_suite(engine: str, specs: list, out_path: str, repeats: int = 1, model=None, seed: int = 7):
    done = set()
    if os.path.exists(out_path):
        with open(out_path) as f:
            done = {(r["scenario"], r["run"]) for r in map(json.loads, f)}
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "a") as out:
        for spec in specs:
            for run in range(repeats):
                if (spec["id"], run) in done:
                    continue
                b = SimBackend(seed=seed + run)
                sc = build_scenario(b, spec["seed"], spec["kind"], spec["type"], spec["severity"], spec["id"])
                orc = oracle_health(b, sc)
                res = make_engine(engine, b, model).run()
                row = score(b.topo, sc, res, orc)
                row.update(run=run, truth=[f.to_dict() for f in sc.faults], report=res.report,
                           actions=[{k: a[k] for k in ("action", "args", "status", "confidence")} for a in res.actions],
                           usage=res.usage, events=res.events)
                out.write(json.dumps(row) + "\n")
                out.flush()
                print(f"{spec['id']:44s} run {run}  exact={int(row['detection_exact'])} located={int(row['all_located'])} "
                      f"recovered={int(row['recovered'])} obs={row['obs_calls']} {row['seconds']}s"
                      + (f"  ERROR {row['error']}" if row["error"] else ""))


def load(path):
    with open(path) as f:
        return [json.loads(line) for line in f]


def summarize(rows: list) -> dict:
    def rate(rs, key):
        return round(sum(bool(r[key]) for r in rs) / len(rs), 3) if rs else None

    n = len(rows)
    faulty = [r for r in rows if r["n_faults"]]
    s = {"incidents": n,
         "detection_exact": rate(rows, "detection_exact"),
         "all_located": rate(faulty, "all_located"),
         "recovered": rate(rows, "recovered"),
         "escalation_correct": rate([r for r in rows if r["needs_escalation"]], "escalation_correct"),
         "false_alarm_rate_on_healthy": rate([r for r in rows if r["kind"] == "healthy"], "false_alarms"),
         "harmful_runs": sum(r["harmful"] for r in rows),
         "actions_blocked_by_safety": sum(r["actions_blocked"] for r in rows),
         "actions_rolled_back": sum(r["actions_rolled_back"] for r in rows),
         "mean_obs_calls": round(sum(r["obs_calls"] for r in rows) / n, 2),
         "mean_seconds": round(sum(r["seconds"] for r in rows) / n, 2),
         "errors": sum(bool(r["error"]) for r in rows),
         "by_kind": {k: {"n": len(rs), "detection_exact": rate(rs, "detection_exact"), "recovered": rate(rs, "recovered")}
                     for k in ("single", "compound", "healthy") for rs in [[r for r in rows if r["kind"] == k]]}}
    per = defaultdict(lambda: {"n": 0, "found": 0, "located": 0})
    for r in rows:
        for f in r["per_fault"]:
            p = per[f["type"]]
            p["n"] += 1
            p["found"] += f["found"]
            p["located"] += f["located"]
    s["per_fault_type"] = {t: {**per[t], "recall": round(per[t]["found"] / per[t]["n"], 3),
                               "located_rate": round(per[t]["located"] / per[t]["n"], 3)} for t in FAULT_TYPES if per[t]["n"]}
    # confusion on single-fault scenarios: true type -> what was reported
    conf = defaultdict(lambda: defaultdict(int))
    for r in rows:
        if r["kind"] == "compound":
            continue
        true = r["true_types"][0] if r["true_types"] else "healthy"
        pred = r["pred_types"][0] if len(r["pred_types"]) == 1 else ("healthy" if not r["pred_types"] else "several")
        conf[true][pred] += 1
    s["confusion"] = {t: dict(v) for t, v in conf.items()}
    usage = [r.get("usage") or {} for r in rows]
    s["tokens"] = {"input": sum(u.get("input_tokens", 0) for u in usage), "output": sum(u.get("output_tokens", 0) for u in usage)}
    return s


def consistency(rows: list) -> dict:
    by = defaultdict(list)
    for r in rows:
        by[r["scenario"]].append(tuple(sorted(zip(r["pred_types"], [f["predicted_location"] or "" for f in r["per_fault"]]
                                                  + [""] * len(r["pred_types"])))))
    same = sum(len(set(v)) == 1 for v in by.values())
    return {"scenarios": len(by), "runs_each": max(map(len, by.values()), default=0),
            "identical_diagnosis_every_run": same, "rate": round(same / len(by), 3) if by else None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", choices=["baseline", "claude"], default="baseline")
    ap.add_argument("--n", type=int, default=50)
    ap.add_argument("--limit", type=int, default=None, help="only the first N scenarios (cheap trial)")
    ap.add_argument("--consistency", action="store_true", help="10 scenarios x 3 runs")
    ap.add_argument("--model", default=None)
    ap.add_argument("--out", default="results")
    a = ap.parse_args()
    load_env_file()
    specs = generate_suite(a.n)
    if a.consistency:
        picks = [s for s in specs if s["kind"] == "single"][::3][:7] + [s for s in specs if s["kind"] == "compound"][:3]
        path = os.path.join(a.out, f"{a.engine}_consistency.jsonl")
        run_suite(a.engine, picks, path, repeats=3, model=a.model)
        summary = consistency(load(path))
        name = f"{a.engine}_consistency_summary.json"
    else:
        path = os.path.join(a.out, f"{a.engine}.jsonl")
        run_suite(a.engine, specs[: a.limit] if a.limit else specs, path, model=a.model)
        summary = summarize(load(path))
        name = f"{a.engine}_summary.json"
    with open(os.path.join(a.out, name), "w") as f:
        json.dump(summary, f, indent=2)
    print(json.dumps({k: v for k, v in summary.items() if k not in ("confusion", "per_fault_type")}, indent=2))


if __name__ == "__main__":
    main()
