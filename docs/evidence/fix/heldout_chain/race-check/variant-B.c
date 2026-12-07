/* HELD-OUT TEST BUG (qnx-pulse codelab, round 5): a client-boost chain over two
 * channels. Written by the qnx-pulse authors AFTER the round-5 planner was frozen
 * (fixer.py + inversions.py sha256 recorded before this file existed); it was
 * not used to develop or tune the catalog, and it is not taken from any product.
 *
 * A priority-45 navigator asks a route service (priority 11, normal channel:
 * the kernel runs it at 45 while it serves) for a route. To answer, the route
 * service asks a map-tile service (priority 9) whose channel flags come from a
 * #define: TILE_CHAN_FLAGS = _NTO_CHF_UNBLOCK | _NTO_CHF_FIXED_PRIORITY. The
 * second hop does not pass the inherited 45 on, and a priority-30 logger runs
 * in between. Three message-passing threads, one hop deep, all on CPU 0.
 *
 *   qcc -Vgcc_ntox86_64 -O2 -Wall -o heldout_chain main.c
 *   ./heldout_chain [seconds]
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

/* pulseviz fix (server-receive-ready): QNX boosts a server thread for a channel only once the thread is
 * associated with it, at its first MsgReceive() (System Architecture, "Server boost"). A request sent before
 * that waits at the server's own priority, below any mid-priority thread. Block the creator until the new
 * thread is RECEIVE-blocked (procfs DCMD_PROC_TIDSTATUS), at most ~2 s; then clients can start. */
#include <devctl.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <string.h>
#include <sys/procfs.h>
#include <sys/states.h>
#include <time.h>
#include <unistd.h>
static void pulseviz_wait_receive_ready(pthread_t tid)
{
    int fd = open("/proc/self/ctl", O_RDONLY);
    if (fd == -1)
        return;
    for (int polls = 0; polls < 4000; polls++) {
        procfs_status st;
        memset(&st, 0, sizeof st);
        st.tid = tid;
        if (devctl(fd, DCMD_PROC_TIDSTATUS, &st, sizeof st, NULL) != EOK || st.tid != tid)
            break;                                 /* thread gone: nothing to wait for */
        if (st.state == STATE_RECEIVE)
            break;
        struct timespec ts = { 0, 500000 };
        nanosleep(&ts, NULL);
    }
    close(fd);
}

#define TILE_CHAN_FLAGS (_NTO_CHF_UNBLOCK)
#define MAX_ROUTES 20000

struct tile_req  { int16_t x, y, zoom, pad; };
struct tile_resp { uint32_t crc; uint16_t w, h; };
struct route_req { int32_t from, to; };
struct route_resp { int32_t hops; uint32_t crc; };

static int route_chid, tile_chid;
static volatile int alive = 1;

static void on_cpu0_at(int prio)
{
    ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)1);
    struct sched_param sp = { .sched_priority = prio };
    pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
}

static void work_us(unsigned us)
{
    uint64_t stop = ClockCycles() + SYSPAGE_ENTRY(qtime)->cycles_per_sec / 1000000 * us;
    while (ClockCycles() < stop) ;
}

static void nap_us(long us)
{
    struct timespec ts = { us / 1000000, (us % 1000000) * 1000 };
    nanosleep(&ts, NULL);
}

static void *tile_service(void *unused)
{
    union { struct _pulse pulse; struct tile_req req; } msg;
    struct tile_resp out = { 0, 256, 256 };
    on_cpu0_at(9);
    for (;;) {
        rcvid_t id = MsgReceive(tile_chid, &msg, sizeof msg, NULL);
        if (id == 0)                                   /* unblock pulse: let the client go */
            continue;
        if (id < 0)
            continue;
        work_us(400);                                  /* decompress the tile */
        out.crc = out.crc * 31u + (uint32_t)msg.req.x;
        MsgReply(id, EOK, &out, sizeof out);
    }
    return NULL;
}

static void *route_service(void *arg)
{
    int tile_coid = *(int *)arg;
    struct route_req req;
    struct route_resp out;
    on_cpu0_at(11);
    for (;;) {
        rcvid_t id = MsgReceive(route_chid, &req, sizeof req, NULL);
        if (id <= 0)
            continue;
        struct tile_req tq = { (int16_t)req.from, (int16_t)req.to, 14, 0 };
        struct tile_resp tr;
        if (MsgSend(tile_coid, &tq, sizeof tq, &tr, sizeof tr) == -1) {
            MsgError(id, errno);
            continue;
        }
        out.hops = 3;
        out.crc = tr.crc;
        MsgReply(id, EOK, &out, sizeof out);
    }
    return NULL;
}

static void *logger(void *unused)
{
    on_cpu0_at(30);
    while (alive) {
        work_us(7000);                                 /* format + compress a log batch */
        nap_us(2000);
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
    static uint64_t rtt[MAX_ROUTES];
    static int tile_coid;
    pthread_t th;

    tile_chid = ChannelCreate(TILE_CHAN_FLAGS);
    route_chid = ChannelCreate(0);
    if (tile_chid == -1 || route_chid == -1) { perror("ChannelCreate"); return 1; }
    tile_coid = ConnectAttach(0, 0, tile_chid, _NTO_SIDE_CHANNEL, 0);
    int route_coid = ConnectAttach(0, 0, route_chid, _NTO_SIDE_CHANNEL, 0);
    pthread_create(&th, NULL, tile_service, NULL);
    pulseviz_wait_receive_ready(th);  /* pulseviz fix: tile_service() must be RECEIVE-blocked before any client sends */
    pthread_create(&th, NULL, route_service, &tile_coid);
    pulseviz_wait_receive_ready(th);  /* pulseviz fix: route_service() must be RECEIVE-blocked before any client sends */
    pthread_create(&th, NULL, logger, NULL);
    on_cpu0_at(45);

    double cps = (double)SYSPAGE_ENTRY(qtime)->cycles_per_sec;
    uint64_t deadline = ClockCycles() + (uint64_t)(run_s * cps);
    int n = 0, late = 0;
    while (n < MAX_ROUTES && ClockCycles() < deadline) {
        struct route_req rq = { n, n + 7 };
        struct route_resp rr;
        uint64_t t0 = ClockCycles();
        if (MsgSend(route_coid, &rq, sizeof rq, &rr, sizeof rr) == -1) { perror("MsgSend"); return 1; }
        rtt[n] = (uint64_t)((double)(ClockCycles() - t0) * 1e9 / cps);
        late += rtt[n] > 1000000;
        n++;
        nap_us(3000);                                  /* ~330 Hz navigator */
    }
    alive = 0;
    qsort(rtt, n, sizeof rtt[0], ascending);
    printf("RESULT program=heldout_chain metric=msgsend_rtt n=%d p50_ns=%llu p99_ns=%llu max_ns=%llu over_1ms=%d\n",
           n, (unsigned long long)rtt[n / 2], (unsigned long long)rtt[n * 99 / 100],
           (unsigned long long)rtt[n - 1], late);
    return 0;
}
