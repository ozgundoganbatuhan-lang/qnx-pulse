/* qnx-pulse - QNX-side internals. SPDX-License-Identifier: MIT */
#ifndef PULSE_PROBE_H
#define PULSE_PROBE_H

#include <pthread.h>
#include <time.h>

#include "pulse.h"

typedef struct {
    pthread_mutex_t lock;
    ps_view_t       v;        /* live data; guarded by lock */
    struct timespec t0;
} ps_state_t;

extern ps_state_t g_ps;

void ps_state_init(void);
/* Copy the live state (plus uptime) into *out. */
void ps_snapshot(ps_view_t *out);
/* Apply a control command (locks internally); records last_cmd/result.
 * Returns 0 ok, -1 error. */
int  ps_control(const char *text, char *msg, size_t msglen);

/* probe.c - the measurement threads */
/* self = argv[0]; used to start the server process in two-process mode. */
int  probe_start(const char *self);
/* Stop the server process of two-process mode (no-op otherwise). */
void probe_stop(void);
/* Body of the server process in two-process mode (qnx-pulse -X). */
int  probe_server_process(void);
/* Advance to the next scenario (used by sweep). */
void probe_next_scenario(void);
int  probe_set_tick(unsigned long ns);

/* resmgr.c - /dev/pulse/{stats,hist.json,ctl} */
int  resmgr_start(const char *prefix);

/* stream.c - TCP JSON-lines stream + command channel */
int  stream_start(int port, unsigned interval_ms);

#endif
