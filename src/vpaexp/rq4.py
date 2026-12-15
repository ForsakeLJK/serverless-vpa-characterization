"""Deploy and collect a calibrated single-stream or shared-budget campaign observation."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
import csv
import urllib.request
from dataclasses import asdict
from contextlib import ExitStack
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from vpaexp import config, metrics
from vpaexp.cluster import Kubectl, MetricsApiPoller, Profile, WatchRecorder, check_cpu_policy, component_versions, extract_audit
from vpaexp.config import MI
from vpaexp.workload import Workload, tuning_observations
from vpaexp.loadgen import replay_async
from vpaexp.records import load_run, parse_cpu, parse_memory
from vpaexp.run import RunPlan, clean_state, cluster_run_lock, write_json

BUDGET = 6656 * MI
SAMPLER_MEMORY = 128 * MI  # two 64 MiB samplers, or one 128 MiB sampler for isolated controls
NEIGHBOR = "function-neighbor"


def capacity(kc: Kubectl, pods: set[str] | None = None) -> dict[str, Any]:
    """Use kubectl's effective pod request totals, including init containers and overhead."""
    node, = kc.json("get", "nodes", namespaced=False)["items"]
    name = node["metadata"]["name"]
    description = kc.run("describe", "node", name, namespaced=False)
    # During in-place resize some kubectl clients use different request values
    # for the node footer and the per-pod rows. Use the rows for every total.
    table = description.partition("Non-terminated Pods:")[2].partition("Allocated resources:")[0]
    count = re.match(r"\s*\((\d+) in total\)", table)
    if not count:
        raise ValueError("cannot read the non-terminated pod count from kubectl describe node")
    memory_requests = {}
    allocated_cpu_m = 0
    for row in table.splitlines():
        fields = row.split()
        if len(fields) >= 10 and fields[3].endswith("%)"):
            namespace, pod = fields[:2]
            memory_requests[f"{namespace}/{pod}"] = parse_memory(fields[6])
            allocated_cpu_m += parse_cpu(fields[2])
    if len(memory_requests) != int(count[1]):
        raise ValueError("incomplete non-terminated pod request table in kubectl describe node")
    alloc = node["status"]["allocatable"]
    state = {"node": name, "machine_id": node["status"]["nodeInfo"]["machineID"], "allocatable_memory": parse_memory(alloc["memory"]),
            "allocated_memory": sum(memory_requests.values()), "allocatable_cpu_m": parse_cpu(alloc["cpu"]),
            "allocated_cpu_m": allocated_cpu_m,
            "memory_pressure": next(c["status"] for c in node["status"]["conditions"] if c["type"] == "MemoryPressure")}
    if pods:
        functions = {f"{kc.namespace}/{pod}": pod for pod in pods}
        if not functions.keys() <= memory_requests.keys():
            raise ValueError("missing function in node resource accounting")
        state["function_requests"] = {pod: memory_requests[key] for key, pod in functions.items()}
        state["other_pod_requests"] = {key: value for key, value in memory_requests.items() if key not in functions}
        state["other_requests"] = sum(state["other_pod_requests"].values())
    return state


def workload_budget(state: dict[str, Any]) -> int:
    """Available just after reset, before creating functions or their samplers."""
    return int(state["allocatable_memory"] - state["allocated_memory"] - SAMPLER_MEMORY)


def preflight_capacity(kc: Kubectl, ample: bool, target_budget: int = BUDGET) -> dict[str, Any]:
    """Allow the old VPA pods' requests to drain after a component rollout."""
    deadline = time.monotonic() + 90
    state = capacity(kc)
    while not ample and workload_budget(state) != target_budget:
        if time.monotonic() >= deadline:
            node = state["node"]
            raise ValueError(
                f"effective workload budget is {workload_budget(state) / MI:g} MiB; expected {target_budget / MI:g} MiB "
                f"after waiting for rollout accounting. Allocatable {state['allocatable_memory'] / MI:g} MiB, "
                f"pod requests {state['allocated_memory'] / MI:g} MiB, samplers {SAMPLER_MEMORY / MI:g} MiB. "
                f"Check scripts/rq4-budget.sh plan and kubectl describe node {node}."
            )
        time.sleep(3)
        state = capacity(kc)
    return state


def reservation_plan(kc: Kubectl, target_budget: int = BUDGET) -> dict[str, Any]:
    if kc.json("get", "pods", "-l", "app in (function,function-neighbor,sampler)")["items"]:
        raise ValueError("finish the active experiment and remove its function and sampler pods first")
    state = capacity(kc)
    cfg = json.loads(
        kc.run("get", "--raw", f"/api/v1/nodes/{state['node']}/proxy/configz", namespaced=False))["kubeletconfig"]
    current = parse_memory(cfg.get("systemReserved", {}).get("memory", "0"))
    desired = current + workload_budget(state) - target_budget
    if desired < 0:
        raise ValueError("existing reservations cannot yield the requested budget")
    return {**state, "sampler_memory": SAMPLER_MEMORY, "effective_budget": workload_budget(state),
            "target_budget": target_budget, "system_reserved_bytes": current, "desired_system_reserved_bytes": desired}


def remove_workloads(kc: Kubectl, apps: list[str]) -> None:
    for app in apps:
        sampler = "sampler" if app == config.APP else "sampler-neighbor"
        kc.run("delete", "vpa", app, "--ignore-not-found")
        kc.run("delete", "deployment", app, "--ignore-not-found", "--cascade=foreground")
        kc.run("delete", "pod", sampler, "--ignore-not-found")
        if app == NEIGHBOR:
            kc.run("delete", "service", app, "--ignore-not-found")


async def replay_pair(plans: dict[str, RunPlan], urls: dict[str, str], kc: Kubectl, root: Path,
                      pods: set[str] | None = None) -> None:
    loop = asyncio.get_running_loop()
    origin = time.time() + 1, loop.time() + 1
    duration = next(iter(plans.values())).duration_s
    for plan in plans.values():
        path = plan.out_dir / "run.json"
        meta = json.loads(path.read_text())
        write_json(path, meta | {"replay_start": origin[0]})

    drained = asyncio.Event()

    async def observe() -> None:
        with (root / "node.jsonl").open("w") as stream:
            while True:
                try:
                    state = await asyncio.to_thread(capacity, kc, pods)
                except (ValueError, RuntimeError) as exc:
                    state = {"collection_error": str(exc)}
                state["t"] = time.time()
                if Path("/proc/meminfo").exists():
                    state["mem_available"] = next(line for line in Path("/proc/meminfo").read_text().splitlines()
                                                  if line.startswith("MemAvailable:"))
                elif "node" in state:
                    raw = await asyncio.to_thread(kc.run, "get", "--raw",
                            f"/api/v1/nodes/{state['node']}/proxy/stats/summary", namespaced=False, check=False)
                    if raw:
                        state["available_bytes"] = json.loads(raw)["node"]["memory"].get("availableBytes")
                stream.write(json.dumps(state) + "\n")
                stream.flush()
                left = origin[1] + duration - loop.time()
                if left > 0:
                    await asyncio.sleep(min(1, left))
                elif drained.is_set():
                    return
                else:
                    await asyncio.sleep(1)

    async def drive(app: str, plan: RunPlan) -> None:
        workload = plan.workload or Workload.load("pagerank")
        await replay_async(urls[app], plan.schedule, workload.payload, None,
                           plan.out_dir / "client.csv", workload.validate, origin, duration)
        path = plan.out_dir / "run.json"
        write_json(path, json.loads(path.read_text()) | {"client_finished": time.time()})

    async with asyncio.TaskGroup() as group:
        group.create_task(observe())
        async with asyncio.TaskGroup() as drivers:
            for app, plan in plans.items():
                drivers.create_task(drive(app, plan))
        drained.set()


@cluster_run_lock()
def execute_campaign(profile: Profile, plans: dict[str, RunPlan], root: Path, fixed_budget: int | None) -> None:
    ample = fixed_budget is None
    setup_start = time.time()
    target = plans[config.APP]
    if target.setting == "tuned" and target.duration_s == 3600:
        observations = tuning_observations(root.parent, target.extra or {})
        if not any(meta["setting"] == "default" for _, meta in observations):
            raise ValueError("a full accelerated baseline is required before tuning this case")
        configurations = [meta["vpa_flags"] for _, meta in observations]
        if target.flags and asdict(target.flags) in configurations:
            raise ValueError("this configuration already has an observation for this case")
        if sum(meta["setting"] == "tuned" for _, meta in observations) >= 3:
            raise ValueError("this case already has three tuning candidates")
    root.mkdir(parents=True, exist_ok=False)
    kc = Kubectl(profile.context, profile.namespace)
    # A previous interrupted paired run can have left a second Deployment on the node.
    remove_workloads(kc, [NEIGHBOR])
    clean_state(kc, next((p.flags for p in plans.values() if p.flags), config.campaign_flags()))
    before = preflight_capacity(kc, ample, BUDGET if fixed_budget is None else fixed_budget)
    budget = workload_budget(before)
    startup = sum(p.allocation.memory_bytes for p in plans.values())
    if startup > budget:
        raise ValueError(f"startup requests of {startup / MI:g} MiB exceed available workload memory")
    versions = component_versions(kc)
    urls: dict[str, str] = {}
    pods: dict[str, str] = {}
    samplers: dict[str, str] = {}
    started = time.time()
    base = urlsplit(profile.function_url)
    if base.port != config.NODE_PORT or not base.hostname:
        raise ValueError("RQ4 expects the profile function URL to use the target NodePort 30080")
    write_json(root / "capacity.json", {**before, "effective_budget": budget, "ample_memory": ample})
    with ExitStack() as cleanup:
        cleanup.callback(remove_workloads, kc, list(plans))
        vpas = []
        for index, (app, plan) in enumerate(plans.items()):
            plan.out_dir.mkdir()
            port = config.NODE_PORT + index
            urls[app] = urlunsplit(base._replace(netloc=base.netloc.rsplit(":", 1)[0] + f":{port}"))
            workload = plan.workload or Workload.load("pagerank")
            dep = config.deployment_manifest(profile.namespace, workload.image, plan.allocation, plan.concurrency_cap, app)
            container = dep["spec"]["template"]["spec"]["containers"][0]
            container["env"].extend({"name": k, "value": v} for k, v in workload.environment.items())
            service = config.service_manifest(profile.namespace, app, port)
            kc.apply(dep, service)
            kc.run("rollout", "status", f"deployment/{app}", "--timeout=180s")
            pod, = kc.json("get", "pods", "-l", f"app={app}")["items"]
            pods[app] = pod["metadata"]["name"]
            ready_at = next(c["lastTransitionTime"] for c in pod["status"]["conditions"] if c["type"] == "Ready")
            status = pod["status"]["containerStatuses"][0]
            cid, image_id = status["containerID"], status["imageID"]
            calibration = (plan.extra or {}).get("calibration")
            if calibration and (calibration["image_id"] != image_id or calibration["machine_id"] != before["machine_id"]):
                raise ValueError("deployed image or testbed differs from calibration")
            sampler = samplers[app] = "sampler" if index == 0 else "sampler-neighbor"
            sampler_image = os.environ.get("VPAEXP_SAMPLER_IMAGE") or profile.image
            sampler_spec = config.sampler_manifest(profile.namespace, sampler_image, cid, sampler, 128 // len(plans))
            sampler_spec["spec"]["containers"][0]["command"].extend(["--identity-file", "/data/identity"])
            # Read the pod's disk-backed log volume even while the workload is in restart backoff.
            uid = pod["metadata"]["uid"]
            volume = f"/var/lib/kubelet/pods/{uid}/volumes/kubernetes.io~empty-dir/worker-events"
            sampler_spec["spec"]["volumes"].append(
                {"name": "worker-events", "hostPath": {"path": volume, "type": "Directory"}})
            sampler_spec["spec"]["containers"][0]["volumeMounts"].append(
                {"name": "worker-events", "mountPath": "/worker-events", "readOnly": True})
            kc.apply(sampler_spec)
            kc.run("wait", "--for=condition=Ready", f"pod/{sampler}", "--timeout=120s")
            # Record PID 1's actual CPU affinity and memory placement for the ARM pilot.
            (plan.out_dir / "process-status.txt").write_text(kc.run("exec", pods[app], "--", "cat", "/proc/1/status"))
            (plan.out_dir / "numa-maps.txt").write_text(kc.run("exec", pods[app], "--", "cat", "/proc/1/numa_maps"))
            quotas = check_cpu_policy(kc, pod, sampler)
            req = urllib.request.Request(urls[app], data=json.dumps(workload.payload).encode(),
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=120) as resp:
                warmup = json.load(resp)
                if not workload.validate(warmup):
                    raise ValueError(f"{app}: incorrect warmup result")
            context = warmup.get("calibration_context")
            if calibration and context != calibration.get("handler_context"):
                raise ValueError(f"{app}: handler environment differs from calibration")
            with (plan.out_dir / "schedule.csv").open("w") as schedule_file:
                writer = csv.writer(schedule_file)
                writer.writerow(["request_id", "offset_s"])
                writer.writerows(enumerate(plan.schedule))
            ceiling = budget if not ample else before["allocatable_memory"] - profile.system_reserve_memory_bytes
            vpa = config.vpa_manifest(profile.namespace, ceiling, app) if plan.flags else None
            if vpa:
                vpas.append(vpa)
            write_json(plan.out_dir / "run.json", {
                "setting": plan.setting, "window": plan.slice_name, "rep": plan.rep, "profile": profile.name, "k": plan.k,
                "replay_start": None, "replay_duration_s": plan.duration_s, "phase_boundary_s": plan.phase_boundary_s,
                "requests_scheduled": len(plan.schedule), "timeout_s": None,
                "payload": workload.payload, "workload": workload.definition(), "handler_context": context, "campaign": True,
                "machine_id": before["machine_id"], "ready_at": ready_at, "cpu_max": quotas[cid], "setup_start": setup_start,
                "image_id": image_id, "ceiling_bytes": ceiling,
                "configured_reserve_bytes": profile.system_reserve_memory_bytes,
                "other_requests_and_sampler_bytes": before["allocatable_memory"] - budget, "allocation": vars(plan.allocation),
                "vpa_flags": vars(plan.flags) if plan.flags else None, "versions": versions,
                "manifests": {"deployment": dep, "vpa": vpa, "service": service, "sampler": sampler_spec}, "pod": {"name": pods[app], "uid": pod["metadata"]["uid"],
                "container_id": cid}, **(plan.extra or {})})
            watch = WatchRecorder(kc, plan.out_dir / "watch.jsonl", app=app, pod_name=pods[app])
            poller = MetricsApiPoller(kc, pods[app], plan.out_dir / "metrics_api.jsonl", sampler=sampler, container_id=cid)
            poller.start()
            cleanup.callback(poller.stop)
            watch.start()
            cleanup.callback(watch.stop)
        installed = capacity(kc, set(pods.values()))
        if sum(installed["function_requests"].values()) != startup:
            raise ValueError("startup allocations differ from sizing before replay")
        installed_budget = installed["allocatable_memory"] - installed["other_requests"]
        if installed_budget != budget:
            write_json(root / "capacity-installed.json", installed)
            raise ValueError(f"workload budget changed during setup: expected {budget / MI:g} MiB, "
                             f"observed {installed_budget / MI:g} MiB; see {root / 'capacity-installed.json'}")
        if vpas:
            kc.apply(*vpas)
        try:
            asyncio.run(replay_pair(plans, urls, kc, root, set(pods.values())))
        finally:
            collection_start = time.time()
            for app, plan in plans.items():
                sampler = samplers[app]
                for file, command in [
                    ("sampler.csv", ["exec", sampler, "--", "cat", "/data/sampler.csv"]),
                    ("sampler.log", ["logs", sampler]),
                    ("container.log", ["logs", pods[app]]),
                    ("previous-container.log", ["logs", pods[app], "--previous"]),
                    ("final-pod.json", ["get", "pod", pods[app], "-o", "json"]),
                    ("final-events.json", ["get", "events", "--field-selector", f"involvedObject.name={pods[app]}", "-o", "json"]),
                    ("final-vpa.json", ["get", "vpa", "--field-selector", f"metadata.name={app}", "-o", "json"]),
                ]:
                    (plan.out_dir / file).write_text(kc.run(*command, check=False))
                collect_worker_events(kc, sampler, pods[app], plan.out_dir)
            (root / "node-events.json").write_text(kc.run(
                "get", "events", "-A", "--field-selector", f"involvedObject.kind=Node,involvedObject.name={before['node']}",
                "-o", "json", namespaced=False))
            audit = root / "audit.jsonl"
            extract_audit(profile.audit_log_cmd, started, audit)
            split_audit(audit, profile.namespace, pods, plans)
            for plan in plans.values():
                path = plan.out_dir / "run.json"
                meta = json.loads(path.read_text())
                end = meta["replay_start"] + plan.duration_s if meta["replay_start"] else None
                write_json(path, meta | {"replay_end": end, "collection_start": collection_start,
                                          "collection_end": time.time(),
                                          "drain_end": max(end, meta["client_finished"]) if end and "client_finished" in meta else None})
    with (root / "node.jsonl").open() as stream:
        snapshots = [json.loads(line) for line in stream]
    measured = [s["allocatable_memory"] - s["other_requests"] for s in snapshots if "other_requests" in s]
    failures = []
    budget_error = not measured or (not ample and any(b != budget for b in measured))
    for plan in plans.values():
        run = load_run(plan.out_dir)
        summary = metrics.as_json(run)
        if not len(run.samples.t) or not run.pods or (plan.flags and not run.recommendations):
            summary.update(valid=False, invalid_reason="incomplete RQ4 collector data")
        if not (plan.out_dir / "worker.jsonl").is_file():
            summary.update(valid=False, invalid_reason="missing worker events; see worker-collection-error.txt")
        if budget_error:
            summary.update(valid=False, invalid_reason="shared workload budget missing or changed during replay")
        write_json(plan.out_dir / "summary.json", summary)
        if not summary["valid"]:
            failures.append(f"{plan.out_dir}: {summary['invalid_reason']}")
    if failures:
        raise ValueError("\n".join(failures))


def collect_worker_events(kc: Kubectl, sampler: str, workload: str, out: Path) -> None:
    """The sampler can read the pod volume throughout a workload restart."""
    failures = []
    for pod, path in [(sampler, "/worker-events/worker.jsonl"), (workload, "/var/log/vpaexp/worker.jsonl")]:
        try:
            events = kc.run("exec", pod, "--", "cat", path)
        except RuntimeError as exc:
            failures.append(str(exc))
        else:
            (out / "worker.jsonl").write_text(events)
            return
    (out / "worker-collection-error.txt").write_text("\n".join(failures))


def split_audit(audit: Path, namespace: str, pods: dict[str, str], plans: dict[str, RunPlan]) -> None:
    """Route exact objects only; the target and neighbor pod names share a prefix."""
    with audit.open() as src, ExitStack() as stack:
        outputs = {}
        metrics_outputs = {}
        for app, plan in plans.items():
            output = stack.enter_context((plan.out_dir / "audit.jsonl").open("w"))
            metrics_outputs[pods[app]] = stack.enter_context((plan.out_dir / "recommender-samples.jsonl").open("w"))
            outputs[("pods", pods[app])] = output
            outputs[("verticalpodautoscalers", app)] = output
        for line in src:
            event = json.loads(line)
            ref = event.get("objectRef", {})
            if ref.get("apiGroup") == "metrics.k8s.io" and event.get("stage") == "ResponseComplete":
                for item in (event.get("responseObject") or {}).get("items", []):
                    meta = item["metadata"]
                    if meta["namespace"] == namespace and meta["name"] in metrics_outputs:
                        metrics_outputs[meta["name"]].write(json.dumps(item) + "\n")
                continue
            dest = outputs.get((ref.get("resource"), ref.get("name")))
            if dest is not None and ref.get("namespace") == namespace:
                dest.write(line)
