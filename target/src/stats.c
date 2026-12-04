/* qnx-pulse - latency histogram. SPDX-License-Identifier: MIT */
#include "stats.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

void ps_hist_reset(ps_hist_t *h)
{
    memset(h, 0, sizeof(*h));
    h->min_ns = UINT64_MAX;
}

static int floor_log2(uint64_t v)
{
    return 63 - __builtin_clzll(v);           /* v != 0 */
}

int ps_hist_index(uint64_t ns)
{
    if (ns < (1u << PS_MIN_SHIFT))
        return 0;
    int o = floor_log2(ns) - PS_MIN_SHIFT;
    if (o >= PS_OCTAVES)
        return PS_NBUCKETS - 1;
    int sub = (int)((ns >> (o + PS_MIN_SHIFT - PS_SUB_BITS)) & (PS_SUB - 1));
    return 1 + o * (int)PS_SUB + sub;
}

uint64_t ps_hist_lower(int idx)
{
    if (idx <= 0)
        return 0;
    if (idx >= PS_NBUCKETS - 1)
        return (uint64_t)1 << (PS_MIN_SHIFT + PS_OCTAVES);
    int o = (idx - 1) / (int)PS_SUB;
    int sub = (idx - 1) % (int)PS_SUB;
    return (uint64_t)(PS_SUB + sub) << (o + PS_MIN_SHIFT - PS_SUB_BITS);
}

uint64_t ps_hist_upper(int idx)
{
    if (idx <= 0)
        return 1u << PS_MIN_SHIFT;
    if (idx >= PS_NBUCKETS - 1)
        return UINT64_MAX;
    int o = (idx - 1) / (int)PS_SUB;
    int sub = (idx - 1) % (int)PS_SUB;
    return (uint64_t)(PS_SUB + sub + 1) << (o + PS_MIN_SHIFT - PS_SUB_BITS);
}

void ps_hist_add(ps_hist_t *h, uint64_t ns)
{
    h->b[ps_hist_index(ns)]++;
    h->n++;
    if (ns < h->min_ns) h->min_ns = ns;
    if (ns > h->max_ns) h->max_ns = ns;
    double d = (double)ns - h->mean_ns;
    h->mean_ns += d / (double)h->n;
    h->m2 += d * ((double)ns - h->mean_ns);
}

double ps_hist_sd(const ps_hist_t *h)
{
    return h->n > 1 ? sqrt(h->m2 / (double)(h->n - 1)) : 0.0;
}

/* Conservative percentile: upper bound of the bucket holding the p-th
 * sample, clamped to the observed [min, max]. Never under-reports a tail. */
uint64_t ps_hist_pct(const ps_hist_t *h, double p)
{
    if (h->n == 0)
        return 0;
    if (p <= 0.0) return h->min_ns;
    if (p >= 1.0) return h->max_ns;
    uint64_t target = (uint64_t)ceil(p * (double)h->n);
    if (target == 0) target = 1;
    uint64_t acc = 0;
    for (int i = 0; i < PS_NBUCKETS; i++) {
        acc += h->b[i];
        if (acc >= target) {
            uint64_t u = ps_hist_upper(i);
            if (u > h->max_ns) u = h->max_ns;
            if (u < h->min_ns) u = h->min_ns;
            return u;
        }
    }
    return h->max_ns;
}

int ps_hist_json(const ps_hist_t *h, char *buf, size_t len)
{
    size_t off = 0;
    int w;
#define PUT(...) do { \
        w = snprintf(buf + off, len - off, __VA_ARGS__); \
        if (w < 0 || (size_t)w >= len - off) return -1; \
        off += (size_t)w; } while (0)

    PUT("{\"n\":%llu,\"min\":%llu,\"max\":%llu,\"mean\":%.1f,\"sd\":%.1f,"
        "\"p50\":%llu,\"p90\":%llu,\"p99\":%llu,\"p999\":%llu,\"b\":[",
        (unsigned long long)h->n,
        (unsigned long long)(h->n ? h->min_ns : 0),
        (unsigned long long)h->max_ns,
        h->mean_ns, ps_hist_sd(h),
        (unsigned long long)ps_hist_pct(h, 0.50),
        (unsigned long long)ps_hist_pct(h, 0.90),
        (unsigned long long)ps_hist_pct(h, 0.99),
        (unsigned long long)ps_hist_pct(h, 0.999));
    int first = 1;
    for (int i = 0; i < PS_NBUCKETS; i++) {
        if (!h->b[i]) continue;
        PUT("%s[%d,%llu]", first ? "" : ",", i, (unsigned long long)h->b[i]);
        first = 0;
    }
    PUT("]}");
#undef PUT
    return (int)off;
}
