# qnx-pulse target build
#
#   source ~/qnx800/qnxsdp-env.sh        # QNX SDP 8.0 environment (Linux/Windows host)
#   make                                 # -> build/x86_64/qnx-pulse
#   make ARCH=aarch64le                  # -> build/aarch64le/qnx-pulse (Raspberry Pi 4 etc.)
#   make deploy TARGET=root@<ip> [SSH_PORT=22]
#   make host-test                       # portable core unit tests with the host cc
#
# SPDX-License-Identifier: MIT

ARCH     ?= x86_64
QCC      ?= qcc
BUILD    := build/$(ARCH)
BIN      := $(BUILD)/qnx-pulse

SRCS     := src/main.c src/probe.c src/resmgr.c src/stream.c src/stats.c src/ctl.c src/render.c
OBJS     := $(SRCS:src/%.c=$(BUILD)/%.o)

QCFLAGS  := -Vgcc_nto$(ARCH) -O2 -g -Wall -Wextra -Wno-unused-parameter -std=gnu11 -D_QNX_SOURCE
QLDFLAGS := -Vgcc_nto$(ARCH)
# QNX 8.0: socket API lives in libsocket (io-sock); math for sqrt/ceil.
QLDLIBS  := -lsocket -lm

TARGET   ?= root@172.31.1.10
SSH_PORT ?= 22

.PHONY: all clean deploy host-test check-sdp

all: check-sdp $(BIN)

check-sdp:
	@command -v $(QCC) >/dev/null 2>&1 || { \
	  echo "error: '$(QCC)' not found. Source the QNX SDP 8.0 environment first:"; \
	  echo "       source ~/qnx800/qnxsdp-env.sh"; exit 1; }
	@echo "QNX_HOST=$$QNX_HOST"; echo "QNX_TARGET=$$QNX_TARGET"

$(BUILD)/%.o: src/%.c src/*.h | $(BUILD)
	$(QCC) $(QCFLAGS) -c $< -o $@

$(BIN): $(OBJS)
	$(QCC) $(QLDFLAGS) -o $@ $^ $(QLDLIBS)
	@file $@ 2>/dev/null || true
	@echo "built $@ for QNX 8.0 ($(ARCH))"

$(BUILD):
	mkdir -p $@

deploy: $(BIN)
	scp -P $(SSH_PORT) $(BIN) $(TARGET):/tmp/qnx-pulse
	@echo "on the target:  /tmp/qnx-pulse -S 5"

# ---- host-side tests of the portable core (no QNX needed) ----
HOSTCC ?= cc
host-test: build/host/test_core
	./build/host/test_core
	./build/host/test_core --json > build/host/fixture.json
	@echo "wrote build/host/fixture.json (the JSON that host/tests/test_pulseviz.py CrossCheck compares with model.py)"

build/host/test_core: tests/test_core.c src/stats.c src/ctl.c src/render.c src/*.h
	mkdir -p build/host
	$(HOSTCC) -std=c11 -D_POSIX_C_SOURCE=200809L -O1 -g -Wall -Wextra -Werror \
	  -fsanitize=address,undefined -o $@ tests/test_core.c src/stats.c src/ctl.c src/render.c -lm

clean:
	rm -rf build
