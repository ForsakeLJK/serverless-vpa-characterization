# Kubernetes VPA Characterization on Serverless Functions 

## One-hour ARM campaign

Run from the repository root with `uv sync`. The current protocol is in [the specification](docs/spec.md).
The setup scripts build images for all five workloads and the cgroup sampler. On an existing cluster rebuild those images
and install the audit policy before collecting data. Set the reachable NodePort host in the corresponding cluster TOML.
Workload and sampler pods omit CPU requests and limits in every experiment on ARM and the prototype. The host schedules them across available cores. The client issues requests for the replay window and waits for every sent request to finish, including after the window ends. A connection that never finishes can keep the run open. In `client.csv`, filter `status=error` and inspect `error_kind`, `stage`, `http_status`, `exception_type`, `errno` and `detail`. Match request IDs to events in `worker.jsonl` (collected from a pod volume that survives container restarts) and timestamps to pod and EndpointSlice changes in `watch.jsonl`.

On an existing ARM node configured by the earlier setup script, migrate between campaigns. Restore any active RQ4 memory-budget backup first. Remove its `10-numa.conf` drop-ins for containerd and kubelet under `/etc/systemd/system`. Remove the experiment's `reservedSystemCPUs` entry from the active kubelet configuration (normally `/var/lib/kubelet/config.yaml`) and from the saved kubeadm configuration used for upgrades. Preserve independent administrator reservations. Reboot the node in a maintenance window so the runtime and shims inherit the new affinity. Record the node's allocatable CPU and the new pod's allowed CPU and memory-node lists. Rebuild the images before recalibrating. The sampler reads the workload’s event volume under the testbed’s kubelet root, `/var/lib/kubelet`.

```sh
scripts/build-workloads.sh sudo nerdctl --namespace k8s.io build
```

```sh
uv run vpaexp --profile full calibrate --workload pagerank --window single
uv run vpaexp --profile full run --scenario single --workload pagerank --window single --policy baseline
# Set baseline_target to the target directory of the completed baseline run.
static_mib=$(python3 - "$baseline_target/sampler.csv" <<'PYTHON'
import csv, sys
with open(sys.argv[1]) as samples:
    peak = max(int(row["memory_peak"]) for row in csv.DictReader(samples) if row["memory_peak"])
mib = 2**20
print((115 * peak + 100 * mib - 1) // (100 * mib))
PYTHON
)
uv run vpaexp --profile full run --scenario single --workload pagerank --window single --policy static --static-memory-mib "$static_mib"
for variant in tune-1 tune-2 tune-3; do
    uv run vpaexp --profile full run --scenario single --workload pagerank --window single --policy tuned --config "tuning/$variant.toml"
done
```

The single-pod commands replay all 10,717 arrivals from trace day 4 in one hour at 24×.
Calibrate each workload for this schedule before its baseline. Repeat the five conditions for each workload. The planned five-workload campaign includes 25 single-pod runs and three contention runs. The contention window uses 4×, and the accelerated baseline uses 96× VPA memory history in both scenarios.

For the static control, set the fixed request and limit to the baseline’s maximum recorded `memory_peak` plus 15%, rounded up to whole MiB. Pass that size explicitly as above. The static run records the baseline ID in `run.json`. Its `summary.json` reports its own peak and headroom. The kernel high-water mark can include warm-up. Check OOM counts and sampler gaps alongside the observed peak.

Before the tuned runs, create the three TOMLs named above with a top-level `reason` string and the changed settings in `[flags]`. In `tune-1`, set `memory-aggregation-interval = "5m0s"`. In `tune-2`, set `memory-histogram-decay-half-life = "5m0s"`. In `tune-3`, set both. Each flag defaults to 15 minutes in the campaign baseline. Use `--limit-s 120` for a single-pod rehearsal with 207 scheduled requests. The first arrival is at 86.16 seconds.
Calibrate on a node with ample memory. Check isolated service, kernel time, process CPU time, worker reuse,
dispatch, overlap and throttling in the retained probe directories. Matmul retains idle workers until pod replacement.
Its process CPU time covers all threads and should be interpreted per invocation only in the isolated probe.
Adjust the payload and independent reference checksum in its workload TOML and repeat calibration if dispatch dominates.
Repeat calibration for each workload and stream after removing CPU requests. The runner checks the calibration’s CPU policy, workload identity, schedule and deployed image digest.

### Preparing the additional single-pod profiles

**CRUD.** Provision a CouchDB database named `shopping_cart` on a separate machine. Point
`CART_DATABASE_URL` in `workloads/crud-api.toml` at its private, pod-reachable read endpoint.
The profile has a reserved example hostname until configured. Keep the same backend image/version,
resource allocation, database configuration and fixture for calibration and all five conditions.
Record the backend deployment configuration with the calibration. Use a read-only endpoint for the pods.
On the database host, seed the new database once with an administrative account. These commands
assume CouchDB listens on localhost and prompt for the password of the account in `COUCHDB_USER`.

```sh
db=http://127.0.0.1:5984/shopping_cart
curl --fail-with-body --user "$COUCHDB_USER" -X PUT "$db"
curl --fail-with-body --user "$COUCHDB_USER" -X PUT \
  "$db/a40162ebb3f941038a452201f6930c45%3Agame-gothic" \
  -H 'Content-Type: application/json' \
  -d '{"cart_id":"a40162ebb3f941038a452201f6930c45","product_id":"game-gothic","name":"Gothic Game","price":42,"quantity":2}'
```

Each request reads the seeded document once. The warm-up checks its contents, revision and backend
server header against the calibration. The isolated and overlap records include median database
seconds and median per-request fraction of handler time. Failed reads retain the backend HTTP status
and any Retry-After value in the error detail.

#### ARM pilot for `crud-api-large`

The separate `crud-api-large` profile runs five sequential write/query pairs in one invocation.
Every invocation generates a fresh cart ID, including warm-ups and retries. All five writes go to
that cart. Each query returns its product names, total cost and quantity-weighted average price.
The client validates all ten results. The handler sums the elapsed time for all ten CouchDB calls
in `db_s`. Any failed operation stops the invocation. `backend_status` on success is the final query's HTTP status.

**Private CouchDB endpoint.** The large profile points to `http://192.168.210.24:5984/shopping_cart_large`,
using the host from the earlier ARM calibration and a dedicated database for writes. If the
database with pilot access has a different URL, set `CART_DATABASE_URL` in
`workloads/crud-api-large.toml` before calibration.

The pod reads and writes regular documents anonymously. For this setup, the database's
`_security.members.names` and `_security.members.roles` should both be empty arrays, and the
server must allow anonymous requests. A literal role named `all` requires a matching role.
Any client that can reach this endpoint has the same document access, so use a database
reachable only from the intended benchmark network. On the CouchDB host, create the new database
with a CouchDB **server admin** account. Curl prompts for the password on each call.
[Database permissions](https://docs.couchdb.org/en/stable/api/database/security.html) ·
[Server authentication](https://docs.couchdb.org/en/stable/config/auth.html)

```sh
read -r -p 'CouchDB server admin username: ' COUCHDB_ADMIN
db=http://127.0.0.1:5984/shopping_cart_large
curl --fail-with-body --user "$COUCHDB_ADMIN" -X PUT "$db" &&
  curl --fail-with-body --user "$COUCHDB_ADMIN" -X PUT "$db/_security" \
    -H 'Content-Type: application/json' \
    -d '{"admins":{"names":[],"roles":["_admin"]},"members":{"names":[],"roles":[]}}'
```

Expect `{"ok":true}` twice. If creation returns HTTP 412, the database already exists and the
second command is skipped. Inspect its settings with
`curl --fail-with-body --user "$COUCHDB_ADMIN" "$db/_security"`.

**Verify from the pod.** From the repository root on the configured ARM host, build the image
and run one invocation in a temporary pod in the pilot namespace. The pod reads the local TOML
from standard input and compares all ten handler results to the profile's expected output.

```sh
sudo nerdctl --namespace k8s.io build -t vpaexp-crud-api-large:1 -f function/crud/Dockerfile.large function/
kubectl --context kubernetes-admin@kubernetes -n vpaexp run crud-large-preflight \
  --image=vpaexp-crud-api-large:1 --image-pull-policy=Never --restart=Never -i --rm \
  --command -- python -c '
import os, sys, tomllib
profile = tomllib.load(sys.stdin.buffer)
os.environ.update(profile["environment"])
from crud_large import handler
result = handler(profile["payload"])
if result["result"] != profile["expected_result"]:
    sys.exit("FAIL: cart results differ from the profile")
print("PASS: five writes and five verified cart reads")
' < workloads/crud-api-large.toml
```

Success leaves five documents under a fresh cart ID in `shopping_cart_large`. HTTP 401 or 403
indicates an access problem. Check the new database's membership and the server's anonymous-access
settings. A connection error points to the endpoint address, listener or network path from the pod.

**Calibrate and replay.** After the preflight passes, calibrate, then run the 120-second rehearsal.
It schedules 207 arrivals with the first at 86.16 seconds. Use the complete baseline to assess
memory across bursts, including the busiest minute near the end of the hour.

```sh
uv run vpaexp --profile full calibrate --workload crud-api-large --window single
uv run vpaexp --profile full run --scenario single --workload crud-api-large --window single --policy baseline --limit-s 120
# After the rehearsal passes, run the full 10,717-arrival baseline.
uv run vpaexp --profile full run --scenario single --workload crud-api-large --window single --policy baseline
```

From the repository root, inspect the latest completed run after each replay. The first command
selects the most recent timestamped directory. The last command reports distinct replay samples
above 250 MiB and the total sample count. Check `sample_source` to see which series supplied them.

```bash
targets=(results/full/campaign/crud-api-large/runs/*/target)
target=${targets[-1]}
jq '{valid, invalid_reason, outcomes: (.phases.whole | {scheduled, ok, error, timeout, oom_kills})}' "$target/summary.json"
jq '{sample_source, max_active, history_intervals}' "$target/pilot.json"
uv run python - "$target" <<'PY'
import json, sys
from datetime import datetime
from pathlib import Path
target = Path(sys.argv[1])
run = json.loads((target / "run.json").read_text())
history = json.loads((target / "history-input.json").read_text())
samples = [s["bytes"] for s in history
           if run["replay_start"] <= datetime.fromisoformat(s["timestamp"]).timestamp() < run["replay_end"]]
print("Samples above 250 MiB:", sum(b > 250 * 2**20 for b in samples), "of", len(samples))
PY
```

An hour of successful arrivals writes 53,585 documents plus warm-up. Record the initial database
state and use equivalent empty database snapshots before measured policy comparisons. Partial carts
from failures remain available for diagnosis. Database maintenance belongs outside the timed replay.

#### ARM pilot for `crud-api-rich`

This SeBS-derived variant uses the same private CouchDB database, fresh cart per invocation,
five write/query pairs and single-pod schedule as `crud-api-large`. Each document snapshots a
workwear SKU, size, color, embroidery, unit price, quantity, applied line discounts and quantities
allocated to depots. All amounts are integer cents in a single currency. Each cart read checks
delivery quantities and returns the selected options, allocations, discounted line totals and
cart total. The client checks all five intermediate carts against the fixture in the workload TOML.
Every successful invocation adds five documents. Record the initial CouchDB state for comparisons.

Run from the repository root on the configured ARM host with the writable `shopping_cart_large`
database. Calibration exercises the rich handler from the pod before the first replay.

```bash
sudo nerdctl --namespace k8s.io build -t vpaexp-crud-api-rich:1 -f function/crud/Dockerfile.rich function/
uv run vpaexp --profile full calibrate --workload crud-api-rich --window single
uv run vpaexp --profile full run --scenario single --workload crud-api-rich --window single --policy baseline --limit-s 120
```

Check `summary.json` for 207 successes, then run the full baseline to cover the late bursts.

```bash
uv run vpaexp --profile full run --scenario single --workload crud-api-rich --window single --policy baseline
```

Results are under `results/full/campaign/crud-api-rich/`. Use the preceding pilot's result
checks with that directory. The calibration JSON includes isolated and overlapping requests'
median `query_bytes` (total CouchDB response-body bytes across five cart reads) and
`max_query_bytes` (largest single read per invocation). Compare worker overlap and database
time alongside the cgroup high-water mark and the number of replay working-set samples above
250 MiB. The handler also returns the richer cart summaries to the client, so response
serialization contributes to the measured workload.

#### ARM pilot for `crud-api-rich-spring`

This Spring MVC service runs on Java 21 with embedded Tomcat, Jackson and a shared JDK HTTP client.
The runner reads the five input lines, expected cart summaries, validator, measurement fields and
CouchDB endpoint directly from `workloads/crud-api-rich.toml`. Each invocation uses a fresh cart and
alternates five inserts with five whole-cart queries. The single-pod replay uses the same 24× trace.
The image logs JVM settings at startup and leaves heap sizing to the container-aware JVM.
The ARM image build requires registry and Maven Central access.

Run on the configured ARM node from the repository root:

```bash
sudo nerdctl --namespace k8s.io build -t vpaexp-crud-api-rich-spring:1 function/crud-spring/
uv run vpaexp --profile full calibrate --workload crud-api-rich-spring --window single
uv run vpaexp --profile full run --scenario single --workload crud-api-rich-spring --window single --policy baseline --limit-s 120
```

Check the rehearsal in `results/full/campaign/crud-api-rich-spring/runs/*/target/summary.json`.
After 207 successful requests, run the full hour:

```bash
uv run vpaexp --profile full run --scenario single --workload crud-api-rich-spring --window single --policy baseline
```

Compare quiet-period and burst memory, including distinct Metrics API samples above 250 MiB, with
the Python rich-cart baseline. Record the initial CouchDB state for each run. Both services write
five documents per invocation. Spring reuses servlet threads and database connections across
invocations. Its `cpu_s` is servlet-thread CPU time and its dispatch timer begins at servlet
filter entry, after connector queuing. The Python wrapper measures child-process CPU time and
starts its dispatch timer at socket admission.

**STREAM and multichase.** The defaults in the workload TOMLs are starting sizes for ARM calibration.
The native handlers read the last-level data or unified cache size for the allowed CPUs from Linux
sysfs. If a VM hides this topology, set `EFFECTIVE_LLC_BYTES` in the profile’s `[environment]`
to the independently measured cache size. STREAM requires each double array to exceed the largest
LLC. Adjust `array_length` to fit the machine with enough memory for three arrays per overlapping
request. The single-threaded kernel reports elapsed seconds and useful decimal GB/s for Copy,
Scale, Add and Triad. Aggregate overlap bandwidth divides total useful bytes by wall time from
the first send to the last completion, including setup and validation.

Multichase compares a cache-resident control with the replay chain using the same seed and
dereference count. The profile uses one pointer per 64-byte slot. Adjust the two chain sizes to
straddle the measured LLC. Inspect `measurements.isolated` and `measurements.cache_resident`
in the calibration JSON for ns per dependent load. All three policies replay the larger chain.
Raw per-request measurements are JSON in the `measurements` column of `client.csv`.

For the PageRank capacity case, compare active workers at admission with cgroup usage, applied
allocation, headroom and OOM events in `timeline.png`. Use the isolated service time and the
overlap probe’s observed concurrency and peak footprint to interpret burst behavior.

### Contention

For contention calibrate PageRank twice with `--window contention`, once per `--stream target` and
`--stream neighbor`. On the ARM node, inspect `scripts/rq4-budget.sh plan 6656` and use
`scripts/rq4-budget.sh apply 6656` between runs to set the candidate budget. Restore the original
reservation with `scripts/rq4-budget.sh restore` before recalibrating. The sampler reads the workload’s event volume under the testbed’s kubelet root, `/var/lib/kubelet`. The runner checks actual capacity
in both conditions. After the pilot, run the target alone, then repeat with the VPA-managed neighbor
at the same validated budget. These commands assume the pilot validated 6,656 MiB.

```sh
uv run vpaexp --profile full run --scenario contention --window contention --workload pagerank --policy baseline --budget-mib 6656
uv run vpaexp --profile full run --scenario contention --window contention --workload pagerank --policy baseline --neighbor --budget-mib 6656
```

Each observation lives in a unique directory below `results/<profile>/campaign/<workload>/runs`. The
`target` and optional `neighbor` subdirectories contain schedules, manifests, placement, raw measurements,
quarter summaries and plots. Inspect `contention.json` with the raw decisions and shared headroom plot
during the pilot. Look for an attempt with `stream` equal to `target` and `neighbor_constrained`
equal to `true`. The top-level `evidence_found` can also reflect a blocked neighbor resize. If the
pilot lacks target-side evidence, restore the reservation before trying a different budget.

```sh
uv run vpaexp select BASELINE/target TUNE1/target TUNE2/target TUNE3/target
uv run vpaexp compare BASELINE/target STATIC/target
uv run vpaexp compare TUNED/target STATIC/target
uv run vpaexp compare ISOLATED/target COLOCATED/target
git clone --branch vertical-pod-autoscaler-1.7.1 --depth 1 https://github.com/kubernetes/autoscaler.git
uv run vpaexp history-check BASELINE/target --upstream ./autoscaler
```

The history check runs the pinned Go recommender on the recorded distinct Metrics API samples and writes
the target sequences. Interval peaks in `pilot.json` use audited recommender reads when the API server supplies the response body. The report labels the fallback to independently polled samples.
Use the OOM, restart and gap records when comparing those targets to live recommendations. Each selected
tuning candidate is its own measured observation. Use one full replay per condition.

## Historical PageRank campaign

The material below documents the earlier long-window experiment. New `legacy-run` replays use the same unrestricted CPU policy as the one-hour campaign. For fresh comparisons, repeat `measure` and `size` and use a separate `--results` directory from the archived CPU-limited runs.


The current experiment compares fixed memory allocation with two configurations of the Kubernetes Vertical Pod Autoscaler (VPA) under the same [Azure Functions](https://github.com/Azure/AzurePublicDataset/blob/master/AzureFunctionsInvocationTrace2021.md) arrival trace, with PageRank function selected from [SeBS benchmark](https://github.com/spcl/serverless-benchmarks). Follow steps 1 through 4 to reproduce the results. With the archived runs, start at step 4. Steps 5 through 7 extend the comparison to three repetitions per setting on two trace windows.

Run commands from the repository root. Run each replay on an idle node and wait for it to finish before starting the next.

## Declaration of Generative AI Usage

Claude Opus and GPT Astra were used to implement the codebase.

## 1. Prepare the cluster

On a fresh ARM server with two NUMA nodes, install Kubernetes and VPA and build the function image. Use the checks printed by the setup script to inspect allocatable CPU and verify audit logging.

```bash
scripts/setup-fullrun.sh
```

## 2. Measure request cost and size window A

Measure service time and memory per request on the experiment node. The sizing command uses these measurements to calculate a static memory allocation and concurrency cap. It checks the prediction by replaying one hour around the expected memory peak.

```bash
uv run vpaexp --profile full measure
uv run vpaexp --profile full size --window A --validate
```

If validation fails the sizing tolerance check, rerun the sizing command with `--full-profile` in place of `--validate` to measure the peaks over the full window.

## 3. Replay the three window A runs

First, check that each setting can serve the first ten minutes of the trace. The tuned smoke test uses the example configuration.

```bash
uv run vpaexp --profile full legacy-run --setting static  --window A --limit-s 600
uv run vpaexp --profile full legacy-run --setting default --window A --limit-s 600
uv run vpaexp --profile full legacy-run --setting tuned   --window A --limit-s 600 --config tuning/example.toml
```

For the reported comparison, replay all four trace days in 24 hours per run. The static baseline holds memory fixed. Default VPA adjusts memory in place. The tuned configuration (`it2`) shortens the memory aggregation interval from six hours to five minutes.

```bash
uv run vpaexp --profile full legacy-run --setting default --window A --rep 1
uv run vpaexp --profile full legacy-run --setting static  --window A --rep 1
uv run vpaexp --profile full legacy-run --setting tuned   --window A --label it2 --config tuning/it2.toml
```

## 4. Regenerate the window A measurements and figures

The analysis scripts read the three run directories listed in `RUN_IDS` in `docs/window-a/analyze.py`, relative to `results/`. To analyze a fresh replay, set those entries to the new paths under `full/runs/` in static, default, tuned order. The scripts write their plots to `docs/window-a/figures/`.

```bash
uv run python docs/window-a/analyze.py                # Print the measurements and redraw the tracking, latency and burst plots.
uv run python docs/window-a/plot_startup.py           # Plot VPA startup for default and it2.
uv run python docs/window-a/plot_inplace_pipeline.py  # Plot memory recommendations, pod requests and applied limits.
uv run python docs/window-a/plot_resize_latency.py    # Plot the distribution of resize delays.
```

To redraw figures 1 through 6 and the overview for an individual run, pass its directory. This example uses the archived default run.

```bash
uv run vpaexp figures results/A-default-r1-20261121-124656
```

## 5. Select a configuration for the repeated comparison

Run the second candidate, `it1`, which raises the minimum memory recommendation to 2048 MB. The selection command compares both candidates against the window A static baseline using p99 latency and failed-request rate, then records its choice in `results/full/report/tuning-selection.json`.

```bash
uv run vpaexp --profile full legacy-run --setting tuned --window A --label it1 --config tuning/it1.toml
uv run vpaexp --profile full tune-select
```

## 6. Complete three repetitions per setting on each window

Size window B using the same validation procedure as in step 2.

```bash
uv run vpaexp --profile full size --window B --validate
```

Reuse the first default and static repetitions from step 3. Run three repetitions of the selected tuned configuration on each window. Using the same configuration on B measures how well the tuning transfers to a different arrival pattern.

```bash
(
  set -e
  chosen=$(uv run python -c 'import json; print(json.load(open("results/full/report/tuning-selection.json"))["chosen"])')
  for window in A B; do
    baseline_reps=(1 2 3)
    if [[ "$window" == A ]]; then baseline_reps=(2 3); fi
    for rep in "${baseline_reps[@]}"; do
      uv run vpaexp --profile full legacy-run --setting default --window "$window" --rep "$rep"
      uv run vpaexp --profile full legacy-run --setting static  --window "$window" --rep "$rep"
    done
    for rep in 1 2 3; do
      uv run vpaexp --profile full legacy-run --setting tuned --window "$window" --rep "$rep" --config "tuning/$chosen.toml"
    done
  done
)
```

## 7. Summarize the repeated runs

```bash
uv run vpaexp --profile full report --window A   # Compare the settings and test H1 on memory allocation and p99 latency.
uv run vpaexp --profile full report --window B   # Compare how the configuration selected on A performs on B.
uv run vpaexp tuning-log                         # Draw figure 9 from the observations in tuning/log.toml.
```

## Rehearse a window in one hour (optional)

After step 2, use `--k 96 --keep-every 4` to replay every fourth arrival across four trace days in one hour. Use these options for each rehearsal command, including tuning selection and reporting. Keep rehearsal tuning files separate because their durations depend on replay speed.

```bash
uv run vpaexp --profile full --k 96 --keep-every 4 size --window A --validate
uv run vpaexp --profile full --k 96 --keep-every 4 legacy-run --setting default --window A --rep 1
uv run vpaexp --profile full --k 96 --keep-every 4 report --window A
```
