# Demo video script: qnx-pulse (target 2:45, hard limit < 3:00)

Rules this video must satisfy (QNX Global Hackathon):
- under 3 minutes, public on YouTube, English (captions: `docs/video/subtitles.en.srt`)
- **footage of the project running on the device it was built for**: QNX 8.0 in QEMU x86_64. Show the QNX console
  (`uname -a`) and the live fix loop, not a replay
- no third-party trademarks, no copyrighted music

Recording setup: 1920x1080. Left = terminal (host), right = browser (`pulseviz web`). Terminal font 18 pt or larger.
Voice: the official rules have no rule on synthetic narration (checked 2026-12-07, `docs/SUBMIT-CHECKLIST.md`). The final cut
`qnx-pulse-v1` uses a synthetic voice, disclosed in the YouTube description and on the end card; its exact narration and timings
are in `docs/video/final/narration-timed.txt` (captions: `docs/video/final/qnx-pulse-v1.srt`).

**The first 20 seconds carry the differentiator:** the patch is accepted by a new kernel trace, not by the tool, and the
detector is checked on traces we did not write.

| Time | Picture | Narration |
|---|---|---|
| 0:00-0:20 | Cold open, live: terminal runs `make fix-live BUG=two_hop` (speed up the waits, small "4x" label). Lines appear: `[0] before: 100 inversion episode(s)` → `[1] ... FAIL ... 5` → `[2] ... PASS ... 0`. End on the line `FIXED: 100 -> 0 inversion episodes` | "This QNX 8 program has a hundred priority inversions in its kernel trace. qnx-pulse patches the C source, rebuilds it with qcc, runs it on QNX again, and keeps the patch only if the new kernel trace is clean. The tool never decides it worked. The trace does." |
| 0:20-0:35 | Console: `uname -a` (QNX 8.0.0 x86_64). Then the Fix card (`make demo-web`): badges "deterministic catalog · no LLM" and "live · QNX 8.0 · QEMU TCG", big `100 → 5 → 0`, the diff | "This is QNX 8.0 in QEMU. The first patch removed the fixed-priority flag from a channel. The new trace then showed five mutex inversions hiding behind it, so the second patch gave that mutex priority inheritance. Zero. No language model wrote either patch." |
| 0:35-0:58 | Terminal: `make systemwide`. Highlight `8057 MsgSend exchanges ... no priority inversion found`, then the mixed summary: `446 episode(s) ... 1 pattern(s) in 1 process(es)` and the `preempted by:` line with `io-sock`, `devb-eide` | "Our bugs are training bugs, so we also checked traces we did not write. An unfiltered trace of a stock QNX system: eight thousand messages between QNX's own services, zero inversions. Add one fixed-priority channel, and every episode lands on that one client and server, including the stock network and disk driver threads that also delayed it." |
| 0:58-1:15 | Console: `qnx-pulse -r 200 -S 10 &`, `pidin -p qnx-pulse` (threads at 40/20/10), `cat /dev/pulse/stats` | "Underneath is a QNX probe that is also a resource manager. A priority-40 client, a priority-10 server on two channels and a priority-20 CPU hog, all on one core. Any shell can read the results." |
| 1:15-1:50 | Browser: dashboard (LIVE QNX badge), press **Sweep all 4**; zoom on the red fixed/load curve and the p50 column | "One sweep compares the inheriting channel with the fixed-priority one, with and without the hog. With the flag, the client's median round trip is about twenty times slower. With QNX's default inheritance, the median does not move. Same code, one flag." *(say the ratio on screen; three runs gave 18x to 24x)* |
| 1:50-2:05 | Kernel trace excerpt (`docs/evidence/trace-priority-inheritance.md`): server at priority 10, client sends, server runs at priority 40 | "The kernel trace shows the mechanism: the moment the client sends, the server runs at the client's priority." |
| 2:05-2:20 | Terminal: `make gate`: PASS 1.00x, asserted FAIL 17.6x, PASS on the stock system-wide trace | "All of it runs in CI without QNX: ratio gates on a real recording, trace gates on real kernel traces, and the fix loop replayed from recorded runs." |
| 2:20-2:35 | Dashboard with `--heal`: press **Fixed prio**, heal marker + before/after card | "At run time, the self-healing supervisor spots the same pattern on the live stream, switches the probe back to inheritance, measures before and after, and names the line to change." |
| 2:35-2:45 | Codelab page scroll, then the repo URL | "A fifteen-minute codelab teaches the experiment from a short C program. Everything is MIT on GitHub, and make judge replays it in a minute." |

Numbers on screen must match `docs/evidence/fix/two_hop/fix-live.txt` and `docs/evidence/systemwide/` (a new recording means
new numbers: read them from the new files). Do not speak absolute latencies (TCG). Do not quote p99 as one number.

Before you publish: every spoken number matches the screen, runtime < 3:00, captions match `docs/video/narration.txt`.
The live badge must read **LIVE QNX**, not *SIMULATED*. Use `-r 200`; at 1000 Hz the emulated target cannot keep the period.

