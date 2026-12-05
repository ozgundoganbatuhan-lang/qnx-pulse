/* DELIBERATE TRAINING BUG (qnx-pulse codelab): priority inversion on a mutex
 * without priority inheritance. Written by the qnx-pulse authors as a test
 * subject for `pulseviz fix`; it is not taken from any real product.
 *
 * A priority-40 control loop and a priority-10 logger share a mutex. QNX
 * mutexes inherit priority by default, but this one is created with
 * PTHREAD_PRIO_NONE ("we don't want the logger to be boosted"). When the logger
 * holds the lock and a priority-20 CPU hog wakes up, the control loop waits for
 * the hog. All threads are pinned to CPU 0.
 *
 *   qcc -Vgcc_ntox86_64 -O2 -Wall -o mutex_no_inherit main.c
 *   ./mutex_no_inherit [seconds]
 * SPDX-License-Identifier: MIT */
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/neutrino.h>
#include <sys/syspage.h>

#define MAXN 20000
static pthread_mutex_t state_lock;
static volatile int running = 1;
static int shared_state[64];

static void set_prio(int prio)
{
    ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)1);      /* everyone on CPU 0 */
    struct sched_param sp = { .sched_priority = prio };
    pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
}

static void spin_us(unsigned us)
{
    uint64_t end = ClockCycles() + SYSPAGE_ENTRY(qtime)->cycles_per_sec / 1000000 * us;
    while (ClockCycles() < end) ;
}

static void *logger(void *arg)
{
    set_prio(10);
    while (running) {
        pthread_mutex_lock(&state_lock);
        spin_us(800);                                        /* copy the state into the log buffer */
        shared_state[1]++;
        pthread_mutex_unlock(&state_lock);
        struct timespec ts = { 0, 500000 };                  /* write the log line (blocking I/O) */
        nanosleep(&ts, NULL);
    }
    return NULL;
}

static void *cpu_hog(void *arg)
{
    set_prio(20);
    while (running) {
        spin_us(9000);                                       /* 9 ms busy ... */
        struct timespec ts = { 0, 1000000 };                 /* ... 1 ms idle */
        nanosleep(&ts, NULL);
    }
    return NULL;
}

static int cmp(const void *a, const void *b)
{
    uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
    return x < y ? -1 : x > y;
}

int main(int argc, char **argv)
{
    double secs = argc > 1 ? atof(argv[1]) : 3.0;
    static uint64_t ns[MAXN];
    pthread_mutexattr_t attr;
    pthread_t t;

    pthread_mutexattr_init(&attr);
    pthread_mutexattr_setprotocol(&attr, PTHREAD_PRIO_NONE);
    pthread_mutex_init(&state_lock, &attr);
    pthread_create(&t, NULL, logger, NULL);
    pthread_create(&t, NULL, cpu_hog, NULL);
    set_prio(40);

    double cps = (double)SYSPAGE_ENTRY(qtime)->cycles_per_sec;
    uint64_t stop = ClockCycles() + (uint64_t)(secs * cps);
    int n = 0, over = 0;
    while (n < MAXN && ClockCycles() < stop) {
        uint64_t c0 = ClockCycles();
        pthread_mutex_lock(&state_lock);                     /* control step: read, compute, write */
        ns[n] = (uint64_t)((double)(ClockCycles() - c0) * 1e9 / cps);
        shared_state[0]++;
        pthread_mutex_unlock(&state_lock);
        over += ns[n] > 1000000;
        n++;
        struct timespec ts = { 0, 2000000 };                 /* 500 Hz control loop */
        nanosleep(&ts, NULL);
    }
    running = 0;
    qsort(ns, n, sizeof ns[0], cmp);
    printf("RESULT program=mutex_no_inherit metric=lock_wait n=%d p50_ns=%llu p99_ns=%llu max_ns=%llu over_1ms=%d\n",
           n, (unsigned long long)ns[n / 2], (unsigned long long)ns[n * 99 / 100],
           (unsigned long long)ns[n - 1], over);
    return 0;
}
