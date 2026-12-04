/* Codelab step 2-4: measure a QNX message-passing round trip.
 *   qcc -Vgcc_ntox86_64 -O2 -o ping ping.c
 *   ./ping            # inheriting channel
 *   ./ping fixed      # _NTO_CHF_FIXED_PRIORITY channel
 *   ./ping fixed hog  # ... with a prio-20 CPU hog on the same CPU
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

#define N 2000
static int chid;
static volatile int hog_on;

static void set_prio(int prio)
{
    ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)1);      /* everyone on CPU 0 */
    struct sched_param sp = { .sched_priority = prio };
    pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
}

static void *server(void *arg)
{
    char buf[64];
    set_prio(10);
    for (;;) {
        rcvid_t rcvid = MsgReceive(chid, buf, sizeof buf, NULL);
        if (rcvid > 0)
            MsgReply(rcvid, EOK, buf, sizeof buf);           /* echo */
    }
    return NULL;
}

static void *hog(void *arg)
{
    set_prio(20);
    for (;;) {
        uint64_t end = ClockCycles() + SYSPAGE_ENTRY(qtime)->cycles_per_sec / 100 * 9 / 10;
        while (hog_on && ClockCycles() < end) ;              /* 9 ms busy ... */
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
    int fixed = argc > 1 && !strcmp(argv[1], "fixed");
    hog_on = argc > 2 && !strcmp(argv[2], "hog");
    static uint64_t ns[N];
    pthread_t t;

    chid = ChannelCreate(fixed ? _NTO_CHF_FIXED_PRIORITY : 0);
    int coid = ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0);
    pthread_create(&t, NULL, server, NULL);
    pthread_create(&t, NULL, hog, NULL);
    set_prio(40);

    double cps = (double)SYSPAGE_ENTRY(qtime)->cycles_per_sec;
    char msg[64] = "ping", reply[64];
    for (int i = 0; i < N; i++) {
        uint64_t c0 = ClockCycles();
        if (MsgSend(coid, msg, sizeof msg, reply, sizeof reply) == -1) { perror("MsgSend"); return 1; }
        ns[i] = (uint64_t)((double)(ClockCycles() - c0) * 1e9 / cps);
        struct timespec ts = { 0, 1000000 };                 /* 1 kHz */
        nanosleep(&ts, NULL);
    }
    qsort(ns, N, sizeof ns[0], cmp);
    printf("%s channel, hog %s: p50 %llu ns  p99 %llu ns  max %llu ns\n",
           fixed ? "fixed-priority" : "inheriting", hog_on ? "on" : "off",
           (unsigned long long)ns[N / 2], (unsigned long long)ns[N * 99 / 100],
           (unsigned long long)ns[N - 1]);
    return 0;
}
