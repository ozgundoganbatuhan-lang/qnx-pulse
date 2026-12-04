/*
 * Host-side unit tests for the portable core (stats, ctl, render).
 * Builds with any C11 compiler:  make -C target host-test
 *
 *   ./test_core          run the tests
 *   ./test_core --json   print a deterministic snapshot (cross-checked by
 *                        host/tests/test_pulseviz.py CrossCheck against model.py)
 *
 * SPDX-License-Identifier: MIT
 */
#include "../src/pulse.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int fails, checks;
#define CHECK(c) do { checks++; if (!(c)) { fails++; \
    fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); } } while (0)

static void test_buckets(void)
{
    CHECK(ps_hist_index(0) == 0);
    CHECK(ps_hist_index(31) == 0);
    CHECK(ps_hist_index(32) == 1);
    CHECK(ps_hist_index(35) == 1);
    CHECK(ps_hist_index(36) == 2);
    CHECK(ps_hist_index(63) == 8);
    CHECK(ps_hist_index(64) == 9);
    CHECK(ps_hist_index(UINT64_MAX) == PS_NBUCKETS - 1);
    /* every bucket is contiguous and contains its own bounds */
    for (int i = 1; i < PS_NBUCKETS - 1; i++) {
        CHECK(ps_hist_upper(i) == ps_hist_lower(i + 1));
        CHECK(ps_hist_index(ps_hist_lower(i)) == i);
        CHECK(ps_hist_index(ps_hist_upper(i) - 1) == i);
        /* relative width <= 12.5 % */
        CHECK((ps_hist_upper(i) - ps_hist_lower(i)) * 8 <= ps_hist_lower(i));
    }
}

static void test_percentiles(void)
{
    ps_hist_t h;
    ps_hist_reset(&h);
    CHECK(ps_hist_pct(&h, 0.99) == 0);
    for (uint64_t i = 1; i <= 1000; i++)
        ps_hist_add(&h, i * 1000);                 /* 1 us .. 1 ms */
    CHECK(h.n == 1000);
    CHECK(h.min_ns == 1000 && h.max_ns == 1000000);
    uint64_t p50 = ps_hist_pct(&h, 0.5), p99 = ps_hist_pct(&h, 0.99);
    /* conservative: never below the exact value, at most one bucket above */
    CHECK(p50 >= 500000 && p50 <= 500000 * 9 / 8 + 1);
    CHECK(p99 >= 990000 && p99 <= 1000000);
    CHECK(h.mean_ns > 500000.0 - 1 && h.mean_ns < 500500.0 + 1);
    CHECK(ps_hist_sd(&h) > 288000.0 && ps_hist_sd(&h) < 289000.0);
}

static void test_ctl(void)
{
    ps_cfg_t c;
    char msg[128];
    ps_cfg_defaults(&c);
    CHECK(ps_ctl_apply(&c, "mode fixed\n", msg, sizeof msg) == 0 && c.mode_fixed == 1);
    CHECK(ps_ctl_apply(&c, "load on; duty 50; rate 2000", msg, sizeof msg) == 0);
    CHECK(c.load_on == 1 && c.duty_pct == 50 && c.rate_hz == 2000);
    CHECK(ps_ctl_apply(&c, "MODE inherit", msg, sizeof msg) == 0 && c.mode_fixed == 0);
    /* a failing batch must not partially apply */
    CHECK(ps_ctl_apply(&c, "rate 10; duty 100", msg, sizeof msg) == -1);
    CHECK(c.rate_hz == 2000 && c.duty_pct == 50);
    CHECK(ps_ctl_apply(&c, "size 0", msg, sizeof msg) == -1);
    CHECK(ps_ctl_apply(&c, "bogus", msg, sizeof msg) == -1 && strstr(msg, "unknown"));
    CHECK(ps_ctl_apply(&c, "sweep 5", msg, sizeof msg) == 0 && c.sweep_s == 5);
    CHECK(ps_ctl_apply(&c, "", msg, sizeof msg) == 0);
    CHECK(ps_ctl_apply(&c, "reset", msg, sizeof msg) == 0 && c.reset_req == 1);
}

/* Deterministic synthetic data shaped like a real run. */
static void fill_view(ps_view_t *v)
{
    memset(v, 0, sizeof *v);
    ps_cfg_defaults(&v->cfg);
    v->cfg.load_on = 1;
    v->cfg.mode_fixed = 1;
    v->cps = 2500000000ull;
    v->uptime_s = 20.0;
    v->prio_client = 40; v->prio_load = 20; v->prio_server = 10;
    strcpy(v->host, "unit\"test");
    strcpy(v->last_cmd, "mode fixed");
    strcpy(v->last_result, "ok");
    unsigned seed = 1;
    for (int s = 0; s < PS_NSCEN; s++) {
        ps_hist_reset(&v->scen[s].ipc);
        ps_hist_reset(&v->scen[s].pulse);
        ps_hist_reset(&v->scen[s].wake);
        for (int i = 0; i < 5000; i++) {
            seed = seed * 1103515245u + 12345u;
            uint64_t jitter = (seed >> 8) % 2000;
            uint64_t ipc = 3000 + jitter;
            if (s == 3 && i % 10 != 0)          /* fixed/load: inversion tail */
                ipc += 1000000 + (seed >> 4) % 8000000;
            ps_hist_add(&v->scen[s].ipc, ipc);
            ps_hist_add(&v->scen[s].pulse, 1500 + jitter / 2);
            ps_hist_add(&v->scen[s].wake, 8000 + jitter * 5);
        }
    }
}

static void test_render(void)
{
    ps_view_t *v = malloc(sizeof *v);
    char *buf = malloc(160 * 1024);
    fill_view(v);
    int n = ps_render_json(v, buf, 160 * 1024);
    CHECK(n > 0 && buf[n - 1] == '\n');
    CHECK(strstr(buf, "\"host\":\"unit\\\"test\"") != NULL);
    CHECK(strstr(buf, "PRIORITY INVERSION") != NULL);
    CHECK(strstr(buf, "\"procs\":1,") != NULL);          /* threads in one process */
    CHECK(ps_render_json(v, buf, 64) == -1);           /* overflow detected */
    n = ps_render_text(v, buf, 160 * 1024);
    CHECK(n > 0 && strstr(buf, "fixed/load") != NULL);
    CHECK(strstr(buf, "procs=1 ") != NULL);
    v->procs = 2;                                      /* name_attach / name_open mode */
    CHECK(ps_render_json(v, buf, 160 * 1024) > 0 && strstr(buf, "\"procs\":2,") != NULL);
    CHECK(ps_render_text(v, buf, 160 * 1024) > 0 && strstr(buf, "procs=2 ") != NULL);
    free(v);
    free(buf);
}

int main(int argc, char **argv)
{
    if (argc > 1 && !strcmp(argv[1], "--json")) {
        ps_view_t *v = malloc(sizeof *v);
        char *buf = malloc(160 * 1024);
        fill_view(v);
        int rc = ps_render_json(v, buf, 160 * 1024) < 0;
        if (!rc) fputs(buf, stdout);
        free(v);
        free(buf);
        return rc;
    }
    test_buckets();
    test_percentiles();
    test_ctl();
    test_render();
    printf("%d/%d checks passed\n", checks - fails, checks);
    return fails ? 1 : 0;
}
