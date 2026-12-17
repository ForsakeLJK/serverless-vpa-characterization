## Experimental Analysis

Across four workloads, all 48 runs with the Kubernetes Vertical Pod Autoscaler (VPA) recorded more out-of-memory (OOM) kills and higher request error rates than the corresponding fixed allocation (Static). Yet in every one of those runs, the 99.99th percentile (p99.99) of latency among successful requests was lower. We examine how these outcomes varied across replays and then consider a separate experiment in which two independently scaled PageRank pods shared a node.

### Experiments and comparison groups

Each single-pod run replayed the same 10,717 scheduled arrivals over one hour. Static held memory fixed. Default used the accelerated VPA baseline. We varied two settings that govern how the recommender uses memory observations.

| VPA policy | Memory aggregation interval | Histogram decay half-life |
|---|---:|---:|
| Default | 15 min | 15 min |
| Tune-1 | 5 min | 15 min |
| Tune-2 | 15 min | 5 min |
| Tune-3 | 5 min | 5 min |

For Matmul, PageRank, pointer chase and STREAM, each VPA policy ran three times. The original run and the two repeats (rep-001 and rep-002) used the same workload configuration, calibration, initial allocation and arrival schedule for each condition. We used the valid replacement for a STREAM Default run in rep-001 whose collector data were incomplete.

Figures 1–5 show each VPA run separately. Each column represents one workload. The top row shows its single Static run. In Figures 1, 2, 4 and 5, the dashed line marks that reference. In Figure 3, it marks the fraction of the hour covered by the first five minutes. Comparisons with Default use the same workload and batch. CRUD had one run per policy and is reported separately.

### Utilization gains depend on the workload and policy

Tune-1 exceeded Static in all 12 runs across the four workloads (Figure 1). Default also exceeded Static in every replay of PageRank, pointer chase and STREAM, but fell below Static in all three Matmul runs.

![Utilization by replay, with all Tune-1 values above their workload's Static reference](figures/replays-utilization.svg)

*Figure 1. Pointer chase was the only workload for which the same policy led in all three batches. Each bar averages the fraction of the applied memory allocation in use at each available one-second sample.*

On pointer chase, Tune-3 achieved the highest mean utilization in every batch, ranging from 8.0% to 8.7% against 5.6% for Static. On PageRank, the same policy went from the highest utilization in the original batch (11.3%) to the lowest among VPA policies in both repeats (7.3% and 5.5%). The last value fell below Static's 7.1%. On STREAM, Tune-3 ranked last, first and last across the three batches.

### OOM kills increase and concentrate early in the replay

The difference in OOM counts between VPA and Static persisted across all three batches (Figure 2). Matmul recorded 13–26 kills under VPA compared with two under Static. Pointer chase recorded 10–28 compared with one. Even where Static already experienced frequent kills, the lowest VPA counts exceeded the reference. PageRank recorded 24–46 kills against 17, and STREAM recorded 27–63 against 25.

![Hourly OOM counts for all 48 VPA runs and the four Static references](figures/replays-kills.svg)

*Figure 2. Every VPA run recorded more OOM kills than its workload's Static reference. All panels use the same hourly count scale.*

The first five minutes accounted for 8.3% of the hour. Across the 48 VPA runs, the share of kills in that interval ranged from 26.7% to 81.8% (Figure 3). Under Default, at least three quarters of the kills occurred in this interval on Matmul and pointer chase. The early share varied more on PageRank and STREAM.

![First-five-minute shares of hourly OOM kills for each workload, policy and batch](figures/replays-early.svg)

*Figure 3. OOM kills clustered early under VPA. The dark segment shows the share of kills in the first five minutes and the light segment covers the remaining 55 minutes. The dashed line marks 8.3% of the hour. The 100% shares for Static on Matmul and pointer chase represent just two kills and one kill, respectively.*

The early share can fall even as the early count rises. On STREAM under Default, the original run recorded 17 of 36 kills in the first five minutes (47.2%). In rep-001, the early count rose to 20, but the total rose to 63, reducing the share to 31.7%. Kills after minute five more than doubled, from 19 to 43.

### Request errors vary widely at similar OOM counts

Every VPA run had a higher request error rate than its Static reference (Figure 4). Under Default, the error rate ranged from 13.88% to 19.20% on Matmul and from 10.40% to 15.97% on pointer chase. Static recorded 2.79% and 0.92%, respectively. On PageRank and STREAM, Static already lost more than one in five requests. Even the lowest Default error rates reached 30.92% and 34.14%, respectively.

![Error rates by workload and policy, showing the wide spread of Tune-3 results](figures/replays-errors.svg)

*Figure 4. Tune-3 had the widest observed range of error rates on each workload. Each bar gives the percentage of 10,717 requests that returned an error.*

For Tune-3, the difference between the highest and lowest error rates exceeded 40 percentage points on every workload. For Default, it remained below 10 points on each. Similar OOM counts could accompany very different outcomes even under the same policy. Pointer chase under Tune-1 recorded 23 kills in rep-001 and 24 in rep-002, yet the error rate fell from 61.57% to 16.81%.

### Lower latency among successful requests often accompanies more failures

All 48 VPA runs had a lower successful-request p99.99 than their respective Static references (Figure 5). The size of the difference varied considerably. On Matmul, p99.99 ranged from 1.13 to 1.28 seconds across all policies. On STREAM, it fell from 77.65 seconds under Static to 1.12–11.11 seconds under Tune-3.

![Successful-request p99.99 latency by replay, with separate scales for the four workloads](figures/replays-p9999.svg)

*Figure 5. Tune-3 had the lowest p99.99 in all three PageRank batches and in two of the three STREAM batches. On STREAM in rep-001, Tune-1 recorded 9.43 seconds compared with 11.11 seconds for Tune-3. Latency runs from scheduled arrival to completion for successful requests. Each workload has its own linear scale starting at zero.*

PageRank illustrates how much the population of successful requests can change. In the original Tune-3 run, 62.21% of requests succeeded and their p99.99 was 51.65 seconds. In the repeats, p99.99 fell to 3.83 and 5.11 seconds, but only 18.01% and 14.71% of arrivals succeeded.

To assess whether tuning improved both outcomes, we compared each tuned policy with Default on the same workload in the same batch. Of 36 comparisons (three tuned policies × four workloads × three batches), only four had both a strictly lower p99.99 and a strictly lower error rate. The table lists every policy meeting both criteria, using unrounded values.

| Workload | Original | rep-001 | rep-002 |
|---|---|---|---|
| Matmul | Tune-2 | Tune-1 | None |
| PageRank | Tune-1, Tune-2 | None | None |
| Pointer chase | None | None | None |
| STREAM | None | None | None |

No combination improved both measures twice. For example, on PageRank, Tune-2 reduced p99.99 from 78.08 to 54.72 seconds and the error rate from 37.32% to 31.92% in the original batch. In both repeats, Tune-2 had a higher p99.99 than Default (43.08 vs. 39.35 seconds in rep-001 and 74.02 vs. 48.24 seconds in rep-002). In rep-002, the error rate also rose from 30.92% to 40.35%.

### CRUD completed every request under all five policies

In the original batch, CRUD recorded no OOM kills or errors. Mean utilization ranged from 13.3% to 13.6% under VPA, below Static's 16.1%. Default had the lowest latency at every plotted percentile, with a p99 of 51.3 ms compared with 53.5 ms under Static. The repeat batches did not include CRUD.

### Contention affects the two PageRank pods unequally

In a separate experiment with one replay per placement, we compare two PageRank pods, the neighbor and the target, each running alone and then together under Default. Each pod receives the same arrival stream in its solo and paired runs. Figure 6 aligns the request outcomes so that each column follows one pod across the two placements.

| Neighbor | Target |
|:---:|:---:|
| ![Neighbor running alone](figures/neighbor-solo-outcomes.png) | ![Target running alone](figures/target-solo-outcomes.png) |
| (a) Neighbor alone | (b) Target alone |
| ![Neighbor sharing the node](figures/neighbor-paired-outcomes.png) | ![Target sharing the node](figures/target-paired-outcomes.png) |
| (c) Neighbor in contention | (d) Target in contention |

*Figure 6. PageRank request outcomes per minute. Green denotes successes, red denotes errors, and red triangles mark OOM kills. Blank intervals have no scheduled arrivals.*

The neighbor's error rate rises from 7.4% when alone to 62.5% in contention, with 847 and 7,163 errors, respectively, out of 11,464 requests. The left column shows where the outcomes diverge. When the neighbor runs alone, errors concentrate near the start. In contention, they recur around minutes 23–28 and dominate the final period of activity after minute 38. The target's error rate also increases, from 1.3% to 8.4% (139 to 870 errors out of 10,411 requests). Its errors in contention remain concentrated in the opening minutes.

### Both pods experience deferred memory increases

The memory traces in Figure 7 show a persistent gap between the VPA recommendation and the allocation in force. Around minute five, the neighbor's recommendation reaches approximately 5,271 MiB while its allocation remains at 3,683 MiB. The gap persists through the end of the replay. The target's recommendation reaches approximately 4,083 MiB while its allocation remains at 2,838 MiB. The kubelet reports insufficient memory and defers both increases.

| Neighbor | Target |
|:---:|:---:|
| ![Neighbor recommendation remains above its applied allocation through minute 60](figures/neighbor-paired-memory.png) | ![Target recommendation remains above its applied allocation until approximately minute 45](figures/target-paired-memory.png) |

*Figure 7. Memory usage and VPA recommendations in contention. The orange line shows the VPA target, the black line shows the allocation in force, and the blue line shows sampled usage. Red triangles mark OOM kills.*

Only the target's gap closes. Around minute 45, the orange line falls toward the black line as the recommendation decreases. The earlier increase to 4,083 MiB never takes effect. For the neighbor, the recommendation stays above the allocation even as OOM kills recur during the final period of activity. The persistent gap coincides with the prolonged request failures in Figure 6(c).

### Both pods experience longer tails and more OOM kills

Figure 8 shows that contention also affects requests that complete successfully. For both pods, the latency curve in contention lies above the solo curve at every plotted percentile. The target's p99 rises from 2.57 to 3.88 seconds, and the neighbor's rises from 3.75 to 6.95 seconds. By p99.9, the target takes about 7.2 seconds in contention compared with 2.9 seconds alone. The neighbor takes about 10.1 seconds compared with 5.4 seconds alone.

![Tail latency and OOM kills for the target and neighbor when alone and in contention](figures/contention-latency-and-oom-kills.png)

*Figure 8. PageRank service quality under co-location. The left panel compares successful-request latency. The right panel compares hourly OOM kill counts.*

OOM kills rise from 4 to 11 for the target and from 14 to 39 for the neighbor. The proportional increase is similar for both pods, despite the much larger increase in the neighbor's error rate. The request timelines show how the two pods differ. The target completes most requests after the opening burst, while the neighbor experiences repeated periods in which most arrivals fail.

## Discussion

### Mean utilization can conceal brief periods of memory pressure

Mean utilization gives each sampled second equal weight. Short bursts of demand can exhaust the available memory even when usage stays low for much of the hour. Tune-1 illustrates the distinction across all four repeated workloads. Each of its 12 runs achieved higher mean utilization than Static, yet each also recorded more OOM kills and request errors. The concentration of kills in the first five minutes suggests that this interval deserves separate attention when evaluating a policy.

### Interruption timing and successful-request latency

An OOM kill can interrupt requests in progress and leave a function unable to serve new arrivals while it recovers. The number of affected requests may therefore depend on how long recovery takes and how many arrivals occur during that interval. The error clusters in Figure 6 and the variation in error rates at similar kill counts in Figures 2 and 4 are consistent with this explanation. The observations do not identify the cause of each error.

Only successful requests enter the reported latency distribution. For PageRank under Tune-3 in rep-002, a p99.99 of 5.11 seconds describes the 1,576 requests that succeeded out of 10,717 arrivals. Comparing this value alone with Default's 48.24 seconds would obscure the difference in completion rates, 14.71% versus 69.08%. Reporting both outcomes makes that trade-off visible.

### A higher VPA target does not guarantee more memory

In the paired PageRank run, the kubelet deferred both recommended increases. The target resumed serving most requests while its recommendation still exceeded its allocation. The neighbor continued to experience OOM kills and errors as demand returned. Figures 6 and 7 show why the timing of the gap matters. For the neighbor, the gap persisted into the final burst of arrivals.

### Scope and repeatability

The direction of the differences in OOM counts, error rates and successful-request p99.99 relative to Static was consistent across the 48 VPA runs. Each workload had only one Static reference, so these comparisons cannot estimate run-to-run variation under Static. The 36 tuning comparisons also share Default runs within each workload and batch. Their counts describe the observed replays and do not estimate the probability that a policy will improve both outcomes.

Each of the 48 VPA runs had fewer than 10,000 successful requests (1,576–9,602). With linear interpolation, each p99.99 therefore falls between the two longest successful-request latencies in that run. A single slow completion can substantially change this estimate.

Three runs per VPA condition reveal substantial variation, especially in Tune-3 error rates, but leave its cause unresolved. CRUD and the solo and paired PageRank placements each have one run per condition. Their results describe those particular runs.

## Supplementary figures by batch

The [p99 comparison](figures/replays-p99.svg) uses the same layout as Figure 5. The original plots include CRUD. The repeat plots use the same Static references. The latency curves show p99, p99.5, p99.9 and p99.99 among successful requests.

| Batch | Utilization | OOM kills | Early kills | Request errors | Tail latency |
|---|---|---|---|---|---|
| Original | [Mean](figures/all-workloads-mean-memory-utilization.png) | [Count](figures/all-workloads-oom-failures.png) | [Count and share](figures/all-workloads-oom-counts-and-shares.png) | [Rate](figures/all-workloads-request-error-rates.png) | [Percentiles](figures/all-workloads-latency-percentiles.png) |
| rep-001 | [Mean](figures/rep-001-mean-memory-utilization.png) | [Count](figures/rep-001-oom-failures.png) | [Count and share](figures/rep-001-oom-counts-and-shares.png) | [Rate](figures/rep-001-request-error-rates.png) | [Percentiles](figures/rep-001-latency-percentiles.png) |
| rep-002 | [Mean](figures/rep-002-mean-memory-utilization.png) | [Count](figures/rep-002-oom-failures.png) | [Count and share](figures/rep-002-oom-counts-and-shares.png) | [Rate](figures/rep-002-request-error-rates.png) | [Percentiles](figures/rep-002-latency-percentiles.png) |
