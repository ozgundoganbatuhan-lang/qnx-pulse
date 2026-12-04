/* qnx-pulse - snapshot rendering (portable). SPDX-License-Identifier: MIT */
#include "pulse.h"

#include <stdarg.h>
#include <stdio.h>
#include <string.h>

typedef struct { char *p; size_t len, off; int err; } sb_t;

static void sb_printf(sb_t *sb, const char *fmt, ...)
{
    if (sb->err) return;
    va_list ap;
    va_start(ap, fmt);
    int w = vsnprintf(sb->p + sb->off, sb->len - sb->off, fmt, ap);
    va_end(ap);
    if (w < 0 || (size_t)w >= sb->len - sb->off) { sb->err = 1; return; }
    sb->off += (size_t)w;
}

static void sb_hist(sb_t *sb, const ps_hist_t *h)
{
    if (sb->err) return;
    int w = ps_hist_json(h, sb->p + sb->off, sb->len - sb->off);
    if (w < 0) { sb->err = 1; return; }
    sb->off += (size_t)w;
}

/* JSON string escaping for the few free-text fields we emit. */
static void sb_str(sb_t *sb, const char *s)
{
    sb_printf(sb, "\"");
    for (; s && *s; s++) {
        unsigned char c = (unsigned char)*s;
        if (c == '"' || c == '\\') sb_printf(sb, "\\%c", c);
        else if (c < 0x20)         sb_printf(sb, "\\u%04x", c);
        else                       sb_printf(sb, "%c", c);
    }
    sb_printf(sb, "\"");
}

static const char *fmt_ns(uint64_t ns, char *buf, size_t len)
{
    if (ns < 10000)             snprintf(buf, len, "%llu ns", (unsigned long long)ns);
    else if (ns < 1000000ull)  snprintf(buf, len, "%.1f us", (double)ns / 1e3);
    else                        snprintf(buf, len, "%.2f ms", (double)ns / 1e6);
    return buf;
}

void ps_verdict(const ps_view_t *v, char *buf, size_t len)
{
    const ps_hist_t *inh = &v->scen[ps_scen_index(0, 1)].ipc;
    const ps_hist_t *fix = &v->scen[ps_scen_index(1, 1)].ipc;
    char a[32], b[32];

    if (inh->n < 100 || fix->n < 100) {
        snprintf(buf, len, "collecting: run 'sweep 5' to compare inherit vs fixed under load");
        return;
    }
    uint64_t pi = ps_hist_pct(inh, 0.99), pf = ps_hist_pct(fix, 0.99);
    double ratio = pi ? (double)pf / (double)pi : 0.0;
    if (ratio >= 5.0)
        snprintf(buf, len, "PRIORITY INVERSION without inheritance: p99 RTT %s vs %s (%.0fx). "
                 "QNX priority inheritance bounds the server's latency.",
                 fmt_ns(pf, a, sizeof a), fmt_ns(pi, b, sizeof b), ratio);
    else
        snprintf(buf, len, "no inversion observed under load: p99 RTT fixed %s vs inherit %s (%.1fx)",
                 fmt_ns(pf, a, sizeof a), fmt_ns(pi, b, sizeof b), ratio);
}

int ps_render_json(const ps_view_t *v, char *buf, size_t len)
{
    sb_t sb = { buf, len, 0, 0 };
    char verdict[256];
    ps_verdict(v, verdict, sizeof verdict);

    sb_printf(&sb, "{\"v\":1,\"tool\":\"qnx-pulse\",\"version\":\"%s\",\"src\":\"qnx\",\"host\":", PS_VERSION);
    sb_str(&sb, v->host);
    sb_printf(&sb, ",\"uptime_s\":%.3f,\"cps\":%llu,\"overruns\":%llu,",
              v->uptime_s, (unsigned long long)v->cps, (unsigned long long)v->overruns);
    sb_printf(&sb, "\"cfg\":{\"mode\":\"%s\",\"load\":%d,\"duty\":%u,\"rate\":%u,\"size\":%u,"
              "\"sweep\":%u,\"paused\":%d,\"cpu\":%d,\"procs\":%d,"
              "\"prio\":{\"client\":%d,\"load\":%d,\"server\":%d}},",
              v->cfg.mode_fixed ? "fixed" : "inherit", v->cfg.load_on, v->cfg.duty_pct,
              v->cfg.rate_hz, v->cfg.size, v->cfg.sweep_s, v->cfg.paused, v->cpu,
              v->procs == 2 ? 2 : 1, v->prio_client, v->prio_load, v->prio_server);
    sb_printf(&sb, "\"last_cmd\":");
    sb_str(&sb, v->last_cmd);
    sb_printf(&sb, ",\"last_result\":");
    sb_str(&sb, v->last_result);
    sb_printf(&sb, ",\"verdict\":");
    sb_str(&sb, verdict);
    sb_printf(&sb, ",\"scen\":[");
    for (int i = 0; i < PS_NSCEN; i++) {
        const ps_scen_t *s = &v->scen[i];
        sb_printf(&sb, "%s{\"id\":\"%s\",\"mode\":\"%s\",\"load\":%d,\"ipc\":",
                  i ? "," : "", ps_scen_name(i), (i & 2) ? "fixed" : "inherit", i & 1);
        sb_hist(&sb, &s->ipc);
        sb_printf(&sb, ",\"pulse\":");
        sb_hist(&sb, &s->pulse);
        sb_printf(&sb, ",\"wake\":");
        sb_hist(&sb, &s->wake);
        sb_printf(&sb, "}");
    }
    sb_printf(&sb, "]}\n");
    return sb.err ? -1 : (int)sb.off;
}

int ps_render_text(const ps_view_t *v, char *buf, size_t len)
{
    sb_t sb = { buf, len, 0, 0 };
    char t[5][32], verdict[256];
    static const char *const metric_names[3] = { "ipc  ", "pulse", "wake " };

    sb_printf(&sb, "qnx-pulse %s on %s  uptime %.1fs  cycles/s %llu\n",
              PS_VERSION, v->host, v->uptime_s, (unsigned long long)v->cps);
    sb_printf(&sb, "config: mode=%s load=%s duty=%u%% rate=%uHz size=%uB sweep=%us%s cpu=%d procs=%d "
              "prio client/load/server=%d/%d/%d overruns=%llu\n",
              v->cfg.mode_fixed ? "fixed" : "inherit", v->cfg.load_on ? "on" : "off",
              v->cfg.duty_pct, v->cfg.rate_hz, v->cfg.size, v->cfg.sweep_s,
              v->cfg.paused ? " PAUSED" : "", v->cpu, v->procs == 2 ? 2 : 1,
              v->prio_client, v->prio_load, v->prio_server,
              (unsigned long long)v->overruns);
    sb_printf(&sb, "\n%-13s %-5s %9s %11s %11s %11s %11s %11s\n",
              "scenario", "metric", "n", "min", "p50", "p99", "p99.9", "max");
    for (int i = 0; i < PS_NSCEN; i++) {
        const ps_hist_t *hs[3] = { &v->scen[i].ipc, &v->scen[i].pulse, &v->scen[i].wake };
        for (int m = 0; m < 3; m++) {
            const ps_hist_t *h = hs[m];
            if (!h->n) continue;
            sb_printf(&sb, "%-13s %-5s %9llu %11s %11s %11s %11s %11s\n",
                      m == 0 ? ps_scen_name(i) : "", metric_names[m],
                      (unsigned long long)h->n,
                      fmt_ns(h->min_ns, t[0], 32), fmt_ns(ps_hist_pct(h, 0.5), t[1], 32),
                      fmt_ns(ps_hist_pct(h, 0.99), t[2], 32),
                      fmt_ns(ps_hist_pct(h, 0.999), t[3], 32), fmt_ns(h->max_ns, t[4], 32));
        }
    }
    ps_verdict(v, verdict, sizeof verdict);
    sb_printf(&sb, "\nverdict: %s\n", verdict);
    if (v->last_cmd[0])
        sb_printf(&sb, "last ctl: '%s' -> %s\n", v->last_cmd, v->last_result);
    sb_printf(&sb, "control: echo 'mode fixed' > /dev/pulse/ctl   (help: echo help > /dev/pulse/ctl)\n");
    return sb.err ? -1 : (int)sb.off;
}
