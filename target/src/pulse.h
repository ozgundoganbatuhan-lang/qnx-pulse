/*
 * qnx-pulse - shared types (portable part).
 *
 * The probe measures three latencies for every scenario:
 *   ipc   - MsgSend() round trip, client -> server -> MsgReply()
 *   pulse - MsgSendPulse() one-way delivery (client stamp -> server receive)
 *   wake  - periodic timer lateness of the client (clock_nanosleep ABSTIME)
 *
 * A scenario is (channel mode) x (background load):
 *   mode  inherit : ChannelCreate(0)                     -> server inherits
 *                   the sender's priority (QNX default)
 *         fixed   : ChannelCreate(_NTO_CHF_FIXED_PRIORITY) -> no inheritance
 *   load  idle / load : a medium-priority CPU hog on the probe's CPU
 *
 * SPDX-License-Identifier: MIT
 */
#ifndef PULSE_H
#define PULSE_H

#include <stddef.h>
#include <stdint.h>

#include "stats.h"

#define PS_VERSION     "0.3.0"
#define PS_NSCEN       4
#define PS_MAX_MSG     65536u
#define PS_DEFAULT_PORT 7311

typedef struct {
    int      mode_fixed;      /* 0 = inherit, 1 = fixed priority channel   */
    int      load_on;         /* medium-priority CPU hog on/off            */
    unsigned duty_pct;        /* hog duty cycle in %, 1..99                */
    unsigned rate_hz;         /* client message rate                       */
    unsigned size;            /* message payload bytes (send and reply)    */
    unsigned sweep_s;         /* >0: auto-cycle all 4 scenarios, s each    */
    int      paused;
    /* one-shot requests, consumed by the probe */
    int      reset_req;
    int      quit_req;
} ps_cfg_t;

typedef struct {
    ps_hist_t ipc;
    ps_hist_t pulse;
    ps_hist_t wake;
} ps_scen_t;

/* Everything needed to render a snapshot. Copied out of the live state
 * under the lock, rendered without it. */
typedef struct {
    ps_cfg_t  cfg;
    ps_scen_t scen[PS_NSCEN];
    double    uptime_s;
    uint64_t  cps;            /* ClockCycles() per second */
    int       cpu;            /* runmask CPU for the probe threads */
    int       procs;          /* 1 = threads in one process, 2 = client and
                                 server processes (name_attach/name_open) */
    int       prio_client, prio_load, prio_server;
    uint64_t  overruns;       /* periods skipped because the client was late */
    char      host[64];
    char      last_cmd[96];
    char      last_result[96];
} ps_view_t;

static inline int ps_scen_index(int fixed, int load)
{
    return (fixed ? 2 : 0) + (load ? 1 : 0);
}

const char *ps_scen_name(int idx);

/* ctl.c - text command language used by /dev/pulse/ctl and the TCP stream.
 * Accepts several commands separated by newlines or ';'.
 * Returns 0 on success, -1 on the first error (msg explains). */
int ps_ctl_apply(ps_cfg_t *cfg, const char *text, char *msg, size_t msglen);
void ps_cfg_defaults(ps_cfg_t *cfg);

/* render.c */
int ps_render_json(const ps_view_t *v, char *buf, size_t len);
int ps_render_text(const ps_view_t *v, char *buf, size_t len);
/* One-line verdict comparing inherit vs fixed under load. */
void ps_verdict(const ps_view_t *v, char *buf, size_t len);

#endif
