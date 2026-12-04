# Convenience targets. The QNX build itself lives in target/Makefile.
.PHONY: test gate gate-inherit gate-fixed-must-fail sim web qnx clean
REC ?= docs/runs/run-20261204-tcg-1proc-1.json
test:            ## host-side tests: C core + Python (no QNX needed)
	$(MAKE) -C target host-test
	cd host && python3 -m unittest discover -s tests
GATE = python3 -m pulseviz gate --source file:../$(REC) --min-samples 500
gate: gate-inherit gate-fixed-must-fail  ## both ratio checks on the committed QNX 8.0 recording (no QNX needed)
gate-inherit:    ## must PASS: with priority inheritance, load does not move the median
	cd host && $(GATE) --max-ratio inherit/load:inherit/idle --p50 2
gate-fixed-must-fail:  ## must FAIL: the recording contains the fixed-priority inversion; asserts exit 1 + the FAIL line
	@sh scripts/expect-gate-fail.sh "$(REC)"
sim:             ## terminal UI on simulated data
	cd host && python3 -m pulseviz tui --source sim
web:             ## web dashboard on simulated data
	cd host && python3 -m pulseviz web --source sim
qnx:             ## build for QNX 8.0 x86_64 via the Ubuntu container (needs SDP + license)
	scripts/qnx-env.sh make -C target ARCH=x86_64
clean:
	$(MAKE) -C target clean
