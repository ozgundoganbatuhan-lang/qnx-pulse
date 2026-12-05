/* DELIBERATE TRAINING BUG (qnx-pulse codelab): the server throws away the
 * priority it inherited. Written by the qnx-pulse authors as a test subject
 * for `pulseviz fix` (training set of the catalog rule
 * server-keep-inherited-priority); it is not taken from any real product.
 *
 * A priority-40 control loop asks a priority-10 sensor server for a reading
 * every 2 ms. The channel is a normal one, so the kernel runs the server at
 * the client's priority 40 when it receives the request; but the server then
 * sets its own priority back to 10 "for the slow part" before replying, and a
 * priority-20 CPU hog runs in between. All threads are pinned to CPU 0.
 *
 *   qcc -Vgcc_ntox86_64 -O2 -Wall -o prio_drop_server main.c
 *   ./prio_drop_server [seconds]
 * SPDX-License-Identifier: MIT */
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/neutrino.h>
#include <sys/syspage.h>

#define MAXN 20000
static int chid;
static volatile int running = 1;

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

static void *sensor_server(void *arg)
{
    int reading[4] = { 0 };
    set_prio(10);
    for (;;) {
        char req[16];
        rcvid_t rcvid = MsgReceive(chid, req, sizeof req, NULL);
        if (rcvid <= 0)
            continue;
        pthread_setschedprio(pthread_self(), 10);            /* "the slow part runs in the background" */
        spin_us(300);                                        /* read + filter the sensor */
        reading[0]++;
        MsgReply(rcvid, EOK, reading, sizeof reading);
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
    pthread_t t;

    chid = ChannelCreate(0);
    int coid = ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0);
    pthread_create(&t, NULL, sensor_server, NULL);
    pthread_create(&t, NULL, cpu_hog, NULL);
    set_prio(40);

    double cps = (double)SYSPAGE_ENTRY(qtime)->cycles_per_sec;
    uint64_t stop = ClockCycles() + (uint64_t)(secs * cps);
    int n = 0, over = 0;
    while (n < MAXN && ClockCycles() < stop) {
        char req[16] = "read";
        int reading[4];
        uint64_t c0 = ClockCycles();
        if (MsgSend(coid, req, sizeof req, reading, sizeof reading) == -1) { perror("MsgSend"); return 1; }
        ns[n] = (uint64_t)((double)(ClockCycles() - c0) * 1e9 / cps);
        over += ns[n] > 1000000;
        n++;
        struct timespec ts = { 0, 2000000 };                 /* 500 Hz control loop */
        nanosleep(&ts, NULL);
    }
    running = 0;
    qsort(ns, n, sizeof ns[0], cmp);
    printf("RESULT program=prio_drop_server metric=msgsend_rtt n=%d p50_ns=%llu p99_ns=%llu max_ns=%llu over_1ms=%d\n",
           n, (unsigned long long)ns[n / 2], (unsigned long long)ns[n * 99 / 100],
           (unsigned long long)ns[n - 1], over);
    return 0;
}
