import ctypes as ct

from native import LLC_MAX, lib, positive

lib.stream.argtypes = [ct.c_size_t, ct.c_uint, ct.POINTER(ct.c_double)]


def handler(event):
    n = positive(event, "array_length", ((1 << 63) - 1) // 8)
    iterations = positive(event, "iterations", 250)  # keep the reference recurrence finite
    if 8 * n <= LLC_MAX or positive(event, "threads") != 1:
        raise ValueError(f"each array must exceed the {LLC_MAX}-byte LLC and threads must be 1")
    seconds = (ct.c_double * 4)()
    valid = lib.stream(n, iterations, seconds)
    if valid < 0:
        raise MemoryError("could not allocate STREAM arrays")
    measurements = {"llc_bytes": LLC_MAX, "array_bytes": n * 8, "useful_bytes": 80 * n * iterations}
    for i, (name, width) in enumerate(zip(("copy", "scale", "add", "triad"), (16, 16, 24, 24))):
        measurements[name + "_s"] = seconds[i]
        measurements[name + "_GB_s"] = width * n * iterations / seconds[i] / 1e9
    return {"result": bool(valid), "measurements": measurements}
