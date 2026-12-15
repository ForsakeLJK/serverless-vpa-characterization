"""cgroup sampler (spec section 8.2). Standard library only; runs on the node.

Every second, reads the function container's cpu.stat, memory.current, memory.peak and
memory.events (cgroup v2) and appends one CSV row. Counters are written as read (cumulative).
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import sys
import time
from pathlib import Path

HEADER = "t,usage_usec,nr_periods,nr_throttled,throttled_usec,memory_current,memory_peak,oom_kill,container"


def find_cgroup(root: str, container_id: str) -> str:
    cid = container_id.split("//")[-1]
    for dirpath, dirnames, _ in os.walk(root):
        for d in dirnames:
            if cid in d:
                return os.path.join(dirpath, d)
    raise FileNotFoundError(f"no cgroup directory for container {cid} under {root}")


def check_cpu_quota(root: Path, container_id: str) -> str | None:
    """Check the container and its ancestors through the host cgroup mount."""
    group = Path(find_cgroup(str(root), container_id))
    leaf_quota = None
    for path in (group, *group.parents):
        quota = path / "cpu.max"
        if quota.exists():
            value = quota.read_text().strip()
            if value.split()[0] != "max":
                raise ValueError(f"{quota} imposes CPU quota {value}")
            if path == group:
                leaf_quota = value
        if path == root:
            break
    return leaf_quota


def newest_container(pod_cgroup: str, not_this: str) -> str | None:
    """After a restart: the pod's container cgroup that is not the old one and not the pause sandbox."""
    best, best_mem = None, 0
    for d in os.listdir(pod_cgroup):
        path = os.path.join(pod_cgroup, d)
        if path == not_this or not os.path.isfile(os.path.join(path, "memory.current")):
            continue
        mem = _value(os.path.join(path, "memory.current"))
        if mem > best_mem:  # the pause container holds well under 1 MB
            best, best_mem = path, mem
    return best if best_mem > 4 * 1024 * 1024 else None


def _fields(path: str) -> dict[str, int]:
    with open(path) as f:
        return {k: int(v) for k, v in (line.split() for line in f)}


def _value(path: str) -> int:
    try:
        with open(path) as f:
            return int(f.read())
    except FileNotFoundError:  # memory.peak needs Linux 5.19+
        return 0


def sample(cgroup: str) -> str:
    cpu = _fields(os.path.join(cgroup, "cpu.stat"))
    events = _fields(os.path.join(cgroup, "memory.events"))
    current = _value(os.path.join(cgroup, "memory.current"))
    peak = _value(os.path.join(cgroup, "memory.peak"))
    return (
        f"{time.time():.3f},{cpu['usage_usec']},{cpu.get('nr_periods', 0)},{cpu.get('nr_throttled', 0)},"
        f"{cpu.get('throttled_usec', 0)},{current},{peak},{events.get('oom_kill', 0)},{os.path.basename(cgroup)}"
    )


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--cgroup-root", default="/sys/fs/cgroup")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--container-id")
    mode.add_argument("--check-cpu", nargs="+", metavar="CONTAINER_ID")
    p.add_argument("--out")
    p.add_argument("--identity-file", type=Path)
    p.add_argument("--interval", type=float, default=1.0)
    args = p.parse_args()

    if args.check_cpu:
        print(json.dumps({cid: check_cpu_quota(Path(args.cgroup_root), cid) for cid in args.check_cpu}))
        return 0
    if not args.out:
        p.error("--container-id requires --out")
    identity = args.container_id
    cgroup = find_cgroup(args.cgroup_root, identity)
    pod_cgroup = os.path.dirname(cgroup)
    print(f"sampling {cgroup}", flush=True)
    start = time.monotonic()
    n = 0
    with open(args.out, "w") as out:
        out.write(HEADER + "\n")
        while True:
            try:
                if args.identity_file and args.identity_file.exists():
                    current = args.identity_file.read_text().strip()
                    if current and current != identity:
                        cgroup = find_cgroup(pod_cgroup, current)
                        identity = current
                        print(f"container restarted; now sampling {cgroup}", flush=True)
                row = sample(cgroup)
            except OSError as exc:
                # An open cgroup file can return ENODEV when its container exits.
                if not isinstance(exc, FileNotFoundError) and exc.errno != errno.ENODEV:
                    raise
                # The container was restarted (for example OOM-killed) and has a new cgroup.
                # Counters restart from zero there; the analysis treats a drop as a restart.
                replacement = None
                try:
                    if not args.identity_file:
                        replacement = newest_container(pod_cgroup, cgroup)
                except OSError as retry:
                    if not isinstance(retry, FileNotFoundError) and retry.errno != errno.ENODEV:
                        raise
                if replacement:
                    print(f"container restarted; now sampling {replacement}", flush=True)
                    cgroup = replacement
            else:
                out.write(row + "\n")
            out.flush()
            n += 1
            time.sleep(max(0.0, start + n * args.interval - time.monotonic()))


if __name__ == "__main__":
    sys.exit(main())
