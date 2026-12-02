import ctypes as ct

from native import LLC_MIN, LLC_MAX, lib, positive

lib.chase.argtypes = [ct.c_size_t, ct.c_uint64, ct.c_uint64, ct.POINTER(ct.c_double),
                      ct.POINTER(ct.c_size_t), ct.POINTER(ct.c_size_t)]


def handler(event):
    size = positive(event, "chain_bytes")
    seed = positive(event, "seed")
    count = positive(event, "dereferences")
    resident = event["cache_resident"]
    if size % 64 or type(resident) is not bool or not (size < LLC_MIN if resident else size > LLC_MAX):
        raise ValueError(f"chain_bytes must be a multiple of 64 and fit the requested cache regime "
                         f"(LLC sizes {LLC_MIN}..{LLC_MAX})")
    seconds, position, expected = ct.c_double(), ct.c_size_t(), ct.c_size_t()
    valid = lib.chase(size, seed, count, ct.byref(seconds), ct.byref(position), ct.byref(expected))
    if valid < 0:
        raise MemoryError("could not allocate multichase chain")
    return {"result": bool(valid), "measurements": {
        "chain_bytes": size, "llc_min_bytes": LLC_MIN, "llc_max_bytes": LLC_MAX,
        "dereferences": count, "chase_s": seconds.value, "ns_per_load": seconds.value * 1e9 / count,
        "final_position": position.value, "expected_position": expected.value}}
