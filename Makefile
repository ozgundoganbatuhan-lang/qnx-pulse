# Convenience targets. The QNX build itself lives in target/Makefile.
.PHONY: test gate gate-inherit gate-fixed-must-fail gate-trace gate-trace-must-fail inversions heal-sim sim web qnx clean
REC ?= docs/runs/run-20261204-tcg-1proc-1.json
test:            ## host-side tests: C core + Python (no QNX needed)
	$(MAKE) -C target host-test
	cd host && python3 -m unittest discover -s tests
GATE = python3 -m pulseviz gate --source file:../$(REC) --min-samples 500
gate: gate-inherit gate-fixed-must-fail gate-trace gate-trace-must-fail  ## ratio checks on the committed QNX 8.0 recording + inversion checks on the committed kernel traces (no QNX needed)
gate-inherit:    ## must PASS: with priority inheritance, load does not move the median
	cd host && $(GATE) --max-ratio inherit/load:inherit/idle --p50 2
gate-fixed-must-fail:  ## must FAIL: the recording contains the fixed-priority inversion; asserts exit 1 + the FAIL line
	@sh scripts/expect-gate-fail.sh "$(REC)"
TRACES = docs/evidence
gate-trace:      ## must PASS: the kernel traces of the inheriting channel hold no priority inversion
	cd host && python3 -m pulseviz gate --trace ../$(TRACES)/trace-1-first-boost.txt --max-inversions 0
	cd host && python3 -m pulseviz gate --trace ../$(TRACES)/trace-2-inherit-load.txt --max-inversions 0
gate-trace-must-fail:  ## must FAIL: the fixed-priority kernel trace holds 2 inversion episodes; asserts exit 1 + the FAIL line
	@sh scripts/expect-trace-gate-fail.sh "$(TRACES)/trace-3-fixed-load.txt"
inversions:      ## priority inversions in a traceprinter dump: make inversions TRACE=my-trace.txt
	cd host && python3 -m pulseviz inversions $(abspath $(or $(TRACE),$(TRACES)/trace-3-fixed-load.txt))
heal-sim:        ## self-healing supervisor on simulated data: baseline, inject the fault, mitigate, before/after
	cd host && python3 -m pulseviz heal --source sim --inject --once
sim:             ## terminal UI on simulated data
	cd host && python3 -m pulseviz tui --source sim
web:             ## web dashboard on simulated data
	cd host && python3 -m pulseviz web --source sim
qnx:             ## build for QNX 8.0 x86_64 via the Ubuntu container (needs SDP + license)
	scripts/qnx-env.sh make -C target ARCH=x86_64
clean:
	$(MAKE) -C target clean
