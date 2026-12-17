"""Rebuild Figures 1–5 from the original single-pod runs and two repeat batches."""

import json
from pathlib import Path

import matplotlib
import numpy as np

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from vpaexp.metrics import latencies, oom_kill_times, summarize
from vpaexp.records import load_run

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
FIGURES = ROOT / "docs/figures"
WORKLOADS = {"matmul": "Matmul", "pagerank": "PageRank",
             "pointer_chase": "Pointer chase", "stream": "STREAM"}
POLICIES = ["Static", "Default", "Tune-1", "Tune-2", "Tune-3"]
BATCHES = ["Original", "rep-001", "rep-002"]


def paths(workload, policy):
    original = RESULTS / "analysis_data" / workload / policy.lower() / "target"
    yield original
    if policy == "Static":
        return
    ref = json.loads((original / "run.json").read_text())
    keys = ("setting", "allocation", "vpa_flags", "payload", "schedule_hash",
            "replay_duration_s", "calibration")
    for batch in BATCHES[1:]:
        campaign = RESULTS / "analysis-repeats" / batch / "full/campaign"
        matches = []
        for summary in (campaign / ref["workload"]["name"]).glob("runs/*/target/summary.json"):
            if not json.loads(summary.read_text())["valid"]:
                continue
            meta = json.loads((summary.parent / "run.json").read_text())
            if all(meta[key] == ref[key] for key in keys):
                matches.append(summary.parent)
        if len(matches) != 1:
            raise ValueError(f"{batch} {workload} {policy}: {len(matches)} matching runs")
        yield matches[0]


def measure(path):
    run = load_run(path)
    summary = summarize(run)["whole"]
    if summary["sent"] != 10717 or summary["timeout"] or run.meta["replay_duration_s"] != 3600:
        raise ValueError(f"Unexpected replay or timeouts in {path}")
    times = oom_kill_times(run) - run.t0
    early = np.count_nonzero((times > 0) & (times <= 300))
    kills = summary["oom_kills"]
    return dict(utilization=100 * summary["util_mem"], kills=kills,
                early=100 * early / kills if kills else np.nan,
                errors=100 * summary["error_rate"], p99=summary["p99_s"],
                p9999=np.percentile(latencies(run)[1], 99.99, method="linear"))


# Each panel has a zero-based bar scale and a separate column of aligned values.
# Coordinates for the shared row labels are in figure fractions.
def plot(data, metric, label, maximum, decimals):
    fig, axes = plt.subplots(1, 4, figsize=(7.0, 3.05))
    fig.subplots_adjust(left=.195, right=.927, top=.827, bottom=.105, wspace=.62)
    rows = [(0, "Static", 0)]
    for i, policy in enumerate(POLICIES[1:]):
        rows.extend((1.45 + 3.5 * i + j, policy, j) for j in range(3))

    ink, blue, gray = "#172532", "#21628A", "#505962"
    fig.text(.005, .95, label, fontsize=10, weight="bold", va="center")
    for x, name in [(0.005, "Policy"), (.099, "Replay")]:
        fig.text(x, .858, name, weight="bold", va="center")
    for ax, (workload, title) in zip(axes, WORKLOADS.items()):
        limit = maximum[workload] if isinstance(maximum, dict) else maximum
        ax.set_ylim(14.55, -.55)
        ax.set_xlim(0, limit)
        ax.set_title(title, fontsize=9, weight="bold", pad=4, loc="left")
        ax.set_yticks([])
        ax.set_xticks([0, limit / 2, limit], ["0", f"{limit / 2:g}", f"{limit:g}"])
        ax.tick_params(length=0, pad=3)
        ax.spines[:].set_visible(False)
        ax.set_axisbelow(True)
        ax.grid(axis="x", color="#C8D0D6", lw=.5)
        for y, policy, batch in rows:
            value = data[workload, policy][batch][metric]
            static = policy == "Static"
            color = gray if static else blue
            if metric == "early":
                ax.barh(y, 100, height=.65, color="#DFE5E9")
            ax.barh(y, value, height=.65, color=color)
            digits = decimals[workload] if isinstance(decimals, dict) else decimals
            ax.text(1.445, y, f"{value:.{digits}f}", transform=ax.get_yaxis_transform(),
                    ha="right", va="center", color=ink)
            if ax is axes[0]:
                pos = fig.transFigure.inverted().transform(ax.transData.transform((0, y)))[1]
                if not batch:
                    fig.text(.005, pos, policy, va="center", weight="bold")
                fig.text(.099, pos, "Single" if static else BATCHES[batch], va="center")
        if metric == "early":
            ax.axvline(100/12, color="#171717", lw=.85, ls=(0, (3, 1.5)))
        else:
            ax.axvline(data[workload, "Static"][0][metric], color="#111111",
                       lw=.96, ls=(0, (3, 1.5)))
    for y in [.905, .827, .105] + [.827 - (v+.55)*.722/15.1 for v in (.73, 4.2, 7.7, 11.2)]:
        fig.add_artist(plt.Line2D([.005, .995], [y, y], transform=fig.transFigure,
                                 color="#AAB5BC", lw=.5))
    key = "8.3% of the hour" if metric == "early" else "Static reference"
    fig.add_artist(plt.Line2D([.78, .818], [.95, .95], transform=fig.transFigure,
                             color="#111111", lw=.8, ls=(0, (3, 1.5))))
    fig.text(.827, .95, key, va="center")
    for ext, date in [("svg", "Date"), ("pdf", "CreationDate")]:
        fig.savefig(FIGURES / f"replays-{metric}.{ext}", metadata={date: None})
    plt.close(fig)


def main():
    plt.rcParams.update({"font.size": 8.2, "svg.hashsalt": "vpa-replays", "pdf.fonttype": 42,
                         "text.color": "#172532", "xtick.color": "#364859"})
    data = {(w, p): [measure(path) for path in paths(w, p)] for w in WORKLOADS for p in POLICIES}
    plot(data, "utilization", "Mean memory utilization (%)", 22, 1)
    plot(data, "kills", "OOM kills in one hour", 70, 0)
    plot(data, "early", "OOM kills in the first five minutes (% of hourly total)", 100, 1)
    plot(data, "errors", "Request error rate (%)", 100, 2)
    plot(data, "p9999", "Successful-request p99.99 latency (s)",
         {"matmul": 1.4, "pagerank": 90, "pointer_chase": .7, "stream": 80},
         {"matmul": 3, "pagerank": 2, "pointer_chase": 3, "stream": 2})
    # Retain p99 for the supplementary comparison.
    plot(data, "p99", "Successful-request p99 latency (s)",
         {"matmul": 1.2, "pagerank": 70, "pointer_chase": .7, "stream": 60},
         {"matmul": 3, "pagerank": 2, "pointer_chase": 3, "stream": 2})


if __name__ == "__main__":
    main()
