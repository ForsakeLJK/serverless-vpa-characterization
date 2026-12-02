// Request-private, single-threaded adaptation of the four STREAM reference kernels.
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <time.h>

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec * 1e-9;
}

// seconds accumulates only the four timed loops. Allocation and validation are untimed.
int stream(size_t n, unsigned iterations, double seconds[4]) {
    double *a = calloc(n, sizeof(*a)), *b = calloc(n, sizeof(*b)), *c = calloc(n, sizeof(*c));
    int valid = -1;
    if (!a || !b || !c) goto done;
    for (size_t i = 0; i < n; ++i) {
        ((volatile double *)a)[i] = 2.0;  // reference initialization after the initial scaling pass
        ((volatile double *)b)[i] = 2.0;
        ((volatile double *)c)[i] = 0.0;
    }
    for (unsigned k = 0; k < iterations; ++k) {
        double t = now();
        for (size_t i = 0; i < n; ++i) c[i] = a[i];
        seconds[0] += now() - t;
        t = now();
        for (size_t i = 0; i < n; ++i) b[i] = 3.0 * c[i];
        seconds[1] += now() - t;
        t = now();
        for (size_t i = 0; i < n; ++i) c[i] = a[i] + b[i];
        seconds[2] += now() - t;
        t = now();
        for (size_t i = 0; i < n; ++i) a[i] = b[i] + 3.0 * c[i];
        seconds[3] += now() - t;
    }
    // Reference scalar recurrence and average relative error for all three arrays.
    double ea = 2.0, eb = 2.0, ec = 0.0;
    for (unsigned k = 0; k < iterations; ++k) {
        ec = ea;
        eb = 3.0 * ec;
        ec = ea + eb;
        ea = eb + 3.0 * ec;
    }
    double da = 0.0, db = 0.0, dc = 0.0;
    for (size_t i = 0; i < n; ++i) {
        da += fabs(a[i] - ea);
        db += fabs(b[i] - eb);
        dc += fabs(c[i] - ec);
    }
    valid = da / n / ea <= 1e-13 && db / n / eb <= 1e-13 && dc / n / ec <= 1e-13;
done:
    free(a);
    free(b);
    free(c);
    return valid;
}
