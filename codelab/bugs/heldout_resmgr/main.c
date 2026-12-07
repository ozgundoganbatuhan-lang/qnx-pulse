/* HELD-OUT TEST BUG (qnx-pulse codelab, round 6): a health register served by a
 * resource manager. Written by the qnx-pulse authors AFTER the round-6 planner
 * was frozen (fixer.py + inversions.py sha256 recorded before this file
 * existed); it was not used to develop or tune the catalog, and it is not taken
 * from any product.
 *
 * A resource manager publishes /dev/hk-<pid>/health. Its dispatch layer runs on
 * a channel the program creates itself; the channel flags come from a helper
 * (hk_chan_flags) and include _NTO_CHF_FIXED_PRIORITY, so the resource-manager
 * thread (priority 7) is not boosted by its clients. A priority-38 supervisor
 * read()s the register every 3 ms through the ordinary POSIX file API (no
 * MsgSend in the source), while a priority-24 compaction thread runs. All on CPU 0.
 *
 *   qcc -Vgcc_ntox86_64 -O2 -Wall -o heldout_resmgr main.c     (run as root: resmgr_attach)
 *   ./heldout_resmgr [seconds]
 * SPDX-License-Identifier: MIT */
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/stat.h>
/* iofunc.h first: it sets RESMGR_OCB_T to iofunc_ocb_t (else resmgr.h makes it void) */
#include <sys/iofunc.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>
#include <sys/syspage.h>

#define MAX_READS 20000

static resmgr_connect_funcs_t cfuncs;
static resmgr_io_funcs_t iofuncs;
static iofunc_attr_t hk_attr;
static volatile int alive = 1;
static volatile uint32_t health_word = 0x5a5a;

static void on_cpu0_at(int prio)
{
    ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)1);
    struct sched_param sp = { .sched_priority = prio };
    pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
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

static unsigned hk_chan_flags(void)
{
    /* disconnect + unblock pulses for the dispatch layer; "fixed priority so a busy
     * supervisor cannot drag the housekeeping server around" */
    return _NTO_CHF_DISCONNECT | _NTO_CHF_UNBLOCK | _NTO_CHF_FIXED_PRIORITY;
}

static int io_read(resmgr_context_t *ctp, io_read_t *msg, RESMGR_OCB_T *ocb)
{
    int status = iofunc_read_verify(ctp, msg, ocb, NULL);
    if (status != EOK)
        return status;
    if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE)
        return ENOSYS;
    char text[64];
    spin_us(200);                                      /* sample + format the register */
    int len = snprintf(text, sizeof text, "health %08x\n", (unsigned)health_word);
    size_t n = (size_t)len;
    if (n > _IO_READ_GET_NBYTES(msg))
        n = _IO_READ_GET_NBYTES(msg);
    MsgReply(ctp->rcvid, (long)n, text, n);            /* always the whole line: no offset */
    return _RESMGR_NOREPLY;
}

static void *hk_thread(void *arg)
{
    dispatch_t *dpp = arg;
    dispatch_context_t *ctp = dispatch_context_alloc(dpp);
    if (!ctp)
        return NULL;
    on_cpu0_at(7);
    for (;;) {
        dispatch_context_t *next = dispatch_block(ctp);
        if (!next) {
            if (errno == EINTR)
                continue;
            break;
        }
        ctp = next;
        dispatch_handler(ctp);
    }
    return NULL;
}

static void *compaction(void *unused)
{
    on_cpu0_at(24);
    while (alive) {
        spin_us(5000);                                 /* compact the event log */
        health_word = health_word * 1103515245u + 12345u;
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
    static uint64_t rtt[MAX_READS];
    pthread_t hk, comp;
    char path[64];

    int chid = ChannelCreate(hk_chan_flags());
    if (chid == -1) { perror("ChannelCreate"); return 1; }
    dispatch_t *dpp = dispatch_create_channel(chid, 0);
    if (!dpp) { perror("dispatch_create_channel"); return 1; }
    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &cfuncs, _RESMGR_IO_NFUNCS, &iofuncs);
    iofuncs.read = io_read;
    iofunc_attr_init(&hk_attr, S_IFREG | 0444, NULL, NULL);
    snprintf(path, sizeof path, "/dev/hk-%d/health", (int)getpid());
    /* _RESMGR_FLAG_SELF: this process also opens the path itself */
    if (resmgr_attach(dpp, NULL, path, _FTYPE_ANY, _RESMGR_FLAG_SELF, &cfuncs, &iofuncs, &hk_attr) == -1) {
        perror("resmgr_attach (run as root)");
        return 1;
    }
    pthread_create(&hk, NULL, hk_thread, dpp);
    nap_us(20000);                                     /* let the register come up */
    int fd = open(path, O_RDONLY);
    if (fd == -1) { perror("open"); return 1; }
    pthread_create(&comp, NULL, compaction, NULL);
    on_cpu0_at(38);

    double cps = (double)SYSPAGE_ENTRY(qtime)->cycles_per_sec;
    uint64_t deadline = ClockCycles() + (uint64_t)(run_s * cps);
    int n = 0, late = 0;
    char buf[64];
    while (n < MAX_READS && ClockCycles() < deadline) {
        uint64_t t0 = ClockCycles();
        if (read(fd, buf, sizeof buf) <= 0) { perror("read"); return 1; }
        rtt[n] = (uint64_t)((double)(ClockCycles() - t0) * 1e9 / cps);
        late += rtt[n] > 1000000;
        n++;
        nap_us(3000);                                  /* supervisor period */
    }
    alive = 0;
    close(fd);
    qsort(rtt, n, sizeof rtt[0], ascending);
    printf("RESULT program=heldout_resmgr metric=read_rtt n=%d p50_ns=%llu p99_ns=%llu max_ns=%llu over_1ms=%d\n",
           n, (unsigned long long)rtt[n / 2], (unsigned long long)rtt[n * 99 / 100],
           (unsigned long long)rtt[n - 1], late);
    return 0;
}
