/*
 * qnx-pulse - QNX Neutrino message-passing latency probe.
 *
 * Threads (all pinned to one CPU with ThreadCtl(_NTO_TCTL_RUNMASK) so the
 * scheduler's priority decisions are what we measure):
 *
 *   client  SCHED_FIFO prio 40  periodic: MsgSend() -> wait reply, then
 *                               MsgSendPulse() stamped with ClockCycles()
 *   load    SCHED_FIFO prio 20  optional CPU hog with a duty cycle
 *   server  SCHED_FIFO prio 10  one per channel, MsgReceive()/MsgReply()
 *
 * Two channels exist side by side:
 *   chid[0] = ChannelCreate(0)                       priority inheritance
 *   chid[1] = ChannelCreate(_NTO_CHF_FIXED_PRIORITY) no inheritance
 *
 * With inheritance the prio-10 server runs at the client's prio 40 while it
 * handles the message, so the prio-20 hog cannot delay it. Without
 * inheritance the server stays at prio 10 and waits for the hog: a textbook
 * priority inversion that shows up as a fat tail in the RTT histogram.
 *
 * Two-process mode (-x): the two servers live in a second process that
 * registers them with name_attach(); the client finds them with name_open()
 * and the same MsgSend() crosses an address-space boundary. Priority
 * inheritance works across processes exactly as it does between threads.
 *
 * SPDX-License-Identifier: MIT
 */
#include "probe.h"

#include <errno.h>
#include <sched.h>
#include <signal.h>
#include <spawn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <sys/dispatch.h>
#include <sys/iomsg.h>
#include <sys/neutrino.h>
#include <sys/syspage.h>

extern char **environ;

#define PULSE_CODE_BASE (_PULSE_CODE_MINAVAIL + 1)   /* + scenario index */
#define MSG_TYPE_ECHO   (_IO_MAX + 1)                /* our messages never look like _IO_* */

/* Two-process mode: names under /dev/name/local/ */
static const char *const s_names[2] = { "qnx-pulse-inherit", "qnx-pulse-fixed" };

ps_state_t g_ps;

static int      s_chid[2] = { -1, -1 };
static uint64_t s_cps;
static int      s_named;          /* this process is the name_attach() server */
static pid_t    s_parent;         /* ... started by this client process */
static pid_t    s_child = -1;     /* client side: pid of the server process */

/* ------------------------------------------------------------------ state */

void ps_state_init(void)
{
    pthread_mutexattr_t ma;
    pthread_mutexattr_init(&ma);
    /* QNX mutexes use priority inheritance by default; make it explicit. */
    pthread_mutexattr_setprotocol(&ma, PTHREAD_PRIO_INHERIT);
    pthread_mutex_init(&g_ps.lock, &ma);
    pthread_mutexattr_destroy(&ma);

    memset(&g_ps.v, 0, sizeof(g_ps.v));
    ps_cfg_defaults(&g_ps.v.cfg);
    for (int i = 0; i < PS_NSCEN; i++) {
        ps_hist_reset(&g_ps.v.scen[i].ipc);
        ps_hist_reset(&g_ps.v.scen[i].pulse);
        ps_hist_reset(&g_ps.v.scen[i].wake);
    }
    g_ps.v.cpu = 0;
    g_ps.v.procs = 1;
    g_ps.v.prio_client = 40;
    g_ps.v.prio_load = 20;
    g_ps.v.prio_server = 10;
    if (gethostname(g_ps.v.host, sizeof(g_ps.v.host) - 1) != 0)
        strcpy(g_ps.v.host, "qnx");

    s_cps = SYSPAGE_ENTRY(qtime)->cycles_per_sec;
    g_ps.v.cps = s_cps;
    clock_gettime(CLOCK_MONOTONIC, &g_ps.t0);
}

void ps_snapshot(ps_view_t *out)
{
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    pthread_mutex_lock(&g_ps.lock);
    *out = g_ps.v;
    pthread_mutex_unlock(&g_ps.lock);
    out->uptime_s = (double)(now.tv_sec - g_ps.t0.tv_sec)
                  + (double)(now.tv_nsec - g_ps.t0.tv_nsec) / 1e9;
}

int ps_control(const char *text, char *msg, size_t msglen)
{
    pthread_mutex_lock(&g_ps.lock);
    int rc = ps_ctl_apply(&g_ps.v.cfg, text, msg, msglen);
    if (g_ps.v.cfg.reset_req) {
        for (int i = 0; i < PS_NSCEN; i++) {
            ps_hist_reset(&g_ps.v.scen[i].ipc);
            ps_hist_reset(&g_ps.v.scen[i].pulse);
            ps_hist_reset(&g_ps.v.scen[i].wake);
        }
        g_ps.v.overruns = 0;
        g_ps.v.cfg.reset_req = 0;
    }
    snprintf(g_ps.v.last_cmd, sizeof(g_ps.v.last_cmd), "%.*s",
             (int)sizeof(g_ps.v.last_cmd) - 1, text ? text : "");
    /* strip trailing newline from echo */
    size_t n = strlen(g_ps.v.last_cmd);
    while (n && (g_ps.v.last_cmd[n - 1] == '\n' || g_ps.v.last_cmd[n - 1] == '\r'))
        g_ps.v.last_cmd[--n] = '\0';
    snprintf(g_ps.v.last_result, sizeof(g_ps.v.last_result), "%s", msg);
    pthread_mutex_unlock(&g_ps.lock);
    return rc;
}

void probe_next_scenario(void)
{
    pthread_mutex_lock(&g_ps.lock);
    int idx = (ps_scen_index(g_ps.v.cfg.mode_fixed, g_ps.v.cfg.load_on) + 1) % PS_NSCEN;
    g_ps.v.cfg.mode_fixed = (idx & 2) != 0;
    g_ps.v.cfg.load_on = (idx & 1) != 0;
    pthread_mutex_unlock(&g_ps.lock);
}

int probe_set_tick(unsigned long ns)
{
    struct _clockperiod cp = { .nsec = ns, .fract = 0 };
    if (ClockPeriod(CLOCK_REALTIME, &cp, NULL, 0) == -1) {
        perror("ClockPeriod");
        return -1;
    }
    return 0;
}

/* --------------------------------------------------------------- helpers */

static inline uint64_t cyc2ns(uint64_t cycles)
{
    return (uint64_t)((double)cycles * 1e9 / (double)s_cps);
}

static void pin_and_prio(const char *who, int prio)
{
    int cpu = g_ps.v.cpu;
    if (cpu >= 0) {
        if (ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)(1u << cpu)) == -1)
            fprintf(stderr, "qnx-pulse: %s: runmask cpu%d: %s\n", who, cpu, strerror(errno));
    }
    struct sched_param sp;
    memset(&sp, 0, sizeof sp);
    sp.sched_priority = prio;
    int rc = pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
    if (rc != 0)
        fprintf(stderr, "qnx-pulse: %s: SCHED_FIFO prio %d: %s\n", who, prio, strerror(rc));
    char name[32];
    snprintf(name, sizeof name, "pulse-%s", who);
    pthread_setname_np(pthread_self(), name);     /* visible in pidin */
}

static void ts_add_ns(struct timespec *ts, uint64_t ns)
{
    ts->tv_sec += (time_t)(ns / 1000000000ull);
    ts->tv_nsec += (long)(ns % 1000000000ull);
    if (ts->tv_nsec >= 1000000000L) { ts->tv_sec++; ts->tv_nsec -= 1000000000L; }
}

static int64_t ts_diff_ns(const struct timespec *a, const struct timespec *b)
{
    return (int64_t)(a->tv_sec - b->tv_sec) * 1000000000LL + (a->tv_nsec - b->tv_nsec);
}

/* ---------------------------------------------------------------- server */

static void *server_main(void *arg)
{
    int fixed = (int)(intptr_t)arg;
    pin_and_prio(fixed ? "srv-fixed" : "srv-inherit", g_ps.v.prio_server);

    size_t bufsz = PS_MAX_MSG < sizeof(struct _pulse) ? sizeof(struct _pulse) : PS_MAX_MSG;
    char *buf = malloc(bufsz);
    if (!buf) return NULL;

    for (;;) {
        struct _msg_info info;
        rcvid_t rcvid = MsgReceive(s_chid[fixed], buf, bufsz, &info);
        if (rcvid == -1) {
            if (errno == EINTR) continue;
            perror("MsgReceive");
            break;
        }
        if (rcvid == 0) {                                   /* a pulse */
            struct _pulse *p = (struct _pulse *)buf;
            if (p->code == _PULSE_CODE_DISCONNECT) {        /* a client went away */
                ConnectDetach(p->scoid);
                if (s_named && (getppid() != s_parent || kill(s_parent, 0) == -1))
                    exit(0);                                /* our client process died */
                continue;
            }
            int scen = p->code - PULSE_CODE_BASE;
            if (scen < 0 || scen >= PS_NSCEN) continue;
            uint32_t now = (uint32_t)ClockCycles();
            uint32_t sent = (uint32_t)p->value.sival_int;
            uint64_t ns = cyc2ns((uint32_t)(now - sent));   /* wrap-safe */
            pthread_mutex_lock(&g_ps.lock);
            ps_hist_add(&g_ps.v.scen[scen].pulse, ns);
            pthread_mutex_unlock(&g_ps.lock);
            continue;
        }
        /* name_open() announces itself with an _IO_CONNECT message. */
        if (s_named && (size_t)info.msglen >= sizeof(struct _io_connect) &&
            ((struct _io_connect *)buf)->type == _IO_CONNECT) {
            MsgReply(rcvid, EOK, NULL, 0);
            continue;
        }
        /* Echo the payload back: reply size == request size. */
        size_t n = (size_t)info.msglen < bufsz ? (size_t)info.msglen : bufsz;
        MsgReply(rcvid, EOK, buf, n);
    }
    free(buf);
    return NULL;
}

/* ------------------------------------------------------------------ load */

static void *load_main(void *arg)
{
    (void)arg;
    pin_and_prio("load", g_ps.v.prio_load);
    const uint64_t period_ns = 10000000ull;                 /* 10 ms */

    for (;;) {
        pthread_mutex_lock(&g_ps.lock);
        int on = g_ps.v.cfg.load_on, quit = g_ps.v.cfg.quit_req;
        unsigned duty = g_ps.v.cfg.duty_pct;
        pthread_mutex_unlock(&g_ps.lock);
        if (quit) break;
        if (!on) {
            struct timespec ts = { 0, 10000000L };
            nanosleep(&ts, NULL);
            continue;
        }
        uint64_t spin_ns = period_ns * duty / 100;
        uint64_t end = ClockCycles() + (uint64_t)((double)spin_ns * (double)s_cps / 1e9);
        while (ClockCycles() < end)
            ;                                               /* burn CPU */
        struct timespec ts = { 0, (long)(period_ns - spin_ns) };
        nanosleep(&ts, NULL);
    }
    return NULL;
}

/* ---------------------------------------------------------------- client */

static void *client_main(void *arg)
{
    (void)arg;
    pin_and_prio("client", g_ps.v.prio_client);

    int coid[2];
    int two = g_ps.v.procs == 2;
    for (int i = 0; i < 2; i++) {
        if (two) {
            /* The server process needs a moment to name_attach(). */
            for (int tries = 0; tries < 100; tries++) {
                coid[i] = name_open(s_names[i], 0);
                if (coid[i] != -1) break;
                struct timespec ts = { 0, 100000000L };
                nanosleep(&ts, NULL);
            }
            if (coid[i] == -1) { perror("name_open"); return NULL; }
        } else {
            coid[i] = ConnectAttach(0, 0, s_chid[i], _NTO_SIDE_CHANNEL, 0);
            if (coid[i] == -1) { perror("ConnectAttach"); return NULL; }
        }
    }
    char *sbuf = calloc(1, PS_MAX_MSG), *rbuf = calloc(1, PS_MAX_MSG);
    if (!sbuf || !rbuf) return NULL;

    struct timespec next;
    clock_gettime(CLOCK_MONOTONIC, &next);
    uint32_t seq = 0;

    for (;;) {
        pthread_mutex_lock(&g_ps.lock);
        ps_cfg_t cfg = g_ps.v.cfg;
        int prio = g_ps.v.prio_client;
        pthread_mutex_unlock(&g_ps.lock);
        if (cfg.quit_req) break;

        uint64_t period = 1000000000ull / (cfg.rate_hz ? cfg.rate_hz : 1);
        ts_add_ns(&next, period);
        while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, NULL) == EINTR)
            ;
        struct timespec now;
        clock_gettime(CLOCK_MONOTONIC, &now);
        int64_t late = ts_diff_ns(&now, &next);
        if (late < 0) late = 0;
        int overrun = (uint64_t)late > period;
        if (overrun) next = now;                            /* resync, don't burst */
        if (cfg.paused) continue;

        int fixed = cfg.mode_fixed;
        int scen = ps_scen_index(fixed, cfg.load_on);
        size_t size = cfg.size ? cfg.size : 1;
        /* 2-byte message type (outside the _IO_* range), then a sequence number */
        struct { uint16_t type; uint16_t zero; uint32_t seq; } hdr = { MSG_TYPE_ECHO, 0, seq++ };
        memcpy(sbuf, &hdr, sizeof hdr < size ? sizeof hdr : size);

        uint64_t c0 = ClockCycles();
        long rc = MsgSend(coid[fixed], sbuf, size, rbuf, size);
        uint64_t c1 = ClockCycles();
        if (rc == -1) { perror("MsgSend"); continue; }

        /* The pulse histogram lives in the receiver, so it is single-process only. */
        if (!two)
            MsgSendPulse(coid[fixed], prio, PULSE_CODE_BASE + scen, (int)(uint32_t)ClockCycles());

        pthread_mutex_lock(&g_ps.lock);
        ps_hist_add(&g_ps.v.scen[scen].ipc, cyc2ns(c1 - c0));
        ps_hist_add(&g_ps.v.scen[scen].wake, (uint64_t)late);
        if (overrun) g_ps.v.overruns++;
        pthread_mutex_unlock(&g_ps.lock);
    }
    for (int i = 0; i < 2; i++) {
        if (two) name_close(coid[i]);
        else     ConnectDetach(coid[i]);
    }
    free(sbuf);
    free(rbuf);
    return NULL;
}

/* ----------------------------------------------------------------- start */

/* Two-process mode, server side (qnx-pulse -X, started by the client process).
 * Each server owns a channel we create ourselves, so one of them can carry
 * _NTO_CHF_FIXED_PRIORITY, and publishes it with name_attach(). */
int probe_server_process(void)
{
    s_named = 1;
    s_parent = getppid();
    for (int i = 0; i < 2; i++) {
        s_chid[i] = ChannelCreate((i ? _NTO_CHF_FIXED_PRIORITY : 0) | _NTO_CHF_DISCONNECT);
        if (s_chid[i] == -1) { perror("ChannelCreate"); return 1; }
        dispatch_t *dpp = dispatch_create_channel(s_chid[i], 0);
        if (!dpp || !name_attach(dpp, s_names[i], 0)) {
            fprintf(stderr, "qnx-pulse: name_attach(%s): %s\n", s_names[i], strerror(errno));
            return 1;
        }
    }
    pthread_t t;
    if (pthread_create(&t, NULL, server_main, (void *)(intptr_t)1)) {
        perror("pthread_create");
        return 1;
    }
    server_main((void *)(intptr_t)0);
    return 0;
}

static int spawn_server(const char *self)
{
    char cpu[16], prio[48];
    snprintf(cpu, sizeof cpu, "%d", g_ps.v.cpu);
    snprintf(prio, sizeof prio, "%d,%d,%d", g_ps.v.prio_client, g_ps.v.prio_load, g_ps.v.prio_server);
    char *const argv[] = { (char *)self, "-X", "-c", cpu, "-P", prio, NULL };
    int rc = posix_spawnp(&s_child, self, NULL, NULL, argv, environ);
    if (rc != 0) {
        fprintf(stderr, "qnx-pulse: cannot start the server process (%s): %s\n", self, strerror(rc));
        return -1;
    }
    return 0;
}

void probe_stop(void)
{
    if (s_child > 0) {
        kill(s_child, SIGTERM);
        s_child = -1;
    }
}

int probe_start(const char *self)
{
    int two = g_ps.v.procs == 2;
    pthread_t t;
    pthread_attr_t a;
    pthread_attr_init(&a);
    pthread_attr_setdetachstate(&a, PTHREAD_CREATE_DETACHED);
    pthread_attr_setstacksize(&a, 256 * 1024);
    if (two) {
        if (spawn_server(self) != 0)
            return -1;
    } else {
        s_chid[0] = ChannelCreate(0);
        s_chid[1] = ChannelCreate(_NTO_CHF_FIXED_PRIORITY);
        if (s_chid[0] == -1 || s_chid[1] == -1) {
            perror("ChannelCreate");
            return -1;
        }
        if (pthread_create(&t, &a, server_main, (void *)(intptr_t)0) ||
            pthread_create(&t, &a, server_main, (void *)(intptr_t)1)) {
            perror("pthread_create");
            return -1;
        }
    }
    if (pthread_create(&t, &a, load_main, NULL) ||
        pthread_create(&t, &a, client_main, NULL)) {
        perror("pthread_create");
        return -1;
    }
    pthread_attr_destroy(&a);
    return 0;
}
