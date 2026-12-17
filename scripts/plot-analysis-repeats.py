"""Rebuild Figures 1–6 from the original single-pod runs and three repeat batches."""

import csv
import json
from datetime import datetime
from pathlib import Path

import matplotlib
import numpy as np

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from vpaexp.config import APP
from vpaexp.metrics import container_restarts, latencies, oom_kill_times, summarize
from vpaexp.records import load_run

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
FIGURES = ROOT / "docs/figures"
WORKLOADS = {"matmul": "Matmul", "pagerank": "PageRank",
             "pointer_chase": "Pointer chase", "stream": "STREAM"}
POLICIES = ["Static", "Default", "Tune-1", "Tune-2", "Tune-3"]
BATCHES = ["Original", "rep-001", "rep-002", "rep-003"]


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


def recovery_windows(run):
    """Match each OOM exit to the first Ready replacement, including backoff."""
    exits, ready = {}, {}
    with (run.path / "watch.jsonl").open() as events:
        for line in events:
            event = json.loads(line)
            if event["kind"] != "pod":
                continue
            status = event["object"]["status"]
            app = next(c for c in status["containerStatuses"] if c["name"] == APP)
            n = app["restartCount"]
            for cond in status["conditions"]:
                if cond["type"] == "Ready" and cond["status"] == "True":
                    ready.setdefault(n, datetime.fromisoformat(cond["lastTransitionTime"]).timestamp())
            # While waiting, lastState may already describe the current exit.
            # Only read it from a running replacement to avoid shifting the index.
            states = [(n + 1, app["state"])]
            if "running" in app["state"]:
                states.append((n, app.get("lastState", {})))
            for replacement, state in states:
                exit_info = state.get("terminated", {})
                if exit_info.get("reason") == "OOMKilled":
                    exits[replacement] = datetime.fromisoformat(exit_info["finishedAt"]).timestamp()

    if any(r.oom and r.exited_t not in exits.values() for r in container_restarts(run)):
        raise ValueError(f"Unmatched OOM restart in {run.path}")
    for n, start in exits.items():
        # No subsequent Ready observation means the window covers all remaining requests.
        stop = min((t for k, t in ready.items() if k >= n and t >= start), default=np.inf)
        yield start, stop


def error_timing(run):
    """Count failed completions once, giving recovery priority over cgroup samples."""
    completed = run.client.completed[run.client.status == "error"]
    recovery = list(recovery_windows(run))
    # read_samples drops the first timestamp when differencing the counter.
    with (run.path / "sampler.csv").open() as f:
        first = float(next(csv.DictReader(f))["t"])
    times = np.r_[first, run.samples.t]
    kills = [(times[j], times[j + 1]) for j in np.flatnonzero(run.samples.oom_kills)]

    def inside(windows, pad=0):
        mask = np.zeros(len(completed), dtype=bool)
        for start, stop in windows:
            mask |= (completed >= start - pad) & (completed <= stop + pad)
        return mask

    restart = inside(recovery)
    process = inside(kills) & ~restart
    outside = ~(restart | process)
    # Match the five-second sensitivity check to diagnostics in the raw log.
    far = ~inside(recovery + kills, 5)
    refused = 0
    if far.any():
        with (run.path / "client.csv").open() as f:
            errors = (row for row in csv.DictReader(f) if row["status"] == "error")
            ordered = sorted(errors, key=lambda row: float(row["scheduled"]))
            refused = sum(row["errno"] == "111" for row, keep in zip(ordered, far, strict=True) if keep)
    return np.array([len(completed), restart.sum(), process.sum(), outside.sum(),
                     (~inside(recovery + kills, 1)).sum(), far.sum(), refused])


def plot_error_timing(data):
    counts = [sum(run["timing"] for policy in POLICIES[1:] for run in data[w, policy])
              for w in WORKLOADS]
    counts.append(sum(counts))
    fig = plt.figure(figsize=(7, 1.96))
    columns = [.006, .231, .365, .491, .601]
    headers = ["Workload", "All errors", "Recovery", "Process only", "Outside"]
    for i, (x, title) in enumerate(zip(columns, headers)):
        fig.text(x, .798, title, ha="right" if i else "left", weight="bold")
    fig.text(.006, .92, "Request errors by timing (counts)", fontsize=9.5, weight="bold")
    fig.text(.64, .92, "Outside both windows (%)", fontsize=9.5, weight="bold")
    for x, text, color in [(.64, "Strict", "#21628A"), (.795, "±1 second", "#BD550C")]:
        fig.add_artist(plt.Rectangle((x, .8), .032, .046, color=color))
        fig.text(x + .042, .798, text)
    ax = fig.add_axes([.64, .115, .35, .645])
    ax.set(xlim=(0, 11.6), ylim=(4.5, -.5), xticks=[0, 2, 4, 6, 8, 10], yticks=[])
    ax.set_axisbelow(True)
    ax.grid(axis="x", color="#C8D0D6", lw=.5)
    ax.spines[:].set_visible(False)
    ax.tick_params(length=0, pad=2)
    for i, (name, row) in enumerate(zip([*WORKLOADS.values(), "All runs"], counts)):
        total, restart, process, outside, padded, _, _ = row
        assert total == restart + process + outside and padded <= outside
        y = .76 - (i + .5) * .129
        for j, (x, value) in enumerate(zip(columns, [name, *row[:4]])):
            fig.text(x, y, value if not j else f"{value:,}", ha="right" if j else "left",
                     va="center", weight="bold" if i == 4 else "normal")
        for offset, value, color in [(-.215, outside, "#21628A"), (.215, padded, "#BD550C")]:
            pct = 100 * value / total
            ax.barh(i + offset, pct, height=.32, color=color)
            ax.text(pct + .13, i + offset, f"{pct:.2f}", va="center", fontsize=8)
        print(name, "errors, recovery, process only, outside, outside ±1 s, outside ±5 s, refused outside ±5 s:", row)
    for y in [.76, .244, .115]:
        fig.add_artist(plt.Line2D([.005, .995], [y, y], transform=fig.transFigure,
                                 color="#AAB5BC", lw=.55))
    for ext, date in [("svg", "Date"), ("pdf", "CreationDate")]:
        fig.savefig(FIGURES / f"replays-error-timing.{ext}", metadata={date: None})
    plt.close(fig)


def measure(path):
    run = load_run(path)
    summary = summarize(run)["whole"]
    if summary["sent"] != 10717 or summary["timeout"] or run.meta["replay_duration_s"] != 3600:
        raise ValueError(f"Unexpected replay or timeouts in {path}")
    times = oom_kill_times(run) - run.t0
    early = np.count_nonzero((times > 0) & (times <= 300))
    kills = summary["oom_kills"]
    timing = error_timing(run)
    if timing[0] != summary["error"]:
        raise ValueError(f"Error count mismatch in {path}")
    return dict(timing=timing, utilization=100 * summary["util_mem"], kills=kills,
                early=100 * early / kills if kills else np.nan,
                errors=100 * summary["error_rate"], p99=summary["p99_s"],
                p9999=np.percentile(latencies(run)[1], 99.99, method="linear"))


# Each panel has a zero-based bar scale and a separate column of aligned values.
# Coordinates for the shared row labels are in figure fractions.
def plot(data, metric, label, maximum, decimals):
    fig, axes = plt.subplots(1, 4, figsize=(7.0, 3.85))
    fig.subplots_adjust(left=.195, right=.927, top=.827, bottom=.105, wspace=.62)
    rows = [(0, "Static", 0)]
    for i, policy in enumerate(POLICIES[1:]):
        start = 1.45 + (len(BATCHES) + .5) * i
        rows.extend((start + j, policy, j) for j in range(len(BATCHES)))
    bottom = rows[-1][0] + .55

    ink, blue, gray = "#172532", "#21628A", "#505962"
    fig.text(.005, .95, label, fontsize=10, weight="bold", va="center")
    for x, name in [(0.005, "Policy"), (.099, "Replay")]:
        fig.text(x, .858, name, weight="bold", va="center")
    for ax, (workload, title) in zip(axes, WORKLOADS.items()):
        limit = maximum[workload] if isinstance(maximum, dict) else maximum
        ax.set_ylim(bottom, -.55)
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
            if not 0 <= value <= limit:
                raise ValueError(f"{workload} {policy} {batch}: {metric} outside axis range")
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
    separators = [(a[0] + b[0]) / 2 for a, b in zip(rows, rows[1:]) if a[1] != b[1]]
    for y in [.905, .827, .105] + [.827 - (v + .55) * .722 / (bottom + .55) for v in separators]:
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
    plot(data, "kills", "OOM kills in one hour", 120, 0)
    plot(data, "early", "OOM kills in the first five minutes (% of hourly total)", 100, 1)
    plot(data, "errors", "Request error rate (%)", 100, 2)
    plot_error_timing(data)
    plot(data, "p9999", "Successful-request p99.99 latency (s)",
         {"matmul": 1.4, "pagerank": 90, "pointer_chase": .7, "stream": 80},
         {"matmul": 3, "pagerank": 2, "pointer_chase": 3, "stream": 2})
    # Retain p99 for the supplementary comparison.
    plot(data, "p99", "Successful-request p99 latency (s)",
         {"matmul": 1.2, "pagerank": 70, "pointer_chase": .7, "stream": 60},
         {"matmul": 3, "pagerank": 2, "pointer_chase": 3, "stream": 2})


if __name__ == "__main__":
    main()
