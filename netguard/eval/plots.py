"""Figures for the report, drawn from results/*.jsonl.

    python -m netguard.eval.plots            -> results/figures/*.png

Works with the baseline alone; the agent's bars appear once results/claude.jsonl exists.
"""
from __future__ import annotations

import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from ..faults import FAULT_TYPES  # noqa: E402
from .run import load, summarize  # noqa: E402

COLORS = {"claude": "#257de0", "baseline": "#f47230"}       # fixed colour per engine in every figure
NAMES = {"claude": "NetGuard agent (Claude)", "baseline": "Rule baseline"}
INK, MUTED, GRID = "#191919", "#666666", "#e6e6e6"
plt.rcParams.update({"font.size": 10, "axes.edgecolor": GRID, "axes.labelcolor": MUTED, "text.color": INK,
                     "xtick.color": MUTED, "ytick.color": MUTED, "axes.spines.top": False, "axes.spines.right": False,
                     "figure.dpi": 160, "savefig.bbox": "tight"})


def _bars(ax, labels, series, ylabel, pct=True):
    """Grouped bars: one colour per engine, value printed on each bar."""
    n = len(series)
    width = 0.8 / n
    for k, (engine, values) in enumerate(series.items()):
        xs = [i - 0.4 + width * (k + 0.5) for i in range(len(labels))]
        bars = ax.bar(xs, values, width * 0.9, color=COLORS[engine], label=NAMES[engine])
        for b, v in zip(bars, values):
            ax.text(b.get_x() + b.get_width() / 2, v, f"{v:.0f}%" if pct else f"{v:.1f}", ha="center", va="bottom",
                    fontsize=8, color=INK)
    ax.set_xticks(range(len(labels)), labels)
    ax.set_ylabel(ylabel)
    if pct:
        ax.set_ylim(0, 112)
        ax.set_yticks([0, 25, 50, 75, 100])
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    if n == 1:
        ax.set_title(NAMES[next(iter(series))], fontsize=10, loc="left")
    if n > 1:
        ax.legend(frameon=False, loc="upper center", bbox_to_anchor=(0.5, 1.14), ncol=n)


def main(out="results"):
    data = {e: load(os.path.join(out, f"{e}.jsonl")) for e in ("claude", "baseline")
            if os.path.exists(os.path.join(out, f"{e}.jsonl"))}
    if not data:
        raise SystemExit("no results yet: run  python -m netguard.eval.run --engine baseline")
    S = {e: summarize(rows) for e, rows in data.items()}
    figs = os.path.join(out, "figures")
    os.makedirs(figs, exist_ok=True)
    p = lambda v: 100 * (v or 0)  # noqa: E731

    fig, ax = plt.subplots(figsize=(7, 3.4))
    _bars(ax, ["Single fault", "Compound\n(2-3 faults)", "Healthy\n(no fault)", "All 50"],
          {e: [p(s["by_kind"]["single"]["detection_exact"]), p(s["by_kind"]["compound"]["detection_exact"]),
               p(s["by_kind"]["healthy"]["detection_exact"]), p(s["detection_exact"])] for e, s in S.items()},
          "Incidents diagnosed exactly (%)")
    fig.savefig(os.path.join(figs, "accuracy_by_kind.png")); plt.close(fig)

    fig, ax = plt.subplots(figsize=(8.5, 3.4))
    short = [t.replace("_", "\n") for t in FAULT_TYPES]
    _bars(ax, short, {e: [p(s["per_fault_type"].get(t, {}).get("located_rate")) for t in FAULT_TYPES] for e, s in S.items()},
          "Faults found and correctly located (%)")
    fig.savefig(os.path.join(figs, "located_by_fault_type.png")); plt.close(fig)

    fig, ax = plt.subplots(figsize=(6, 3.4))
    _bars(ax, ["Service restored\nto best possible", "Escalated when\na technician is needed"],
          {e: [p(s["recovered"]), p(s["escalation_correct"])] for e, s in S.items()}, "Incidents (%)")
    fig.savefig(os.path.join(figs, "recovery.png")); plt.close(fig)

    # availability before -> after, per engine (same y axis, one panel each: no dual axis)
    fig, axes = plt.subplots(1, len(data), figsize=(4.2 * len(data), 3.2), sharey=True, squeeze=False)
    for ax, (e, rows) in zip(axes[0], data.items()):
        faulty = [r for r in rows if r["n_faults"]]
        vals = [100 * sum(r[k] for r in faulty) / len(faulty) for k in ("availability_before", "availability_after", "availability_oracle")]
        bars = ax.bar(["Before", "After", "Best\npossible"], vals, 0.6, color=[GRID, COLORS[e], MUTED])
        for b, v in zip(bars, vals):
            ax.text(b.get_x() + b.get_width() / 2, v, f"{v:.0f}%", ha="center", va="bottom", fontsize=9)
        ax.set_title(NAMES[e], fontsize=10)
        ax.set_ylim(0, 112); ax.grid(axis="y", color=GRID, linewidth=0.8); ax.set_axisbelow(True)
    axes[0][0].set_ylabel("Mean service availability (%)")
    fig.savefig(os.path.join(figs, "availability_before_after.png")); plt.close(fig)

    # confusion matrix per engine (single-fault and healthy scenarios)
    labels = FAULT_TYPES + ["healthy"]
    cols = labels + ["several"]
    for e, s in S.items():
        fig, ax = plt.subplots(figsize=(7.2, 5))
        m = [[s["confusion"].get(t, {}).get(c, 0) for c in cols] for t in labels]
        ax.imshow(m, cmap="Blues", vmin=0, vmax=max(max(r) for r in m) or 1)
        for i, row in enumerate(m):
            for j, v in enumerate(row):
                if v:
                    ax.text(j, i, v, ha="center", va="center", color="white" if v >= 3 else INK, fontsize=9)
        ax.set_xticks(range(len(cols)), [c.replace("_", "\n") for c in cols], fontsize=7)
        ax.set_yticks(range(len(labels)), labels, fontsize=8)
        ax.set_xlabel("Reported by the engine"); ax.set_ylabel("Injected (ground truth)")
        ax.set_title(f"{NAMES[e]}: single-fault and healthy scenarios", fontsize=10)
        fig.savefig(os.path.join(figs, f"confusion_{e}.png")); plt.close(fig)
    print("figures written to", figs)


if __name__ == "__main__":
    main()
