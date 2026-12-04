# Demo video script: qnx-pulse (target 2:50, hard limit < 3:00)

Rules this video must satisfy (QNX Global Hackathon official rules):
- under 3 minutes, public on YouTube
- **footage of the project running on the device it was built for**. Here that is QNX 8.0 in QEMU x86_64, so show the QNX console
  (`uname -a`, `pidin`) on screen
- no third-party trademarks and no copyrighted music. Use silence or a self-made/royalty-free-with-permission track
- English, or English subtitles

Recording setup: 1920x1080. Left = QEMU serial console (QNX), right = browser with `pulseviz web`. Terminal font 18 pt or larger.
Record with QuickTime (File → New Screen Recording) and narrate live or as voice-over.

| Time | Picture | Narration |
|---|---|---|
| 0:00-0:12 | Title card: "qnx-pulse: watch priority inheritance work" | "A robot's control loop asks a server for data a thousand times a second. On QNX, how long can that request take, and what makes it slow? qnx-pulse answers that on your own target." |
| 0:12-0:30 | Console: `uname -a` (QNX 8.0 x86_64), `qnx-pulse -r 200 -S 10 &`, then `pidin -p qnx-pulse` with threads at 40/20/10 | "This is QNX 8.0 in QEMU. qnx-pulse starts a prio-40 client, a prio-10 echo server on two channels and a prio-20 CPU hog, all pinned to one core with ThreadCtl runmask." |
| 0:30-0:50 | Console: `cat /dev/pulse/stats`, `ls -l /dev/pulse` | "It is also a resource manager. Results live in the QNX path space, so any shell tool can read them, and you control the experiment by writing to /dev/pulse/ctl." |
| 0:50-1:20 | Browser: dashboard (LIVE QNX badge), press **Sweep all 4**. Tail chart fills with 4 curves | "On the host, pulseviz connects over TCP. The sweep runs four scenarios: inheriting vs fixed-priority channel, with and without the hog. The chart shows how often a round trip exceeds a given time." |
| 1:20-1:50 | Zoom on the red fixed/load curve and the p50 column of the percentile table; then 3 s on the kernel trace excerpt (`docs/evidence/trace-priority-inheritance.md`: server running at priority 40) | "Here is the inversion. With _NTO_CHF_FIXED_PRIORITY, the low-priority server waits behind the hog, so the high-priority client's median round trip is about twenty-two times slower. With QNX's default priority inheritance, the server is boosted to the client's priority, and the median does not move. Same code, one channel flag." *(read the real p50 numbers from the screen; measured ratio 18x to 24x over three runs. Do not quote p99 as one number: it is noisy under emulation.)* |
| 1:50-2:00 | Console: `echo 'mode fixed; load on' > /dev/pulse/ctl`. Dashboard switches live | "You can drive it from the target shell too. The dashboard follows." |
| 2:00-2:15 | Host terminal: `make gate` → PASS for `--max-ratio inherit/load:inherit/idle --p50 2` (1.00x), FAIL for `fixed/load:inherit/load` (17.6x, exit code 1) | "Then make it a test. pulseviz gate turns a recorded run into a CI check that fails the build when a latency budget or ratio is broken." |
| 2:15-2:25 | Dashboard started with `web --source tcp:127.0.0.1:7311 --heal`: press **Fixed prio**, the SELF-HEALING card shows the red points, the dashed **heal #1** marker and the before/after card (as in `docs/screenshot-self-healing-qnx-qemu.png`) | "Finally, self-healing. pulseviz spots the inversion live, switches back to inheritance, measures before and after, and names the line to fix." *(measured on the QEMU target: 5x to 28x on the median over three runs; do not speak a number unless it is on screen)* |
| 2:25-2:40 | Findings panel, then click **Explain this run** (needs `ANTHROPIC_API_KEY`; a real output is in `docs/evidence/explain-output.txt`) | "Rule-based findings name the QNX mechanism behind each anomaly: inversion, timer granularity, VM noise. An optional AI explanation summarises a run for the team." |
| 2:40-2:50 | Codelab page scroll | "A 15-minute codelab walks through the same experiment from a short C program. Code is MIT on GitHub." |

Before you publish: confirm every number spoken matches the screen, confirm the runtime is under 3:00, and add captions
(`docs/video/subtitles.en.srt` matches `docs/video/narration.txt`).

Recording notes for this setup (QEMU TCG): the live badge must read **LIVE QNX**, not *SIMULATED*. Use `-r 200`; at 1000 Hz the
emulated target cannot keep the period. The absolute values on screen are emulation values; the narration only claims the ratio.
