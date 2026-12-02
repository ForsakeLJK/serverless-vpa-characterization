"""Bindings and cache checks shared by the two single-threaded native handlers."""
import ctypes
import os
from pathlib import Path

lib = ctypes.CDLL(str(Path(__file__).with_name("kernels.so")))


def positive(event, name, maximum=(1 << 63) - 1):
    value = event[name]
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f"{name} must be a positive integer no greater than {maximum}")
    return value


def cache_sizes():
    # A worker may migrate between any allowed cores. Compare against both extremes.
    if "EFFECTIVE_LLC_BYTES" in os.environ:
        size = int(os.environ["EFFECTIVE_LLC_BYTES"])
        if size <= 0:
            raise ValueError("EFFECTIVE_LLC_BYTES must be positive")
        return size, size
    sizes = []
    for cpu in os.sched_getaffinity(0):
        root = Path(f"/sys/devices/system/cpu/cpu{cpu}/cache")
        levels = []
        for cache in root.glob("index*"):
            if (cache / "type").read_text().strip() in {"Data", "Unified"}:
                size = (cache / "size").read_text().strip().upper()
                factor = {"K": 1024, "M": 1024**2, "G": 1024**3}.get(size[-1], 1)
                levels.append((int((cache / "level").read_text()), int(size[:-1] if factor > 1 else size) * factor))
        if not levels:
            raise RuntimeError(f"no data-cache topology in {root}")
        sizes.append(max(levels)[1])
    return min(sizes), max(sizes)


# Read once in the warm parent, outside invocation timing.
LLC_MIN, LLC_MAX = cache_sizes()
