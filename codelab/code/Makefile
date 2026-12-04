# Codelab samples. source ~/qnx800/qnxsdp-env.sh first (or use ../../scripts/qnx-env.sh).
ARCH ?= x86_64
all: ping pingdev
%: %.c
	qcc -Vgcc_nto$(ARCH) -O2 -Wall -o $@ $<
clean:
	rm -f ping pingdev
