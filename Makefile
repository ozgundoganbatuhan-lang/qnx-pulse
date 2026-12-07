# Convenience targets. The QNX build itself lives in target/Makefile.
.PHONY: test gate gate-inherit gate-fixed-must-fail gate-trace gate-trace-must-fail gate-systemwide systemwide judge inversions heal-sim fix-replay fix-replay-heldout race-check fix-live fix-web demo-web sim web qnx clean
REC ?= docs/runs/run-20261204-tcg-1proc-1.json
test:            ## host-side tests: C core + Python (no QNX needed)
	$(MAKE) -C target host-test
	cd host && python3 -m unittest discover -s tests
GATE = python3 -m pulseviz gate --source file:../$(REC) --min-samples 500
gate: gate-inherit gate-fixed-must-fail gate-trace gate-trace-must-fail gate-systemwide  ## ratio checks on the committed QNX 8.0 recording + inversion checks on the committed kernel traces (no QNX needed)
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
SYS = docs/evidence/systemwide
gate-systemwide: ## must PASS: an unfiltered system-wide trace of a stock QNX 8.0 system (8,057 exchanges) holds no inversion
	cd host && python3 -m pulseviz gate --trace ../$(SYS)/system-stock.txt.gz --max-inversions 0
systemwide:      ## the detector on unfiltered system-wide QNX 8.0 traces: stock system vs stock + one bad channel
	cd host && python3 -m pulseviz inversions ../$(SYS)/system-stock.txt.gz --summary --pidin ../$(SYS)/system-stock.pidin.txt
	@echo
	cd host && python3 -m pulseviz inversions ../$(SYS)/system-mixed.txt.gz --summary --pidin ../$(SYS)/system-mixed.pidin.txt
judge:           ## the 2-minute judge path, no QNX needed: tests, the fix loop on recorded QNX runs, gates, system-wide traces
	$(MAKE) test
	$(MAKE) fix-replay
	$(MAKE) fix-replay-heldout
	$(MAKE) race-check
	$(MAKE) gate
	$(MAKE) systemwide
inversions:      ## priority inversions in a traceprinter dump: make inversions TRACE=my-trace.txt
	cd host && python3 -m pulseviz inversions $(abspath $(or $(TRACE),$(TRACES)/trace-3-fixed-load.txt))
heal-sim:        ## self-healing supervisor on simulated data: baseline, inject the fault, mitigate, before/after
	cd host && python3 -m pulseviz heal --source sim --inject --once
BUG ?= two_hop
FIXOUT ?= docs/evidence/fix/$(BUG)
fix-replay:      ## trace -> C patch -> verdict for all 4 training bugs, replaying the recorded QNX 8.0 runs (no QNX needed)
	cd host && for b in fixed_prio_channel mutex_no_inherit two_hop prio_drop_server; do python3 -m pulseviz fix --src ../codelab/bugs/$$b --target replay || exit 1; done
fix-replay-heldout: ## the 5 held-out bugs, replayed: each must reproduce its latest live verdict (first-contact failures kept in round*/ subdirs)
	@sh scripts/expect-heldout.sh
race-check:      ## the start-up race, repeated live 8+8 times without/with the server-receive-ready patch (recorded counts, no QNX)
	python3 scripts/race_check.py --summary docs/evidence/fix/heldout_chain/race-check
fix-live:        ## the same loop LIVE on this repo's QNX 8.0 QEMU target (needs SDP + running target): make fix-live BUG=two_hop [FIXOUT=docs/evidence/fix/two_hop/take-1]
	cd host && python3 -m pulseviz fix --src ../codelab/bugs/$(BUG) --target qemu --record ../$(FIXOUT) --report ../$(FIXOUT)/report.json
fix-web:         ## Fix card in the dashboard for the recorded live run: make fix-web BUG=two_hop
	cd host && python3 -m pulseviz web --source file:../$(REC:.json=.jsonl) --fix ../docs/evidence/fix/$(BUG)/report.json
demo-web:        ## ONE page, no QNX needed: recorded QNX 8.0 run + its kernel trace (inversions) + the Fix card -> http://127.0.0.1:8731
	cd host && python3 -m pulseviz web --source file:../$(REC:.json=.jsonl) --trace ../$(TRACES)/trace-3-fixed-load.txt --fix ../docs/evidence/fix/$(BUG)/report.json
sim:             ## terminal UI on simulated data
	cd host && python3 -m pulseviz tui --source sim
web:             ## web dashboard on simulated data
	cd host && python3 -m pulseviz web --source sim
qnx:             ## build for QNX 8.0 x86_64 via the Ubuntu container (needs SDP + license)
	scripts/qnx-env.sh make -C target ARCH=x86_64
clean:
	$(MAKE) -C target clean
