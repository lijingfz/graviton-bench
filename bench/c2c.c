// Core-to-core ping-pong on one shared cache line.
// Thread A (cpu_a) writes an odd value, thread B (cpu_b) answers with the next even value.
// Prints both the round trip (A->B->A) and one way (= round trip / 2).
// usage: c2c [cpu_a] [cpu_b]
#define _GNU_SOURCE
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

static _Alignas(64) atomic_long flag;
static int cpu_b;
static long total;

static void pin(int cpu) {
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(cpu, &set);
    if (pthread_setaffinity_np(pthread_self(), sizeof set, &set)) {
        fprintf(stderr, "cannot pin to cpu %d\n", cpu);
        exit(1);
    }
}

static double now_ns(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1e9 + t.tv_nsec;
}

static void *pong(void *arg) {
    (void)arg;
    pin(cpu_b);
    for (long i = 0; i < total; i++) {
        while (atomic_load_explicit(&flag, memory_order_acquire) != 2 * i + 1) {
        }
        atomic_store_explicit(&flag, 2 * i + 2, memory_order_release);
    }
    return NULL;
}

int main(int argc, char **argv) {
    int cpu_a = argc > 1 ? atoi(argv[1]) : 0;
    cpu_b = argc > 2 ? atoi(argv[2]) : 1;
    long warm = 200000, samples = 2000000;
    total = warm + samples;

    pin(cpu_a);
    pthread_t th;
    if (pthread_create(&th, NULL, pong, NULL)) return 1;

    double t0 = 0;
    for (long i = 0; i < total; i++) {
        if (i == warm) t0 = now_ns();
        atomic_store_explicit(&flag, 2 * i + 1, memory_order_release);
        while (atomic_load_explicit(&flag, memory_order_acquire) != 2 * i + 2) {
        }
    }
    double t1 = now_ns();
    pthread_join(th, NULL);

    double rtt = (t1 - t0) / samples;
    printf("RESULT cpu_a=%d cpu_b=%d samples=%ld rtt_ns=%.2f oneway_ns=%.2f\n", cpu_a, cpu_b, samples, rtt, rtt / 2);
    return 0;
}
