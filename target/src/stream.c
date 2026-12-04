/*
 * qnx-pulse - TCP stream for the host visualizer (POSIX sockets).
 *
 * Protocol (newline-delimited JSON, one connection per viewer):
 *   probe -> host : a snapshot object every interval_ms
 *                   {"v":1,"tool":"qnx-pulse",...,"scen":[...]}
 *   host -> probe : plain-text control lines, same language as
 *                   /dev/pulse/ctl ("mode fixed", "sweep 5", ...)
 *   probe -> host : {"ack":"<command>","ok":true,"msg":"ok"} per line
 *
 * SPDX-License-Identifier: MIT
 */
#include "probe.h"

#include <errno.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <unistd.h>

static unsigned s_interval_ms = 500;

static int write_all(int fd, const char *p, size_t n)
{
    while (n) {
        ssize_t w = send(fd, p, n, 0);
        if (w < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        p += w;
        n -= (size_t)w;
    }
    return 0;
}

static void handle_line(int fd, char *line)
{
    char msg[128], out[384];
    size_t n = strlen(line);
    while (n && (line[n - 1] == '\r' || line[n - 1] == ' ')) line[--n] = '\0';
    if (!n) return;
    int rc = ps_control(line, msg, sizeof msg);
    /* command text is restricted to printable ASCII without quotes */
    for (char *p = line; *p; p++)
        if (*p == '"' || *p == '\\' || (unsigned char)*p < 0x20) *p = '?';
    for (char *p = msg; *p; p++)
        if (*p == '"' || *p == '\\' || (unsigned char)*p < 0x20) *p = '?';
    snprintf(out, sizeof out, "{\"ack\":\"%s\",\"ok\":%s,\"msg\":\"%s\"}\n",
             line, rc == 0 ? "true" : "false", msg);
    write_all(fd, out, strlen(out));
}

static void *client_conn(void *arg)
{
    int fd = (int)(intptr_t)arg;
    char *buf = malloc(160 * 1024);
    ps_view_t *v = malloc(sizeof *v);
    char line[256];
    size_t llen = 0;
    if (!buf || !v) goto out;

    for (;;) {
        ps_snapshot(v);
        if (v->cfg.quit_req) break;
        int n = ps_render_json(v, buf, 160 * 1024);
        if (n > 0 && write_all(fd, buf, (size_t)n) != 0) break;

        fd_set rfds;
        FD_ZERO(&rfds);
        FD_SET(fd, &rfds);
        struct timeval tv = { (time_t)(s_interval_ms / 1000), (suseconds_t)((s_interval_ms % 1000) * 1000) };
        int r = select(fd + 1, &rfds, NULL, NULL, &tv);
        if (r < 0 && errno != EINTR) break;
        if (r > 0 && FD_ISSET(fd, &rfds)) {
            char tmp[256];
            ssize_t got = recv(fd, tmp, sizeof tmp, 0);
            if (got <= 0) break;                            /* peer closed */
            for (ssize_t i = 0; i < got; i++) {
                if (tmp[i] == '\n') {
                    line[llen] = '\0';
                    handle_line(fd, line);
                    llen = 0;
                } else if (llen < sizeof(line) - 1) {
                    line[llen++] = tmp[i];
                }
            }
        }
    }
out:
    free(buf);
    free(v);
    close(fd);
    return NULL;
}

static void *acceptor(void *arg)
{
    int ls = (int)(intptr_t)arg;
    pthread_setname_np(pthread_self(), "pulse-stream");
    for (;;) {
        int fd = accept(ls, NULL, NULL);
        if (fd < 0) {
            if (errno == EINTR) continue;
            perror("accept");
            break;
        }
        pthread_t t;
        if (pthread_create(&t, NULL, client_conn, (void *)(intptr_t)fd) != 0) {
            close(fd);
            continue;
        }
        pthread_detach(t);
    }
    return NULL;
}

int stream_start(int port, unsigned interval_ms)
{
    s_interval_ms = interval_ms ? interval_ms : 500;
    int ls = socket(AF_INET, SOCK_STREAM, 0);
    if (ls < 0) { perror("socket"); return -1; }
    int one = 1;
    setsockopt(ls, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in sa;
    memset(&sa, 0, sizeof sa);
    sa.sin_family = AF_INET;
    sa.sin_port = htons((uint16_t)port);
    sa.sin_addr.s_addr = htonl(INADDR_ANY);
    if (bind(ls, (struct sockaddr *)&sa, sizeof sa) < 0 || listen(ls, 4) < 0) {
        perror("bind/listen");
        close(ls);
        return -1;
    }
    pthread_t t;
    if (pthread_create(&t, NULL, acceptor, (void *)(intptr_t)ls) != 0) {
        close(ls);
        return -1;
    }
    pthread_detach(t);
    return 0;
}
