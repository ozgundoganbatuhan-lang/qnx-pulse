/*
 * qnx-pulse - resource manager exposing the probe in the path space:
 *
 *   /dev/pulse/stats      human-readable table   (cat /dev/pulse/stats)
 *   /dev/pulse/hist.json  JSON snapshot          (cat /dev/pulse/hist.json)
 *   /dev/pulse/ctl        write-only commands    (echo 'mode fixed' > /dev/pulse/ctl)
 *
 * Every read at offset 0 renders a fresh snapshot into a per-file cache;
 * reads at offset > 0 continue from that cache, so `cat` with small read
 * sizes still sees one consistent snapshot. The dispatch loop is single
 * threaded, so the caches need no extra locking.
 *
 * SPDX-License-Identifier: MIT
 */
#include "probe.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

/* iofunc.h first: it sets RESMGR_OCB_T to iofunc_ocb_t (else resmgr.h makes it void) */
#include <sys/iofunc.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>

#define CACHE_SZ (160 * 1024)

enum { F_STATS, F_JSON, F_CTL, F_COUNT };

static resmgr_connect_funcs_t s_cfuncs;
static resmgr_io_funcs_t      s_iofuncs;
static iofunc_attr_t          s_attr[F_COUNT];
static char                  *s_cache[F_COUNT];
static size_t                 s_cache_len[F_COUNT];
static char                   s_prefix[64];

static int which_file(const iofunc_attr_t *attr)
{
    for (int i = 0; i < F_COUNT; i++)
        if (attr == &s_attr[i]) return i;
    return -1;
}

static void render_into_cache(int f)
{
    ps_view_t *v = malloc(sizeof *v);
    if (!v) { s_cache_len[f] = 0; return; }
    ps_snapshot(v);
    int n = (f == F_JSON) ? ps_render_json(v, s_cache[f], CACHE_SZ)
                          : ps_render_text(v, s_cache[f], CACHE_SZ);
    s_cache_len[f] = n > 0 ? (size_t)n : 0;
    free(v);
}

static int io_read(resmgr_context_t *ctp, io_read_t *msg, RESMGR_OCB_T *ocb)
{
    int status = iofunc_read_verify(ctp, msg, ocb, NULL);
    if (status != EOK)
        return status;
    if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE)
        return ENOSYS;

    int f = which_file(ocb->attr);
    if (f < 0 || f == F_CTL) {
        MsgReply(ctp->rcvid, 0, NULL, 0);                   /* ctl reads as empty */
        return _RESMGR_NOREPLY;
    }
    if (ocb->offset == 0)
        render_into_cache(f);

    size_t len = s_cache_len[f];
    size_t off = (size_t)ocb->offset;
    size_t nleft = off < len ? len - off : 0;
    size_t want = _IO_READ_GET_NBYTES(msg);
    size_t nbytes = nleft < want ? nleft : want;

    if (nbytes) {
        MsgReply(ctp->rcvid, (long)nbytes, s_cache[f] + off, nbytes);
        ocb->offset += nbytes;
        ocb->attr->flags |= IOFUNC_ATTR_ATIME;
    } else {
        MsgReply(ctp->rcvid, 0, NULL, 0);                   /* EOF */
    }
    return _RESMGR_NOREPLY;
}

static int io_write(resmgr_context_t *ctp, io_write_t *msg, RESMGR_OCB_T *ocb)
{
    int status = iofunc_write_verify(ctp, msg, ocb, NULL);
    if (status != EOK)
        return status;
    if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE)
        return ENOSYS;
    if (which_file(ocb->attr) != F_CTL)
        return EACCES;

    size_t nbytes = _IO_WRITE_GET_NBYTES(msg);
    char cmd[256];
    size_t n = nbytes < sizeof(cmd) - 1 ? nbytes : sizeof(cmd) - 1;
    if (n && resmgr_msgget(ctp, cmd, n, sizeof(msg->i)) == -1)
        return errno;
    cmd[n] = '\0';

    char result[128];
    if (ps_control(cmd, result, sizeof result) != 0)
        fprintf(stderr, "qnx-pulse: ctl '%s': %s\n", cmd, result);

    _IO_SET_WRITE_NBYTES(ctp, nbytes);                      /* consume all */
    if (nbytes)
        ocb->attr->flags |= IOFUNC_ATTR_MTIME | IOFUNC_ATTR_CTIME;
    return _RESMGR_NPARTS(0);
}

static void *resmgr_main(void *arg)
{
    dispatch_t *dpp = (dispatch_t *)arg;
    dispatch_context_t *ctp = dispatch_context_alloc(dpp);
    if (!ctp) { perror("dispatch_context_alloc"); return NULL; }
    pthread_setname_np(pthread_self(), "pulse-resmgr");
    for (;;) {
        dispatch_context_t *next = dispatch_block(ctp);
        if (!next) {
            if (errno == EINTR) continue;
            perror("dispatch_block");
            break;
        }
        ctp = next;
        dispatch_handler(ctp);
    }
    return NULL;
}

int resmgr_start(const char *prefix)
{
    static const char *const names[F_COUNT] = { "stats", "hist.json", "ctl" };
    static const mode_t modes[F_COUNT] = { S_IFREG | 0444, S_IFREG | 0444, S_IFREG | 0220 };

    snprintf(s_prefix, sizeof s_prefix, "%s", prefix ? prefix : "/dev/pulse");

    dispatch_t *dpp = dispatch_create();
    if (!dpp) { perror("dispatch_create"); return -1; }

    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &s_cfuncs, _RESMGR_IO_NFUNCS, &s_iofuncs);
    s_iofuncs.read = io_read;
    s_iofuncs.write = io_write;

    resmgr_attr_t rattr;
    memset(&rattr, 0, sizeof rattr);
    rattr.nparts_max = 1;
    rattr.msg_max_size = 2048;

    for (int i = 0; i < F_COUNT; i++) {
        char path[128];
        snprintf(path, sizeof path, "%s/%s", s_prefix, names[i]);
        iofunc_attr_init(&s_attr[i], modes[i], NULL, NULL);
        if (i != F_CTL && !(s_cache[i] = malloc(CACHE_SZ)))
            return -1;
        if (resmgr_attach(dpp, &rattr, path, _FTYPE_ANY, 0,
                          &s_cfuncs, &s_iofuncs, &s_attr[i]) == -1) {
            fprintf(stderr, "qnx-pulse: resmgr_attach %s: %s (run as root?)\n",
                    path, strerror(errno));
            return -1;
        }
    }

    pthread_t t;
    if (pthread_create(&t, NULL, resmgr_main, dpp) != 0) {
        perror("pthread_create resmgr");
        return -1;
    }
    pthread_detach(t);
    return 0;
}
