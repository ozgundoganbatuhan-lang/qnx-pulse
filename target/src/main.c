/*
 * qnx-pulse - entry point.
 *
 *   qnx-pulse [-r rate] [-s size] [-d duty] [-m inherit|fixed] [-l]
 *             [-S sweep_s] [-c cpu] [-P client,load,server] [-k tick_ns]
 *             [-p port] [-i interval_ms] [-n] [-x] [-t seconds] [-o out.json] [-q]
 *
 * SPDX-License-Identifier: MIT
 */
#include "probe.h"

#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static volatile sig_atomic_t s_stop;

static void on_signal(int sig) { (void)sig; s_stop = 1; }

static void usage(const char *argv0)
{
    fprintf(stderr,
        "usage: %s [options]\n"
        "  -r HZ        client message rate (default 1000)\n"
        "  -s BYTES     payload size (default 64)\n"
        "  -d PCT       load duty cycle (default 90)\n"
        "  -m MODE      start in 'inherit' or 'fixed' channel mode\n"
        "  -l           start with background load on\n"
        "  -S SEC       sweep: cycle all 4 scenarios, SEC seconds each\n"
        "  -c CPU       pin probe threads to CPU (default 0, -1 = no pinning)\n"
        "  -P C,L,S     priorities client,load,server (default 40,20,10)\n"
        "  -k NS        set the system clock period (ClockPeriod), e.g. 100000\n"
        "  -p PORT      TCP stream port for the host visualizer (default 7311, 0 = off)\n"
        "  -i MS        stream interval (default 500)\n"
        "  -n           do not register /dev/pulse (no resource manager)\n"
        "  -x           two processes: the servers run in a second process and are\n"
        "               found with name_attach()/name_open()\n"
        "  -t SEC       run for SEC seconds, print the table and exit\n"
        "  -o FILE      write the final JSON snapshot to FILE on exit\n"
        "  -q           quiet: no periodic status line\n", argv0);
}

int main(int argc, char **argv)
{
    int port = PS_DEFAULT_PORT, use_resmgr = 1, quiet = 0, server_role = 0;
    unsigned interval_ms = 500, duration_s = 0;
    unsigned long tick_ns = 0;
    const char *out_path = NULL;
    char cmd[128], msg[128];
    int opt;

    ps_state_init();

    while ((opt = getopt(argc, argv, "r:s:d:m:lS:c:P:k:p:i:nxXt:o:qh")) != -1) {
        switch (opt) {
        case 'r': snprintf(cmd, sizeof cmd, "rate %s", optarg);  break;
        case 's': snprintf(cmd, sizeof cmd, "size %s", optarg);  break;
        case 'd': snprintf(cmd, sizeof cmd, "duty %s", optarg);  break;
        case 'm': snprintf(cmd, sizeof cmd, "mode %s", optarg);  break;
        case 'l': snprintf(cmd, sizeof cmd, "load on");          break;
        case 'S': snprintf(cmd, sizeof cmd, "sweep %s", optarg); break;
        case 'c': g_ps.v.cpu = atoi(optarg); continue;
        case 'P':
            if (sscanf(optarg, "%d,%d,%d", &g_ps.v.prio_client,
                       &g_ps.v.prio_load, &g_ps.v.prio_server) != 3) {
                usage(argv[0]);
                return 2;
            }
            continue;
        case 'k': tick_ns = strtoul(optarg, NULL, 10); continue;
        case 'p': port = atoi(optarg); continue;
        case 'i': interval_ms = (unsigned)atoi(optarg); continue;
        case 'n': use_resmgr = 0; continue;
        case 'x': g_ps.v.procs = 2; continue;
        case 'X': server_role = 1; continue;      /* internal: server process of -x */
        case 't': duration_s = (unsigned)atoi(optarg); continue;
        case 'o': out_path = optarg; continue;
        case 'q': quiet = 1; continue;
        default:  usage(argv[0]); return opt == 'h' ? 0 : 2;
        }
        if (ps_ctl_apply(&g_ps.v.cfg, cmd, msg, sizeof msg) != 0) {
            fprintf(stderr, "qnx-pulse: %s: %s\n", cmd, msg);
            return 2;
        }
    }

    if (server_role)
        return probe_server_process();

    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);
    signal(SIGPIPE, SIG_IGN);

    if (tick_ns && probe_set_tick(tick_ns) == 0)
        fprintf(stderr, "qnx-pulse: clock period set to %lu ns\n", tick_ns);
    if (probe_start(argv[0]) != 0)
        return 1;
    if (use_resmgr && resmgr_start("/dev/pulse") == 0)
        fprintf(stderr, "qnx-pulse: serving /dev/pulse/{stats,hist.json,ctl}\n");
    if (port > 0 && stream_start(port, interval_ms) == 0)
        fprintf(stderr, "qnx-pulse: streaming JSON on tcp port %d\n", port);

    ps_view_t *v = malloc(sizeof *v);
    char *buf = malloc(160 * 1024);
    if (!v || !buf) return 1;

    unsigned ticks = 0;                 /* 100 ms ticks */
    unsigned sweep_ticks = 0;
    while (!s_stop) {
        struct timespec ts = { 0, 100000000L };
        nanosleep(&ts, NULL);
        ticks++;

        pthread_mutex_lock(&g_ps.lock);
        unsigned sweep = g_ps.v.cfg.sweep_s;
        int quit = g_ps.v.cfg.quit_req;
        pthread_mutex_unlock(&g_ps.lock);
        if (quit) break;

        if (sweep) {
            if (++sweep_ticks >= sweep * 10) {
                probe_next_scenario();
                sweep_ticks = 0;
            }
        } else {
            sweep_ticks = 0;
        }
        if (duration_s && ticks >= duration_s * 10)
            break;
        if (!quiet && ticks % 20 == 0) {
            ps_snapshot(v);
            int idx = ps_scen_index(v->cfg.mode_fixed, v->cfg.load_on);
            const ps_hist_t *h = &v->scen[idx].ipc;
            fprintf(stderr, "[%7.1fs] %-13s ipc n=%-8llu p50=%-7llu p99=%-8llu max=%llu ns\n",
                    v->uptime_s, ps_scen_name(idx), (unsigned long long)h->n,
                    (unsigned long long)ps_hist_pct(h, 0.5),
                    (unsigned long long)ps_hist_pct(h, 0.99),
                    (unsigned long long)h->max_ns);
        }
    }

    /* stop worker threads cleanly-ish, then report */
    pthread_mutex_lock(&g_ps.lock);
    g_ps.v.cfg.quit_req = 1;
    pthread_mutex_unlock(&g_ps.lock);
    probe_stop();

    ps_snapshot(v);
    v->cfg.quit_req = 0;
    if (ps_render_text(v, buf, 160 * 1024) > 0)
        fputs(buf, stdout);
    if (out_path) {
        FILE *f = fopen(out_path, "w");
        if (f && ps_render_json(v, buf, 160 * 1024) > 0) {
            fputs(buf, f);
            fprintf(stderr, "qnx-pulse: wrote %s\n", out_path);
        }
        if (f) fclose(f);
    }
    free(v);
    free(buf);
    return 0;
}
