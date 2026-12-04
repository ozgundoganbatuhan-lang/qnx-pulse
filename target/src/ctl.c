/* qnx-pulse - control command parser (portable). SPDX-License-Identifier: MIT
 *
 * Grammar (one command per line or ';'-separated):
 *   mode inherit|fixed      select channel (priority inheritance on/off)
 *   load on|off             medium-priority CPU hog
 *   duty <1..99>            hog duty cycle in percent
 *   rate <1..20000>         client messages per second
 *   size <1..65536>         payload bytes
 *   sweep <0..3600>         auto-cycle the 4 scenarios, N s each (0 = stop)
 *   pause | resume
 *   reset                   clear all histograms
 *   quit                    stop the probe
 *   help
 */
#include "pulse.h"

#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static const char *const scen_names[PS_NSCEN] = {
    "inherit/idle", "inherit/load", "fixed/idle", "fixed/load"
};

const char *ps_scen_name(int idx)
{
    return (idx >= 0 && idx < PS_NSCEN) ? scen_names[idx] : "?";
}

void ps_cfg_defaults(ps_cfg_t *cfg)
{
    memset(cfg, 0, sizeof(*cfg));
    cfg->duty_pct = 90;
    cfg->rate_hz = 1000;
    cfg->size = 64;
}

static int parse_uint(const char *s, unsigned lo, unsigned hi, unsigned *out)
{
    char *end;
    if (!s || !*s) return -1;
    unsigned long v = strtoul(s, &end, 10);
    if (*end != '\0' || v < lo || v > hi) return -1;
    *out = (unsigned)v;
    return 0;
}

static int apply_one(ps_cfg_t *cfg, char *line, char *msg, size_t msglen)
{
    char *argv[3] = {0};
    int argc = 0;
    char *sv = NULL;
    for (char *tok = strtok_r(line, " \t\r", &sv); tok && argc < 3; tok = strtok_r(NULL, " \t\r", &sv))
        argv[argc++] = tok;
    if (argc == 0) return 0;                      /* blank line */
    for (char *p = argv[0]; *p; p++) *p = (char)tolower((unsigned char)*p);

    const char *cmd = argv[0], *arg = argv[1];
    unsigned u;

    if (!strcmp(cmd, "mode")) {
        if (arg && !strcmp(arg, "inherit"))      cfg->mode_fixed = 0;
        else if (arg && !strcmp(arg, "fixed"))   cfg->mode_fixed = 1;
        else goto bad;
    } else if (!strcmp(cmd, "load")) {
        if (arg && !strcmp(arg, "on"))           cfg->load_on = 1;
        else if (arg && !strcmp(arg, "off"))     cfg->load_on = 0;
        else goto bad;
    } else if (!strcmp(cmd, "duty")) {
        if (parse_uint(arg, 1, 99, &u)) goto bad;
        cfg->duty_pct = u;
    } else if (!strcmp(cmd, "rate")) {
        if (parse_uint(arg, 1, 20000, &u)) goto bad;
        cfg->rate_hz = u;
    } else if (!strcmp(cmd, "size")) {
        if (parse_uint(arg, 1, PS_MAX_MSG, &u)) goto bad;
        cfg->size = u;
    } else if (!strcmp(cmd, "sweep")) {
        if (parse_uint(arg, 0, 3600, &u)) goto bad;
        cfg->sweep_s = u;
    } else if (!strcmp(cmd, "pause")) {
        cfg->paused = 1;
    } else if (!strcmp(cmd, "resume")) {
        cfg->paused = 0;
    } else if (!strcmp(cmd, "reset")) {
        cfg->reset_req = 1;
    } else if (!strcmp(cmd, "quit")) {
        cfg->quit_req = 1;
    } else if (!strcmp(cmd, "help")) {
        snprintf(msg, msglen, "mode inherit|fixed; load on|off; duty N; rate N; "
                 "size N; sweep N; pause; resume; reset; quit");
        return 0;
    } else {
        snprintf(msg, msglen, "unknown command '%s'", cmd);
        return -1;
    }
    snprintf(msg, msglen, "ok");
    return 0;
bad:
    snprintf(msg, msglen, "bad argument for '%s'", cmd);
    return -1;
}

int ps_ctl_apply(ps_cfg_t *cfg, const char *text, char *msg, size_t msglen)
{
    char buf[256];
    snprintf(msg, msglen, "ok");
    if (!text) return -1;
    size_t n = strlen(text);
    if (n >= sizeof(buf)) {
        snprintf(msg, msglen, "command too long");
        return -1;
    }
    memcpy(buf, text, n + 1);

    /* Apply to a scratch copy so a failing batch changes nothing. */
    ps_cfg_t tmp = *cfg;
    char *save = NULL;
    for (char *line = strtok_r(buf, "\n;", &save); line; line = strtok_r(NULL, "\n;", &save)) {
        if (apply_one(&tmp, line, msg, msglen) != 0)
            return -1;
    }
    *cfg = tmp;
    return 0;
}
