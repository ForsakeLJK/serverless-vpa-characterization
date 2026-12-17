## Experimental Analysis

Across four workloads, all 64 runs with the Kubernetes Vertical Pod Autoscaler (VPA) recorded more out-of-memory (OOM) kills and higher request error rates than the corresponding fixed allocation (Static). Yet in every one of those runs, the 99.99th percentile (p99.99) of latency among successful requests was lower. We examine how these outcomes varied across replays and then consider a separate experiment in which two independently scaled PageRank pods shared a node.

### Experiments and comparison groups

Each single-pod run replayed the same 10,717 scheduled arrivals over one hour. Static held memory fixed. Default used the accelerated VPA baseline. We varied two settings that govern how the recommender uses memory observations.

| VPA policy | Memory aggregation interval | Histogram decay half-life |
|---|---:|---:|
| Default | 15 min | 15 min |
| Tune-1 | 5 min | 15 min |
| Tune-2 | 15 min | 5 min |
| Tune-3 | 5 min | 5 min |

For Matmul, PageRank, pointer chase and STREAM, each VPA policy ran four times. The original run and the three repeats (rep-001, rep-002 and rep-003) used the same workload configuration, calibration, initial allocation and arrival schedule for each condition. We used the valid replacement for a STREAM Default run in rep-001 whose collector data were incomplete.

Figures 1–4 and 6 show each VPA run separately. Each column represents one workload. The top row shows its single Static run. In Figures 1, 2, 4 and 6, the dashed line marks that reference. In Figure 3, it marks the fraction of the hour covered by the first five minutes. Comparisons with Default use the same workload and batch. CRUD had one run per policy and is reported separately.

### Utilization gains depend on the workload and policy

Tune-1 exceeded Static in all 16 runs across the four workloads (Figure 1). Default also exceeded Static in every replay of PageRank, pointer chase and STREAM, but fell below Static in all four Matmul runs.

![Utilization by replay, with all Tune-1 values above their workload's Static reference](figures/replays-utilization.svg)

*Figure 1. Pointer chase was the only workload for which the same policy led in all four batches. Each bar averages the fraction of the applied memory allocation in use at each available one-second sample.*

On pointer chase, Tune-3 achieved the highest mean utilization in every batch, ranging from 8.0% to 9.7% against 5.6% for Static. On PageRank, Tune-3 led in the original batch (11.3%) but ranked last among VPA policies in all three repeats (7.3%, 5.5% and 9.7%). Only the second repeat fell below Static's 7.1%. On STREAM, Tune-3 ranked first in rep-001 and last among VPA policies in the other three batches.

### OOM kills increase under VPA and often cluster early

Every VPA run recorded more OOM kills than its workload's Static reference (Figure 2). Matmul recorded 13–35 kills under VPA compared with two under Static. PageRank recorded 24–46 against 17, and STREAM recorded 27–63 against 25. On pointer chase, Static recorded one kill. Fifteen VPA runs recorded 10–28 kills, while Tune-3 in rep-003 recorded 120.

![Hourly OOM counts for all 64 VPA runs and the four Static references](figures/replays-kills.svg)

*Figure 2. Hourly OOM counts exceeded Static in all four batches. Counts include both processes killed within a running container and container exits that Kubernetes attributed to an OOM kill.*

The first five minutes accounted for 8.3% of the hour and 10.0–81.8% of each VPA run's kills (Figure 3). Under Default, at least three quarters of the kills occurred in this interval on Matmul and pointer chase in every batch. The corresponding shares ranged from 34.2% to 53.8% on PageRank and from 28.8% to 47.2% on STREAM.

![First-five-minute shares of hourly OOM kills for each workload, policy and batch](figures/replays-early.svg)

*Figure 3. The first five minutes accounted for a disproportionate share of OOM kills in every VPA run. The dark segment shows the share of kills in the first five minutes and the light segment covers the remaining 55 minutes. The dashed line marks 8.3% of the hour. The 100% shares for Static on Matmul and pointer chase represent just two kills and one kill, respectively.*

The lowest early share came from pointer chase under Tune-3 in rep-003. The first five minutes saw 12 kills, more than in any earlier run of that configuration. Yet these accounted for just 10% of the total because the container's OOM counter recorded another 101 kills in about 32 seconds around minute 34. Across the hour, 105 kills occurred within running containers and 15 corresponded to container restarts.

### Request errors vary widely at similar OOM counts

Every VPA run had a higher request error rate than its Static reference (Figure 4). Under Default, the error rate ranged from 13.88% to 20.51% on Matmul and from 10.40% to 15.97% on pointer chase. Static recorded 2.79% and 0.92%, respectively. On PageRank and STREAM, Static already lost more than one in five requests. Even the lowest Default error rates reached 30.92% and 34.14%, respectively.

![Error rates by workload and policy, showing the wide spread of Tune-3 results](figures/replays-errors.svg)

*Figure 4. Tune-3 had the widest observed range of error rates on each workload. Each bar gives the percentage of 10,717 requests that returned an error.*

For Tune-3, the difference between the highest and lowest error rates exceeded 40 percentage points on every workload. For Default, it remained below 10 points on each. Pointer chase showed the largest spread under Tune-3. The error rate reached 70.71% in rep-001 with 26 kills and fell to 10.12% in rep-003 with 120 kills. Even identical counts could accompany different outcomes. Under Tune-1, pointer chase recorded 24 kills in both rep-002 and rep-003, but the error rates were 16.81% and 66.12%, respectively.

### Most request errors occur during recovery from an OOM kill

Across the 64 single-pod VPA runs, the client recorded 266,686 errors among 685,888 requests. Of these errors, 250,683 (94.00%) occurred during container recovery after an OOM kill. Another 478 (0.18%) coincided with a process kill inside a running container. The remaining 15,525 (5.82%) fell outside both intervals (Figure 5).

We classified each error by the time the client recorded the failure. A recovery window began at the container's OOM termination time and ended at the first subsequent Ready transition of the pod after a restart. If readiness never returned during observation, we counted errors through the end of the run. For process kills, we used the interval between consecutive memory samples in which the container's OOM kill counter increased. When the intervals overlapped, we counted the error once under recovery.

![Error counts by timing and workload. The share outside both windows falls from 5.82% to 1.51% with a one-second tolerance.](figures/replays-error-timing.svg)

*Figure 5. PageRank had the largest share of errors outside the recorded windows (8.80%). Counts pool the 16 VPA runs per workload. “Process only” excludes errors during recovery. The upper bar shows the fraction of all errors in that row outside both windows using recorded timestamps. The lower bar extends each window by one second at both ends.*

Kubernetes recorded termination and readiness transitions with whole-second precision, and the memory sampler ran approximately once per second. To assess sensitivity to this resolution, we extended both types of window by one second on each side. The number of errors outside the windows fell to 4,018 (1.51%). PageRank showed the largest change, from 8.80% to 1.14%. With this tolerance, STREAM had the largest remaining share (1.88%).

### Lower latency among successful requests often accompanies more failures

All 64 VPA runs had a lower successful-request p99.99 than their respective Static references (Figure 6). The size of the difference varied considerably. On Matmul, p99.99 ranged from 1.13 to 1.28 seconds across all policies. On STREAM, it fell from 77.65 seconds under Static to 1.12–11.11 seconds under Tune-3.

![Successful-request p99.99 latency by replay, with separate scales for the four workloads](figures/replays-p9999.svg)

*Figure 6. Tune-3 had the lowest p99.99 in all four PageRank batches and in three of the four STREAM batches. On STREAM in rep-001, Tune-1 recorded 9.43 seconds compared with 11.11 seconds for Tune-3. Latency runs from scheduled arrival to completion for successful requests. Each workload has its own linear scale starting at zero.*

PageRank illustrates how much the population of successful requests can change. In the original Tune-3 run, 62.21% of requests succeeded and their p99.99 was 51.65 seconds. Across the three repeats, p99.99 fell to 3.64–5.11 seconds, but only 14.71–27.91% of arrivals succeeded.

To assess whether tuning improved both outcomes, we compared each tuned policy with Default on the same workload in the same batch. Of 48 comparisons (three tuned policies × four workloads × four batches), only five had both a strictly lower p99.99 and a strictly lower error rate. The table lists every policy meeting both criteria, using unrounded values.

| Workload | Original | rep-001 | rep-002 | rep-003 |
|---|---|---|---|---|
| Matmul | Tune-2 | Tune-1 | None | None |
| PageRank | Tune-1, Tune-2 | None | None | None |
| Pointer chase | None | None | None | Tune-2 |
| STREAM | None | None | None | None |

No workload–policy combination improved both measures in more than one batch. In rep-003, Tune-2 on pointer chase reduced p99.99 from 0.677 to 0.654 seconds and the error rate from 15.83% to 13.16%. On PageRank, Tune-2 improved both outcomes in the original batch but had a higher p99.99 than Default in all three repeats. In rep-003, for example, the error rate fell from 39.76% to 37.89% while p99.99 rose from 43.75 to 57.03 seconds.

### CRUD completed every request under all five policies

In the original batch, CRUD recorded no OOM kills or errors. Mean utilization ranged from 13.3% to 13.6% under VPA, below Static's 16.1%. Default had the lowest latency at every plotted percentile, with a p99 of 51.3 ms compared with 53.5 ms under Static. The repeat batches did not include CRUD.

### Contention affects the two PageRank pods unequally

In a separate experiment with one replay per placement, we compare two PageRank pods, the neighbor and the target, each running alone and then together under Default. Each pod receives the same arrival stream in its solo and paired runs. Figure 7 aligns the request outcomes so that each column follows one pod across the two placements.

| Neighbor | Target |
|:---:|:---:|
| ![Neighbor running alone](figures/neighbor-solo-outcomes.png) | ![Target running alone](figures/target-solo-outcomes.png) |
| (a) Neighbor alone | (b) Target alone |
| ![Neighbor sharing the node](figures/neighbor-paired-outcomes.png) | ![Target sharing the node](figures/target-paired-outcomes.png) |
| (c) Neighbor in contention | (d) Target in contention |

*Figure 7. PageRank request outcomes per minute. Green denotes successes, red denotes errors, and red triangles mark OOM kills. Blank intervals have no scheduled arrivals.*

The neighbor's error rate rises from 7.4% when alone to 62.5% in contention, with 847 and 7,163 errors, respectively, out of 11,464 requests. The left column shows where the outcomes diverge. When the neighbor runs alone, errors concentrate near the start. In contention, they recur around minutes 23–28 and dominate the final period of activity after minute 38. The target's error rate also increases, from 1.3% to 8.4% (139 to 870 errors out of 10,411 requests). Its errors in contention remain concentrated in the opening minutes.

### Both pods experience deferred memory increases

The memory traces in Figure 8 show a persistent gap between the VPA recommendation and the allocation in force. Around minute five, the neighbor's recommendation reaches approximately 5,271 MiB while its allocation remains at 3,683 MiB. The gap persists through the end of the replay. The target's recommendation reaches approximately 4,083 MiB while its allocation remains at 2,838 MiB. The kubelet reports insufficient memory and defers both increases.

| Neighbor | Target |
|:---:|:---:|
| ![Neighbor recommendation remains above its applied allocation through minute 60](figures/neighbor-paired-memory.png) | ![Target recommendation remains above its applied allocation until approximately minute 45](figures/target-paired-memory.png) |

*Figure 8. Memory usage and VPA recommendations in contention. The orange line shows the VPA target, the black line shows the allocation in force, and the blue line shows sampled usage. Red triangles mark OOM kills.*

Only the target's gap closes. Around minute 45, the orange line falls toward the black line as the recommendation decreases. The earlier increase to 4,083 MiB never takes effect. For the neighbor, the recommendation stays above the allocation even as OOM kills recur during the final period of activity. The persistent gap coincides with the prolonged request failures in Figure 7(c).

### Both pods experience longer tails and more OOM kills

Figure 9 shows that contention also affects requests that complete successfully. For both pods, the latency curve in contention lies above the solo curve at every plotted percentile. The target's p99 rises from 2.57 to 3.88 seconds, and the neighbor's rises from 3.75 to 6.95 seconds. By p99.9, the target takes about 7.2 seconds in contention compared with 2.9 seconds alone. The neighbor takes about 10.1 seconds compared with 5.4 seconds alone.

![Tail latency and OOM kills for the target and neighbor when alone and in contention](figures/contention-latency-and-oom-kills.png)

*Figure 9. PageRank service quality under co-location. The left panel compares successful-request latency. The right panel compares hourly OOM kill counts.*

OOM kills rise from 4 to 11 for the target and from 14 to 39 for the neighbor. The proportional increase is similar for both pods, despite the much larger increase in the neighbor's error rate. The request timelines show how the two pods differ. The target completes most requests after the opening burst, while the neighbor experiences repeated periods in which most arrivals fail.

## Discussion

### Mean utilization can conceal brief periods of memory pressure

Mean utilization gives each sampled second equal weight. Short bursts of demand can exhaust the available memory even when usage stays low for much of the hour. Tune-1 illustrates the distinction across all four repeated workloads. Each of its 16 runs achieved higher mean utilization than Static, yet each also recorded more OOM kills and request errors. The concentration of kills in the first five minutes suggests that this interval deserves separate attention when evaluating a policy.

### Interruption timing and successful-request latency

The timing of failures helps explain why similar OOM counts can accompany very different error rates. A kill that terminates the container can interrupt requests in flight and leave new arrivals without service until the pod recovers. A process kill can leave the container running, as the burst of kills on pointer chase under Tune-3 in rep-003 illustrates. The duration of recovery and the number of arrivals during it therefore matter when interpreting the hourly count.

Figure 5 places 94.18% of errors within a recorded recovery or process-kill window. This overlap does not establish the cause of each failure. The client can detect a disconnection before Kubernetes records termination, and a Ready transition does not establish when the client could reach the service. In a wider sensitivity check, 2,840 errors (1.06%) still fell outside both windows after extending them by five seconds at each end. All were connection refusals. The logs do not establish why those connections failed.

Only successful requests enter the reported latency distribution. For PageRank under Tune-3 in rep-002, a p99.99 of 5.11 seconds describes the 1,576 requests that succeeded out of 10,717 arrivals. Comparing this value alone with Default's 48.24 seconds would obscure the difference in completion rates, 14.71% versus 69.08%. Reporting both outcomes makes that trade-off visible.

### A higher VPA target does not guarantee more memory

In the paired PageRank run, the kubelet deferred both recommended increases. The target resumed serving most requests while its recommendation still exceeded its allocation. The neighbor continued to experience OOM kills and errors as demand returned. Figures 7 and 8 show why the timing of the gap matters. For the neighbor, the gap persisted into the final burst of arrivals.

### Scope and repeatability

The direction of the differences in OOM counts, error rates and successful-request p99.99 relative to Static was consistent across the 64 VPA runs. Each workload had only one Static reference, so these comparisons cannot estimate run-to-run variation under Static. The 48 tuning comparisons also share Default runs within each workload and batch. Their counts describe the observed replays and do not estimate the probability that a policy will improve both outcomes.

Each of the 64 VPA runs had fewer than 10,000 successful requests (1,576–9,632). With linear interpolation, each p99.99 therefore falls between the two longest successful-request latencies in that run. A single slow completion can substantially change this estimate.

Four runs per VPA condition reveal substantial variation, especially in Tune-3 error rates, but leave its cause unresolved. CRUD and the solo and paired PageRank placements each have one run per condition. Their results describe those particular runs.

## Supplementary figures by batch

The [p99 comparison](figures/replays-p99.svg) uses the same layout as Figure 6. The original plots include CRUD. The repeat plots use the same Static references. The latency curves show p99, p99.5, p99.9 and p99.99 among successful requests.

| Batch | Utilization | OOM kills | Early kills | Request errors | Tail latency |
|---|---|---|---|---|---|
| Original | [Mean](figures/all-workloads-mean-memory-utilization.png) | [Count](figures/all-workloads-oom-failures.png) | [Count and share](figures/all-workloads-oom-counts-and-shares.png) | [Rate](figures/all-workloads-request-error-rates.png) | [Percentiles](figures/all-workloads-latency-percentiles.png) |
| rep-001 | [Mean](figures/rep-001-mean-memory-utilization.png) | [Count](figures/rep-001-oom-failures.png) | [Count and share](figures/rep-001-oom-counts-and-shares.png) | [Rate](figures/rep-001-request-error-rates.png) | [Percentiles](figures/rep-001-latency-percentiles.png) |
| rep-002 | [Mean](figures/rep-002-mean-memory-utilization.png) | [Count](figures/rep-002-oom-failures.png) | [Count and share](figures/rep-002-oom-counts-and-shares.png) | [Rate](figures/rep-002-request-error-rates.png) | [Percentiles](figures/rep-002-latency-percentiles.png) |
| rep-003 | [Mean](figures/rep-003-mean-memory-utilization.png) | [Count](figures/rep-003-oom-failures.png) | [Count and share](figures/rep-003-oom-counts-and-shares.png) | [Rate](figures/rep-003-request-error-rates.png) | [Percentiles](figures/rep-003-latency-percentiles.png) |
