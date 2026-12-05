/* HELD-OUT TEST BUG (qnx-pulse codelab): a three-stage sensor pipeline.
 * Written by the qnx-pulse authors AFTER the pulseviz fix catalog was frozen, as a
 * held-out test subject; it was not used to develop or tune the catalog, and it is
 * not taken from any real product.
 *
 * Stage 1: a priority-50 planner asks a priority-12 fusion service for the latest
 *          fused frame over a channel created with
 *          _NTO_CHF_DISCONNECT | _NTO_CHF_FIXED_PRIORITY (two flags, not one).
 * Stage 2: to answer, the fusion service reads a frame ring that a priority-12
 *          lidar ingester refills under a lock whose attribute object is set up in
 *          a helper, with PTHREAD_PRIO_NONE.
 * Stage 3: a priority-25 telemetry encoder burns CPU on the same core.
 * Different priorities, names and structure from the three training bugs.
 * Every thread blocks regularly (a spinning SCHED_FIFO thread on CPU 0 can freeze
 * a QEMU/TCG target). All threads on CPU 0.
 *
 *   qcc -Vgcc_ntox86_64 -O2 -Wall -o heldout_pipeline main.c
 *   ./heldout_pipeline [seconds]
 * SPDX-License-Identifier: MIT */
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/neutrino.h>
#include <sys/syspage.h>

#define MAX_SAMPLES 20000
#define RING 8

struct frame { uint32_t seq; int32_t xyz[3]; };

static int fusion_chid;
static pthread_mutex_t ring_mtx;
static struct frame ring[RING];
static uint32_t ring_head;
static volatile int keep_going = 1;

static void pin_and_prioritise(int prio)
{
    ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)1);      /* CPU 0 only */
    struct sched_param sp = { .sched_priority = prio };
    pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
}

static void busy_for_us(unsigned us)
{
    uint64_t until = ClockCycles() + SYSPAGE_ENTRY(qtime)->cycles_per_sec / 1000000 * us;
    while (ClockCycles() < until) ;
}

static void sleep_us(long us)
{
    struct timespec ts = { us / 1000000, (us % 1000000) * 1000 };
    nanosleep(&ts, NULL);
}

/* Lock set-up lives in a helper, away from main(). */
static int init_ring_lock(pthread_mutex_t *m)
{
    pthread_mutexattr_t ring_attr;
    int rc = pthread_mutexattr_init(&ring_attr);
    if (rc == EOK)
        rc = pthread_mutexattr_setprotocol( &ring_attr , PTHREAD_PRIO_NONE );
    if (rc == EOK)
        rc = pthread_mutex_init(m, &ring_attr);
    pthread_mutexattr_destroy(&ring_attr);
    return rc;
}

static void *fusion_service(void *unused)
{
    union { struct _pulse pulse; char query[32]; } in;
    struct frame out;
    pin_and_prioritise(12);
    for (;;) {
        rcvid_t who = MsgReceive(fusion_chid, &in, sizeof in, NULL);
        if (who == 0)                                         /* disconnect pulse */
            continue;
        if (who < 0)
            continue;
        pthread_mutex_lock(&ring_mtx);                        /* stage 2: newest frame */
        out = ring[(ring_head + RING - 1) % RING];
        pthread_mutex_unlock(&ring_mtx);
        MsgReply(who, EOK, &out, sizeof out);
    }
    return NULL;
}

static void *lidar_ingest(void *unused)
{
    pin_and_prioritise(12);
    while (keep_going) {
        pthread_mutex_lock(&ring_mtx);
        busy_for_us(700);                                     /* decode + de-skew a sweep */
        ring[ring_head % RING].seq = ring_head;
        ring[ring_head % RING].xyz[0] = (int32_t)ring_head;
        ring_head++;
        pthread_mutex_unlock(&ring_mtx);
        sleep_us(600);                                        /* next sweep */
    }
    return NULL;
}

static void *telemetry_encoder(void *unused)
{
    pin_and_prioritise(25);
    while (keep_going) {
        busy_for_us(8000);                                    /* 8 ms encode ... */
        sleep_us(1500);                                       /* ... 1.5 ms wait for the link */
    }
    return NULL;
}

static int by_value(const void *a, const void *b)
{
    uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
    return x < y ? -1 : x > y;
}

int main(int argc, char **argv)
{
    double run_s = argc > 1 ? atof(argv[1]) : 3.0;
    static uint64_t rtt[MAX_SAMPLES];
    pthread_t th;

    if (init_ring_lock(&ring_mtx) != EOK) { fprintf(stderr, "lock init failed\n"); return 1; }
    fusion_chid = ChannelCreate(_NTO_CHF_DISCONNECT | _NTO_CHF_FIXED_PRIORITY);
    if (fusion_chid == -1) { perror("ChannelCreate"); return 1; }
    int link = ConnectAttach(0, 0, fusion_chid, _NTO_SIDE_CHANNEL, 0);
    pthread_create(&th, NULL, fusion_service, NULL);
    pthread_create(&th, NULL, lidar_ingest, NULL);
    pthread_create(&th, NULL, telemetry_encoder, NULL);
    pin_and_prioritise(50);

    double cps = (double)SYSPAGE_ENTRY(qtime)->cycles_per_sec;
    uint64_t deadline = ClockCycles() + (uint64_t)(run_s * cps);
    int n = 0, late = 0;
    while (n < MAX_SAMPLES && ClockCycles() < deadline) {
        char q[32];
        struct frame f;
        strcpy(q, "latest");
        uint64_t t0 = ClockCycles();
        if (MsgSend(link, q, sizeof q, &f, sizeof f) == -1) { perror("MsgSend"); return 1; }
        rtt[n] = (uint64_t)((double)(ClockCycles() - t0) * 1e9 / cps);
        late += rtt[n] > 1000000;
        n++;
        sleep_us(2500);                                       /* 400 Hz planner */
    }
    keep_going = 0;
    qsort(rtt, n, sizeof rtt[0], by_value);
    printf("RESULT program=heldout_pipeline metric=msgsend_rtt n=%d p50_ns=%llu p99_ns=%llu max_ns=%llu over_1ms=%d\n",
           n, (unsigned long long)rtt[n / 2], (unsigned long long)rtt[n * 99 / 100],
           (unsigned long long)rtt[n - 1], late);
    return 0;
}
