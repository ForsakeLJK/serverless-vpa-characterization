# Experiment specification for in-place VPA under bursty serverless workloads

Revised 2026-12-02. This document specifies the one-hour ARM campaign. The [earlier PageRank report](window-a/report.md) describes the previous campaign. The workload profiles, separate clocks, uncapped execution and two-pod protocol below are implementation requirements.

## 1. Background and research questions

This research is intended for submission to the 2027 IEEE International Symposium on Performance Analysis of Systems and Software (IEEE ISPASS). A burst of serverless invocations can raise a pod's memory use within seconds. The Kubernetes Vertical Pod Autoscaler (VPA) samples that demand, recommends an allocation and asks the kubelet to resize the pod in place. We measure what happens to requests while those steps take place, first in an isolated pod and then when another pod needs the same node memory.

| Question | Comparison or observation |
|---|---|
| RQ1. Which demand peaks does VPA observe, and how long do they influence its recommendation? | Align memory usage, samples available to the recommender, recommendation bounds and applied allocation across busy and quiet intervals. |
| RQ2. How long does a memory resize take, and where does it stall? | Follow each recommendation through the pod patch and kubelet decision. |
| RQ3. How do baseline and tuned VPA compare with generous fixed memory, and what does tuning change? | Compare each VPA policy with the workload's static control on mean applied memory, p99 latency and failures. Compare tuned and baseline VPA at the same starting allocation. |
| RQ4. How does adding a VPA-managed neighbor affect the target pod's memory resizes and request performance? | Replay the same PageRank target alone and alongside an independently driven PageRank neighbor, with the same accelerated VPA settings and node memory budget. |

Each distinct condition has one measured 60-minute replay. Comparisons describe the observed requests, resizes and allocations in that hour. The single-pod study uses one common arrival window for all five workload profiles. The contention study uses its own window selected for overlapping demand from two functions.

## 2. Testbed and fixed resources

| | Development smoke test | Measured runs |
|---|---|---|
| Machine | ARM Mac, minikube profile `vpa-serverless`, 4 vCPU, 8 GB | ARM Linux, single kubeadm node, 128 cores across two 64-core NUMA domains, approximately 510 GB |
| Software | Kubernetes v1.37.0, VPA 1.7.1 | Kubernetes v1.37.0, containerd, stock kubelet, VPA 1.7.1 |
| Placement | Client on host, function in VM | Host scheduling across available CPUs and NUMA nodes |

Every experiment pod, including workload and sampler pods, omits `requests.cpu` and `limits.cpu` at both pod and container level. Apply this policy on ARM and the prototype during calibration, pilots and all measured runs. Workloads, client and collectors use the host's available CPUs. The experiment imposes no CPU affinity, NUMA memory binding or NUMA-specific CPU reservation. Record effective placement, cgroup quota and throttling as observations. Calibrate under this CPU policy before sizing memory. Use equal memory requests and limits, one replica per Deployment and in-place memory resizing. VPA controls memory only.

## 3. Workloads and the single-pod runner

A workload profile supplies its identifier, pinned container image and source, HTTP payload, result validator and ARM calibration record. The calibration is keyed by workload, payload, runtime and testbed. The shared runner takes a workload profile, window and policy. It schedules arrivals, deploys the pod, applies resource settings and collects the same metrics for every profile. Each handler image and profile plugs into the same scheduling, VPA and reporting code.

Every image exposes a request endpoint and a separate readiness endpoint. There is **no application concurrency cap**. The server admits overlapping requests without waiting for a worker slot, and the client sends arrivals open-loop. Measure active requests, worker creation and dispatch delay so CPU scheduling, runtime startup and memory pressure remain visible.

| Profile and intended coverage | Work performed per request | Correctness and execution |
|---|---|---|
| SeBS PageRank · pod memory capacity | Generate a 100,000-vertex Barabási–Albert graph with seed 42 and compute PageRank. Use the existing Python 3.12 and igraph 0.11.4 handler from SeBS commit `089e5c6ccece0b4d9508e08eee80cf3527590c4f`. | Validate the SeBS result for the fixed input. Keep the warm parent and process per request. Remove the server's admission gate, including its fallback limit. |
| AWARE-derived matmul · compute | Generate two seeded square matrices inside the invocation and multiply them using Node.js and `mathjs@7.0.1`. Pin the runtime and kernel revision or checksum. | Return a small checksum checked against a reference for the chosen input. Dispatch synchronous multiplication to workers that can execute concurrently across cores. Warm the runtime before measurement, allow additional workers as requests arrive, and record their startup cost. |
| SeBS `130.crud-api` · remote database I/O | Use the upstream `test` input. Each invocation performs one `GET /cart/{id}` lookup of the seeded `game-gothic` item in a NoSQL database hosted off the measured ARM node. | Validate the returned item against the fixture, including its keys, name, price and quantity. Keep the fixture, endpoint and database configuration fixed across policies. [SeBS input and validator](https://github.com/spcl/serverless-benchmarks/blob/master/benchmarks/100.webapps/130.crud-api/input.py) |
| STREAM · memory bandwidth | Run Copy, Scale, Add and Triad on request-private arrays. Calibrate the array length against the ARM last-level cache and freeze it along with the iteration and thread counts. | Use the reference array validation. Time each kernel separately from allocation and initialization. [STREAM kernels and byte counts](https://www.cs.virginia.edu/stream/ref.html) |
| Google multichase · memory-access latency | Follow one randomized pointer chain per invocation using the simple chase kernel. Each load supplies the address for the next. | Freeze the chain size, seed and number of dereferences. Check the final position against the expected position for that chain and count. Time the chase separately from chain setup. [Google multichase](https://github.com/google/multichase) |

PageRank is the capacity case. Each live worker holds graph data, so overlapping requests raise the pod's memory demand. Compare active requests with the pod footprint, headroom and OOM kills during bursts. These observations establish capacity pressure when the footprint reaches the limit. The dominant cost of an individual graph computation is a separate question.

**ARM calibration.** For CRUD, record the elapsed database call time and its share of handler time, both in isolation and under overlap. Record backend errors and throttling where available. For STREAM, choose arrays large enough to exceed the effective last-level cache and report each kernel's useful GB/s from its reference byte count. Measure aggregate useful bytes transferred per elapsed second as invocations overlap. For multichase, compare ns per dependent load for a cache-resident chain and a chain larger than the last-level cache using the same dereference count. Use the larger chain for replay. Record each profile's memory footprint and freeze its payload and execution settings across the three policies.

AWARE's original segment chooses a dimension from 25, 50, 75, 100 and 125, generates random operands and discards the product. For this study, fix the dimension, seed and number of products per request. Begin calibration at 125 × 125. Measure isolated warm end-to-end time, kernel time, CPU time, idle memory, and incremental memory under overlapping requests in the ARM container. Increase the dimension or number of products if worker dispatch and initialization dominate. Verify correct results under overlap and that multiple requests execute simultaneously. Record worker reuse, idle footprint and observed throttling. Freeze one payload and worker lifecycle for all three single-pod policies before comparison. The calibration establishes whether matmul is compute-bound on this machine.

## 4. Arrival windows and replay clock

Use the Azure Functions 2021 trace. Arrival time is end timestamp minus recorded duration. Days below start at day zero of the trace. Take all arrivals in each half-open interval, including ties, and preserve intervening idle time. All five single-pod workloads use exactly the same target schedule from function `cc5bb2108cc7…`. Each scenario replays its complete window in 3,600 seconds. The VPA history clock is configured separately in section 6.2.

The single-pod window covers **all of day 4 at 24×**, from day 4 at 00:00 up to day 5 at 00:00. Divide each arrival’s offset from day-4 midnight by 24. Its 10,717 arrivals fall into successive replay quarters of 2,592, 2,284, 2,498 and 3,343 requests. The first arrival is at 86.16 replay seconds. This window exercises repeated bursts separated by quiet intervals. The busiest minute, [56, 57), has 1,082 arrivals, leaving little time to observe recovery from that final burst. Plot minute-level offered load to distinguish short bursts from sustained demand within each quarter. Use the same window boundary even if the first arrival occurs later. Use the [target arrivals](../data/arrivals.txt.gz) and [neighbor arrivals](../data/neighbor-arrivals.txt.gz) on their original common clock.

## 5. Load generator

Assign every scheduled arrival a stable request ID. Record its scheduled send, actual send, completion and outcome, separately per pod. Replay requests have no client-imposed deadline. Stop issuing requests at the replay boundary, keep collecting through idle time and drain every outstanding request to its observed response or transport failure. Drain time can extend beyond one hour. Attribute outcomes to the interval in which the requests were scheduled. Record HTTP status, failure stage, exception type, OS error number and diagnostic detail when available. Distinguish transport failures, HTTP errors, malformed responses and workload validation failures. Correlate request IDs with server dispatch, handler completion and response-write events, and correlate timestamps with Service endpoint readiness, pod events and restarts. An absent observation leaves the underlying cause unknown.

## 6. Policies and contention

### 6.1 Initial memory allocation

Size the pod during the ARM workload calibration. Use measured warm service time and the fixed arrival schedule to estimate peak overlap. Exercise that overlap briefly with ample memory with unrestricted CPU use and record the peak container footprint, including idle workers. Use that peak plus 15%, rounded up to whole MiB, as the workload's starting memory request and limit. Check that the sizing probe succeeds and freeze the value for both VPA policies. The probe supplies a starting allocation and adds no full-window comparison run.

**Single-pod static control.** After each workload’s full accelerated baseline, inspect its memory usage, applied allocation and OOMs to choose a generous fixed memory request and limit. On arm01 the profile default is 65,536 MiB (64 GiB), with 522,957 MiB reported allocatable. Override the default per workload if the baseline warrants it. A baseline that reached its limit gives a lower bound on demand. Check that the chosen request fits the node’s available workload budget at run time. Replay the same full hour with a fresh pod, the same CPU policy, payload and warm-up, and no VPA object. This full replay supplies the no-VPA ablation without a separate burst probe. Record the baseline run ID, fixed size, observed peak usage and headroom at that peak. Report OOMs alongside headroom when judging whether the chosen size was generous.

### 6.2 Accelerated VPA baseline

Accelerate memory history **96×**. In one hour the pod spans four nominal 15-minute aggregation intervals. VPA updates the current interval maximum as samples arrive. Actual interval boundaries depend on the first sample, and restarts or gaps affect the peak history. Record timestamps and the number of populated intervals.

| Setting | Campaign baseline |
|---|---|
| Memory aggregation interval, memory histogram decay half-life, memory confidence interval | 15 min each, from 24 h divided by 96 |
| Memory aggregation interval count, target percentile, safety margin, minimum-memory flag | 8, 0.90, 0.15, 250 MB respectively |
| Metrics Server resolution, recommender interval, updater interval | 15 s each |
| In-bounds eviction lifetime threshold, post-OOM threshold, pod update threshold | 3 h, 150 s, 0.10 respectively, retained from the existing 4× controller settings |

Keep CPU outside the VPA resource policy. Record the complete effective flag set. This design changes the memory history independently of the workload clock (24× for single-pod runs, 4× for contention). Kubelet actuation, process startup and restart delays occur in wall-clock time.

**Check what the acceleration preserves.** During the pilot, verify timestamps of fresh Metrics API samples and compare the largest working-set sample available to VPA in each populated interval with the one-second memory series. Record differences in memory accounting, missed peaks, the order of interval maxima, and whether an early peak continues to set the target as demand subsides. As a check on the history calculation, feed the same timestamped samples to the pinned recommender with 15-minute history settings and with upstream history settings and timestamps stretched 96×. Compare the sequence of memory targets and explain discrepancies, including OOM inputs and sample gaps. This checks how a fixed sample stream is aggregated. The live replay supplies evidence about service quality and resize latency. Limit claims about default behavior to mechanisms supported by these checks.

### 6.3 Tuned VPA

Select settings independently for each single-pod workload using section 7. The tuned observation for a case is the run that produced its selected settings.

### 6.4 VPA object

Use `updateMode: InPlace`, `minReplicas: 1`, `controlledResources: ["memory"]` and `controlledValues: RequestsAndLimits`. Record the initial allocation, node reserve and per-object memory ceiling. Keep the ceiling identical for the two VPA policies within a case. Attribute recommendations, patches and applied resource changes to their respective pod and container.

### 6.5 PageRank VPA target with and without a neighbor

Replay the contention window in both conditions. Start the pilot with day 2, 16:00–20:00 at 4×, which gives 10,411 target arrivals in one hour. In the co-located run, start the neighbor's 11,464 arrivals from the same trace origin using function `155e47f8e7f751d0c845049456d01832013c61336a8cd85901330ac821a71534`. Give each workload its own single-replica Deployment, Service and memory-only VPA object. Give both workloads equal priority.

| Condition | Target | Neighbor |
|---|---|---|
| Isolated VPA control | Accelerated baseline VPA | Absent |
| Two VPAs | Accelerated baseline VPA | Separate accelerated baseline VPA |

**CPU policy.** Use the shared CPU policy in section 2 for both the target-alone and paired conditions. Each workload can use available node CPUs and competes for CPU time during overlapping bursts.

**Shared memory budget.** Size each stream’s starting memory request and limit using section 6.1. Pilot a budget of 6,656 MiB if both starting allocations fit. Set the kubelet memory reservation so that node allocatable memory minus the requests of all other pods, including samplers, leaves this budget for the PageRank workloads together. Keep the total sampler memory request equal across conditions. Verify the effective budget before each replay and hold the pilot-selected value fixed. At each resize, headroom is this budget minus the memory already allocated to the target and any neighbor. Keep the target’s schedule, starting allocation, VPA ceiling and CPU policy identical across both measured runs.

**Evidence of contention.** In the co-located pilot, identify a target memory increase that would fit if the neighbor released its allocation and that the kubelet defers or declares infeasible. At patch time record the requested increment, both allocations, available allocatable headroom and the kubelet's reason. Check the target's ceiling and other reservations. If headroom later becomes available, record the release and the pending resize outcome. If the pilot shows only simultaneous traffic, adjust the budget or choose another overlapping trace window before freezing the design. In measured runs, report the observed outcome even if every increase fits.

Compare the target's applied memory, resize outcomes and delays, p99 latency, throughput and failed requests between the two runs. Attribute a blocked resize to the neighbor using the headroom and kubelet evidence above. The latency and throughput comparison measures the overall effect of adding the neighbor. Report node CPU pressure and each workload’s CPU use alongside those outcomes because the workloads also compete for execution time.

## 7. Tuning within a case

Start from the workload's accelerated baseline result. Diagnose the observed failure or waste, change a declared memory-policy setting, and log the reason, exact flags and outcome. Allow up to three distinct candidate configurations per case. The declared knobs are memory half-life, aggregation interval, confidence interval, target percentile, safety margin, minimum memory, in-bounds lifetime threshold and pod update threshold. Keep polling cadence, CPU policy, payload, arrivals and initial allocation fixed.

Select the candidate with the lowest time-weighted mean applied memory among those whose p99 and failed-request rate are both at or below that workload’s observed accelerated baseline values. Among candidates within 5% of the lowest qualifying memory, prefer fewer OOM kills. If none meets both service targets, report the candidate with the fewest failed requests and identify the missed target. Show the tuning log alongside the selected observation so readers can see how it was chosen.

## 8. Metrics and collection

### 8.1 Metrics

Report the whole hour and its four 15-minute quarters. These reporting intervals start at replay time zero. Display the recommender's actual aggregation boundaries separately.

| Metric | Definition |
|---|---|
| Request outcomes and throughput | Scheduled and sent counts, successes and errors. Record the observed failure category for each error. Give outcome counts and fractions of requests sent, plus successes per second. Mark fractions and percentiles undefined for empty quarters. |
| Latency | Scheduled send to completion. Compute tuning p99 from validated successes, including responses received during drain. Always report failures alongside p99. Also compare latency on request IDs completed successfully in both runs being compared. |
| Memory usage, allocation and utilization | Record one-second usage, requested and kubelet-applied memory, time-weighted mean applied memory and usage divided by applied allocation. Flag gaps across restarts. |
| VPA and resize decisions | Record target, bounds, recommendation time, pod patch time, applied time, direction, status and reason. Separate deferred or infeasible resizes, errors and attempts still outstanding at the end of the hour. |
| CPU and worker behavior | Record CPU usage, active requests, dispatch delay and cumulative throttled time. Report the percentage of quota periods throttled only when the period count increases. For contention runs also sample node CPU pressure (`/proc/pressure/cpu`) on the same clock. |
| OOMs and restarts | Join cgroup kill counters, pod termination reasons, restart times and request failures on one time axis. Distinguish a worker kill from loss of the serving container. |

### 8.2 Collectors

Use Kubernetes watches and API server audit records for recommendation and patch timestamps, pod status for applied resources, and pod events for resize outcomes. Read the serving container's cgroup memory and CPU counters every second and follow container identity across restarts. Record timestamped Metrics API samples separately. In the contention scenario collect each stream by pod identity and log node allocatable memory, other allocated requests, available memory and pressure events. Keep all timestamps on a common clock.

## 9. Run protocol

Start each condition with fresh pods, cleared VPA objects and checkpoints, and a restarted recommender. Run conditions sequentially because updater flags and node capacity are shared. Warm the workload runtime before replay and record the time between pod readiness, first VPA sample and replay start. Include the first measured minute in all whole-run summaries.

One command should select scenario, workload, window and policy. Store the result under a unique run ID with the exact input schedule, image digests, calibration, component versions, flags, resource manifests, CPU placement, replay boundaries, client logs, metrics samples, pod watches and audit extract. Setup, final request drain and artifact collection are timed separately from the 60-minute replay.

## 10. Run budget

| Measured stage | One-hour runs |
|---|---:|
| Single pod, five workloads × one shared window × three policies (baseline VPA, static, tuned VPA) | 15 |
| Contention, baseline VPA target alone and with a baseline VPA neighbor | 2 |
| **Core measured replay time** | **17 h** |

For each single-pod workload, run the accelerated baseline before its static control and tuning candidates. Each workload's selected tuning candidate supplies its tuned run. If tuning explores additional candidates within the section 7 budget, each costs one hour, up to two extra per workload. The total measured replay time including that exploration is 17–27 hours. Budget ARM calibration, contention sizing and pilot time separately. Each pilot replay fits within one hour.

## 11. Pilot checks

Before the measured campaign, verify that all five workload profiles serve correct results under overlapping requests, that their ARM calibration records include the measurements in section 3, and that the client can maintain the schedule. For every condition, check the admitted experiment pods for CPU requests or limits introduced by namespace defaults. Verify on the host that the quota field of `cpu.max` is `max` for their containers and each ancestor cgroup exposing that file. Check fresh metrics, attribution across container restarts and the three resize timestamps for an applied change. Investigate gaps between sampled and observed peaks using section 6.2. Verify the shared-budget evidence in section 6.5 before using that scenario to study memory contention.

## 12. Figures and interpretation

For each workload, align offered load, successful throughput, request outcomes and p99 with memory usage, recommendation bounds and applied allocation. Mark OOMs and resize events. Show the recommendation-to-patch and patch-to-application delays for individual attempts. Pair whole-hour summaries with quarter counts so quiet intervals and gaps remain visible. For RQ4, show both pods and the shared budget on one time axis.

Report observed differences in memory, latency and failed requests with their denominators. For each single-pod VPA policy, report its time-weighted mean applied allocation and the percentage saved relative to the stated fixed static allocation. A request percentile describes the requests in that run. Each selected tuned result was chosen on the same case used to report it. The single-pod findings apply to the five calibrated profiles on one arrival pattern. Use the calibration measurements to interpret how service time and request overlap affect the memory demand seen by VPA. The four history intervals bound the conclusions about memory aging.
