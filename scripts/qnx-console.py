#!/usr/bin/env python3
"""Send commands to the QNX serial console exposed by run-qemu-docker.sh.

  python3 scripts/qnx-console.py 'uname -a' 'pidin info'
  WAIT=30 python3 scripts/qnx-console.py '/system/bin/qnx-pulse -t 20 -q'
Each command waits for the shell prompt ('# ') or WAIT seconds (default 10).
"""
import os
import socket
import sys
import time

HOST, PORT = os.environ.get("QNX_CONSOLE", "127.0.0.1:4444").split(":")
WAIT = float(os.environ.get("WAIT", "10"))


def read_until_prompt(s, timeout):
    end, out = time.time() + timeout, b""
    while time.time() < end:
        try:
            d = s.recv(65536)
            if d:
                out += d
                if out.rstrip().endswith(b"#") and out.endswith(b"# "):
                    time.sleep(0.2)
                    try:
                        out += s.recv(65536)
                    except socket.timeout:
                        pass
                    if out.endswith(b"# "):
                        break
        except socket.timeout:
            pass
    return out.decode(errors="replace")


def main():
    s = socket.create_connection((HOST, int(PORT)))
    s.settimeout(0.3)
    s.sendall(b"\r")
    read_until_prompt(s, 3)
    for cmd in sys.argv[1:]:
        s.sendall((cmd + "\r").encode())
        sys.stdout.write(read_until_prompt(s, WAIT).replace("\r", ""))
        sys.stdout.flush()
    print()


if __name__ == "__main__":
    main()
