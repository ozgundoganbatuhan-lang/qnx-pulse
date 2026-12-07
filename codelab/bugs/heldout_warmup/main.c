/* HELD-OUT TEST BUG (qnx-pulse codelab, round 6): a calibration server pool that
 * warms up before serving. Written by the qnx-pulse authors AFTER the round-6
 * planner was frozen (fixer.py + inversions.py sha256 recorded before this file
 * existed); it was not used to develop or tune the catalog, and it is not taken
 * from any product.
 *
 * A priority-42 brake controller asks a calibration service for a correction
 * every 4 ms. The service is a pool of two worker threads created with an
 * explicit scheduling attribute (PTHREAD_EXPLICIT_SCHED, SCHED_RR, priority 8).
 * Each worker first builds its lookup table (about 5 ms of CPU), then enters its
 * receive loop, which lives in a helper. A priority-25 telemetry thread is
 * started first. The normal channel inherits priority, but the controller
 * starts sending while the workers are still warming up. All on CPU 0.
 *
 *   qcc -Vgcc_ntox86_64 -O2 -Wall -o heldout_warmup main.c
 *   ./heldout_warmup [seconds]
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

#define POOL 2
#define TABLE 4096
#define MAX_REQ 20000

struct corr_req { int32_t wheel; int32_t slip_milli; };
struct corr_resp { int32_t torque_milli; };

static int calib_chid;
static volatile int alive = 1;
static int32_t table[POOL][TABLE];

static void pin_cpu0(void)
{
    ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)1);
}

static void set_self(int policy, int prio)
{
    struct sched_param sp = { .sched_priority = prio };
    pthread_setschedparam(pthread_self(), policy, &sp);
}

static void spin_us(unsigned us)
{
    uint64_t stop = ClockCycles() + SYSPAGE_ENTRY(qtime)->cycles_per_sec / 1000000 * us;
    while (ClockCycles() < stop) ;
}

static void nap_us(long us)
{
    struct timespec ts = { us / 1000000, (us % 1000000) * 1000 };
    nanosleep(&ts, NULL);
}

static void serve_corrections(int32_t *tab)
{
    struct corr_req req;
    struct corr_resp out;
    for (;;) {
        rcvid_t id = MsgReceive(calib_chid, &req, sizeof req, NULL);
        if (id <= 0)
            continue;
        spin_us(150);                                  /* interpolate */
        out.torque_milli = tab[(unsigned)req.slip_milli % TABLE] / (req.wheel + 1);
        MsgReply(id, EOK, &out, sizeof out);
    }
}

static void *calib_worker(void *arg)
{
    int32_t *tab = arg;
    pin_cpu0();
    for (int i = 0; i < TABLE; i++) {                 /* warm-up: build the lookup table */
        tab[i] = (int32_t)(i * 2654435761u >> 8);
        if ((i & 255) == 0)
            spin_us(300);
    }
    serve_corrections(tab);
    return NULL;
}

static void *telemetry(void *unused)
{
    pin_cpu0();
    set_self(SCHED_FIFO, 25);
    while (alive) {
        spin_us(6000);                                 /* pack + checksum a telemetry frame */
        nap_us(1500);
    }
    return NULL;
}

static int ascending(const void *a, const void *b)
{
    uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
    return x < y ? -1 : x > y;
}

int main(int argc, char **argv)
{
    double run_s = argc > 1 ? atof(argv[1]) : 3.0;
    static uint64_t rtt[MAX_REQ];
    pthread_t tele, pool[POOL];
    pthread_attr_t attr;
    struct sched_param sp = { .sched_priority = 8 };

    calib_chid = ChannelCreate(0);
    if (calib_chid == -1) { perror("ChannelCreate"); return 1; }
    int coid = ConnectAttach(0, 0, calib_chid, _NTO_SIDE_CHANNEL, 0);

    pthread_create(&tele, NULL, telemetry, NULL);
    pthread_attr_init(&attr);
    pthread_attr_setinheritsched(&attr, PTHREAD_EXPLICIT_SCHED);
    pthread_attr_setschedpolicy(&attr, SCHED_RR);
    pthread_attr_setschedparam(&attr, &sp);
    for (int i = 0; i < POOL; i++)
        pthread_create(&pool[i], &attr, calib_worker, table[i]);
    pin_cpu0();
    set_self(SCHED_FIFO, 42);

    double cps = (double)SYSPAGE_ENTRY(qtime)->cycles_per_sec;
    uint64_t deadline = ClockCycles() + (uint64_t)(run_s * cps);
    int n = 0, late = 0;
    while (n < MAX_REQ && ClockCycles() < deadline) {
        struct corr_req rq = { n & 3, n * 7 };
        struct corr_resp rr;
        uint64_t t0 = ClockCycles();
        if (MsgSend(coid, &rq, sizeof rq, &rr, sizeof rr) == -1) { perror("MsgSend"); return 1; }
        rtt[n] = (uint64_t)((double)(ClockCycles() - t0) * 1e9 / cps);
        late += rtt[n] > 1000000;
        n++;
        nap_us(4000);                                  /* 250 Hz controller */
    }
    alive = 0;
    qsort(rtt, n, sizeof rtt[0], ascending);
    printf("RESULT program=heldout_warmup metric=msgsend_rtt n=%d p50_ns=%llu p99_ns=%llu max_ns=%llu over_1ms=%d\n",
           n, (unsigned long long)rtt[n / 2], (unsigned long long)rtt[n * 99 / 100],
           (unsigned long long)rtt[n - 1], late);
    return 0;
}
