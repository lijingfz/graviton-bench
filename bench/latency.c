// Random pointer-chase load latency over a buffer of <bytes>.
// One node per 64-byte line, linked as a single random cycle (Sattolo),
// so every line is visited once per pass and the prefetcher cannot help.
// usage: latency <bytes> [huge]   huge=1 -> MADV_HUGEPAGE, else MADV_NOHUGEPAGE (4K pages)
#define _GNU_SOURCE
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>

#define LINE 64

static uint64_t rng = 88172645463325252ULL;
static uint64_t xorshift(void) {
    rng ^= rng << 13;
    rng ^= rng >> 7;
    rng ^= rng << 17;
    return rng;
}

static double now_ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1e9 + t.tv_nsec;
}

static long anon_huge_kb(void) {
    FILE *f = fopen("/proc/self/smaps_rollup", "r");
    char line[256];
    long kb = -1;
    if (!f) return -1;
    while (fgets(line, sizeof line, f))
        if (sscanf(line, "AnonHugePages: %ld kB", &kb) == 1) break;
    fclose(f);
    return kb;
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: latency <bytes> [huge 0|1]\n");
        return 2;
    }
    size_t bytes = strtoull(argv[1], NULL, 10);
    int huge = argc > 2 && atoi(argv[2]) == 1;
    size_t n = bytes / LINE;
    if (n < 2) return 2;

    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(0, &set);
    if (sched_setaffinity(0, sizeof set, &set)) perror("sched_setaffinity");

    size_t align = 2UL << 20;
    char *raw = mmap(NULL, bytes + align, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (raw == MAP_FAILED) {
        perror("mmap");
        return 1;
    }
    char *buf = (char *)(((uintptr_t)raw + align - 1) & ~(uintptr_t)(align - 1));
    if (madvise(buf, bytes, huge ? MADV_HUGEPAGE : MADV_NOHUGEPAGE)) perror("madvise");

    uint32_t *perm = malloc(n * sizeof *perm);
    if (!perm) return 1;
    for (size_t i = 0; i < n; i++) perm[i] = (uint32_t)i;
    for (size_t i = n - 1; i > 0; i--) {
        size_t j = xorshift() % i;
        uint32_t tmp = perm[i];
        perm[i] = perm[j];
        perm[j] = tmp;
    }
    for (size_t i = 0; i < n; i++) *(void **)(buf + i * LINE) = buf + (size_t)perm[i] * LINE;
    free(perm);

    void **q = (void **)buf;
    for (size_t i = 0; i < n; i++) q = (void **)*q;

    size_t loads = bytes <= (64UL << 20) ? 200000000UL : 20000000UL;
    double t0 = now_ns();
    for (size_t i = 0; i < loads; i += 8) {
        q = (void **)*q; q = (void **)*q; q = (void **)*q; q = (void **)*q;
        q = (void **)*q; q = (void **)*q; q = (void **)*q; q = (void **)*q;
    }
    double t1 = now_ns();

    printf("RESULT bytes=%zu pages=%s loads=%zu ns=%.3f anon_huge_kb=%ld end=%p\n", bytes, huge ? "2m" : "4k",
           loads, (t1 - t0) / loads, anon_huge_kb(), (void *)q);
    return 0;
}
