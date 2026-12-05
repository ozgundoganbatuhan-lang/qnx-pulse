/* HELD-OUT TEST BUG (qnx-pulse codelab, round 5): one lock, two waiters at
 * different priorities, a protocol chosen by the caller of a lock factory.
 * Written by the qnx-pulse authors AFTER the round-5 planner was frozen
 * (fixer.py + inversions.py sha256 recorded before this file existed); it was
 * not used to develop or tune the catalog, and it is not taken from any product.
 *
 * A stats table is guarded by a mutex built by make_lock(m, protocol); main()
 * asks for PTHREAD_PRIO_NONE. Two request workers (priorities 35 and 22) update
 * the table briefly; a priority-8 compactor holds the lock for ~0.9 ms per pass.
 * A priority-15 video encoder burns CPU on the same core, between the holder and
 * both waiters. No message passing at all. All threads on CPU 0.
 *
 *   qcc -Vgcc_ntox86_64 -O2 -Wall -o heldout_lock_factory main.c
 *   ./heldout_lock_factory [seconds]
 * SPDX-License-Identifier: MIT */
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/neutrino.h>
#include <sys/syspage.h>

#define SLOTS 64
#define MAX_WAITS 20000

static pthread_mutex_t stats_lock;
static uint64_t stats[SLOTS];
static volatile int on = 1;

static int make_lock(pthread_mutex_t *m, int protocol)
{
    pthread_mutexattr_t a;
    int rc = pthread_mutexattr_init(&a);
    if (rc == EOK)
        rc = pthread_mutexattr_setprotocol(&a, protocol);
    if (rc == EOK)
        rc = pthread_mutex_init(m, &a);
    pthread_mutexattr_destroy(&a);
    return rc;
}

static void bind_cpu0(int prio)
{
    ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)1);
    struct sched_param sp = { .sched_priority = prio };
    pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
}

static void burn_us(unsigned us)
{
    uint64_t t = ClockCycles() + SYSPAGE_ENTRY(qtime)->cycles_per_sec / 1000000 * us;
    while (ClockCycles() < t) ;
}

static void rest_us(long us)
{
    struct timespec ts = { us / 1000000, (us % 1000000) * 1000 };
    nanosleep(&ts, NULL);
}

static void *compactor(void *unused)
{
    bind_cpu0(8);
    while (on) {
        pthread_mutex_lock(&stats_lock);
        burn_us(900);                                  /* fold old slots together */
        for (int i = 1; i < SLOTS; i++)
            stats[0] += stats[i] >> 4;
        pthread_mutex_unlock(&stats_lock);
        rest_us(1000);
    }
    return NULL;
}

static void *slow_worker(void *unused)
{
    bind_cpu0(22);
    unsigned k = 0;
    while (on) {
        pthread_mutex_lock(&stats_lock);
        stats[1 + k++ % (SLOTS - 1)]++;
        pthread_mutex_unlock(&stats_lock);
        rest_us(1700);
    }
    return NULL;
}

static void *video_encoder(void *unused)
{
    bind_cpu0(15);
    while (on) {
        burn_us(6000);
        rest_us(1500);
    }
    return NULL;
}

static int up(const void *a, const void *b)
{
    uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
    return x < y ? -1 : x > y;
}

int main(int argc, char **argv)
{
    double run_s = argc > 1 ? atof(argv[1]) : 3.0;
    static uint64_t wait_ns[MAX_WAITS];
    pthread_t th;

    if (make_lock(&stats_lock, PTHREAD_PRIO_NONE) != EOK) { fprintf(stderr, "make_lock failed\n"); return 1; }
    pthread_create(&th, NULL, compactor, NULL);
    pthread_create(&th, NULL, slow_worker, NULL);
    pthread_create(&th, NULL, video_encoder, NULL);
    bind_cpu0(35);                                     /* main() is the fast request worker */

    double cps = (double)SYSPAGE_ENTRY(qtime)->cycles_per_sec;
    uint64_t deadline = ClockCycles() + (uint64_t)(run_s * cps);
    int n = 0, late = 0;
    while (n < MAX_WAITS && ClockCycles() < deadline) {
        uint64_t t0 = ClockCycles();
        pthread_mutex_lock(&stats_lock);
        wait_ns[n] = (uint64_t)((double)(ClockCycles() - t0) * 1e9 / cps);
        stats[n % SLOTS] += 3;
        pthread_mutex_unlock(&stats_lock);
        late += wait_ns[n] > 1000000;
        n++;
        rest_us(2200);
    }
    on = 0;
    qsort(wait_ns, n, sizeof wait_ns[0], up);
    printf("RESULT program=heldout_lock_factory metric=lock_wait n=%d p50_ns=%llu p99_ns=%llu max_ns=%llu over_1ms=%d\n",
           n, (unsigned long long)wait_ns[n / 2], (unsigned long long)wait_ns[n * 99 / 100],
           (unsigned long long)wait_ns[n - 1], late);
    return 0;
}
