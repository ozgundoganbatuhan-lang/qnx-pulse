/* Codelab step 5: the smallest useful resource manager.
 * Registers /dev/ping; every read returns a fresh line of text.
 *   qcc -Vgcc_ntox86_64 -O2 -o pingdev pingdev.c
 *   ./pingdev &   then   cat /dev/ping
 * SPDX-License-Identifier: MIT */
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
/* iofunc.h first: it sets RESMGR_OCB_T to iofunc_ocb_t (else resmgr.h makes it void) */
#include <sys/iofunc.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>
#include <sys/stat.h>
#include <time.h>

static resmgr_connect_funcs_t cfuncs;
static resmgr_io_funcs_t iofuncs;
static iofunc_attr_t attr;
static unsigned reads;

static int io_read(resmgr_context_t *ctp, io_read_t *msg, RESMGR_OCB_T *ocb)
{
    int status = iofunc_read_verify(ctp, msg, ocb, NULL);
    if (status != EOK) return status;
    if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE) return ENOSYS;

    char text[96];
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    int len = snprintf(text, sizeof text, "pong #%u at %lld.%09ld\n",
                       ++reads, (long long)now.tv_sec, now.tv_nsec);
    size_t off = (size_t)ocb->offset;
    size_t n = off < (size_t)len ? (size_t)len - off : 0;
    if (n > _IO_READ_GET_NBYTES(msg)) n = _IO_READ_GET_NBYTES(msg);
    MsgReply(ctp->rcvid, (long)n, text + off, n);   /* n == 0 -> EOF */
    ocb->offset += n;
    return _RESMGR_NOREPLY;
}

int main(void)
{
    dispatch_t *dpp = dispatch_create();
    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &cfuncs, _RESMGR_IO_NFUNCS, &iofuncs);
    iofuncs.read = io_read;
    iofunc_attr_init(&attr, S_IFREG | 0444, NULL, NULL);
    if (resmgr_attach(dpp, NULL, "/dev/ping", _FTYPE_ANY, 0, &cfuncs, &iofuncs, &attr) == -1) {
        perror("resmgr_attach (are you root?)");
        return 1;
    }
    dispatch_context_t *ctp = dispatch_context_alloc(dpp);
    for (;;) {
        if ((ctp = dispatch_block(ctp)) == NULL) { perror("dispatch_block"); return 1; }
        dispatch_handler(ctp);
    }
}
