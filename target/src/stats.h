/*
 * qnx-pulse - latency histogram (portable C, no QNX dependency).
 *
 * Log-linear buckets: 8 sub-buckets per power of two, from 32 ns up to
 * ~537 ms. Index 0 is the underflow bucket (< 32 ns), the last index is the
 * overflow bucket. Relative bucket width is <= 12.5 %, which is plenty for
 * tail-latency work (p99 / p99.9) and keeps a histogram at ~1.6 KB so it can
 * live in a resource manager and be copied under a lock cheaply.
 *
 * The same bucket math is implemented in host/pulseviz/model.py; the host
 * tests cross-check both implementations.
 *
 * SPDX-License-Identifier: MIT
 */
#ifndef PULSE_STATS_H
#define PULSE_STATS_H

#include <stddef.h>
#include <stdint.h>

#define PS_SUB_BITS   3                       /* 8 sub-buckets per octave   */
#define PS_SUB        (1u << PS_SUB_BITS)
#define PS_MIN_SHIFT  5                       /* first octave starts at 32ns */
#define PS_OCTAVES    24                      /* 32 ns .. 32 ns * 2^24       */
#define PS_NBUCKETS   ((int)(PS_OCTAVES * PS_SUB + 2))

typedef struct {
    uint64_t n;
    uint64_t min_ns;
    uint64_t max_ns;
    double   mean_ns;
    double   m2;                 /* Welford running sum of squares */
    uint64_t b[PS_NBUCKETS];
} ps_hist_t;

void     ps_hist_reset(ps_hist_t *h);
void     ps_hist_add(ps_hist_t *h, uint64_t ns);
int      ps_hist_index(uint64_t ns);
uint64_t ps_hist_lower(int idx);
uint64_t ps_hist_upper(int idx);           /* exclusive upper bound */
uint64_t ps_hist_pct(const ps_hist_t *h, double p);   /* p in [0,1] */
double   ps_hist_sd(const ps_hist_t *h);

/* Appends a JSON object describing h to buf. Returns bytes written
 * (excluding NUL) or -1 if buf is too small. */
int      ps_hist_json(const ps_hist_t *h, char *buf, size_t len);

#endif
