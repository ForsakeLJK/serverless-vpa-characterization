// Finite-count version of Google multichase's simple, single dependent load.
#include <stdint.h>
#include <stdlib.h>
#include <time.h>

typedef union node {
    union node *next;
    char line[64];
} node;

static uint64_t random_word(uint64_t *state) {
    *state ^= *state >> 12;
    *state ^= *state << 25;
    *state ^= *state >> 27;
    return *state * UINT64_C(2685821657736338717);
}

int chase(size_t bytes, uint64_t seed, uint64_t count, double *seconds,
          size_t *position, size_t *expected) {
    size_t n = bytes / sizeof(node);
    node *nodes = aligned_alloc(64, bytes);
    size_t *order = calloc(n, sizeof(*order));
    if (!nodes || !order) {
        free(order);
        free(nodes);
        return -1;
    }
    for (size_t i = 0; i < n; ++i) order[i] = i;
    for (size_t i = n - 1; i > 0; --i) {
        size_t j = random_word(&seed) % (i + 1);
        size_t tmp = order[i];
        order[i] = order[j];
        order[j] = tmp;
    }
    for (size_t i = 0; i < n; ++i) nodes[order[i]].next = &nodes[order[(i + 1) % n]];
    node *p = &nodes[order[0]];
    *expected = order[count % n];
    free(order);
    struct timespec start, end;
    clock_gettime(CLOCK_MONOTONIC, &start);
    for (uint64_t i = 0; i < count; ++i) p = p->next;
    clock_gettime(CLOCK_MONOTONIC, &end);
    *seconds = (end.tv_sec - start.tv_sec) + (end.tv_nsec - start.tv_nsec) * 1e-9;
    *position = (size_t)(p - nodes);
    free(nodes);
    return *position == *expected;
}
