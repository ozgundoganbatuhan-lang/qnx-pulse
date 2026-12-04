# qnx-pulse: draft demo video notes

Draft only. Nothing was uploaded, pushed, deployed or submitted. `vm/` was not touched; QEMU was not started.

| | |
|---|---|
| File | `qnx-pulse-draft.mp4` (1280x720, H.264 + AAC, about 7 MB) |
| Duration | 2:50.5 (hard limit: under 3:00) |
| Label | red frame and banner on every frame: "REPLAY of the real QNX 8.0 (QEMU) run recorded 2026-12-04, draft, not a live capture" |
| Subtitles | burned in; sidecar `qnx-pulse-draft.en.srt` (draft copy, one word changed, see below) |
| Voice | macOS `say`, voice Daniel (synthetic placeholder) |
| Live AI calls | 0 |

## This is a replay, not footage of the target
No frame of this video was captured from a running QNX system. It is built from files committed in the repo:

| Time | Scene | Source | Status |
|---|---|---|---|
| 0:00-0:12 | Title card | made for the draft | card |
| 0:12-0:30 | Console: `uname -a`, `ls -l /dev/pulse; pidin -p qnx-pulse` | `docs/evidence/qnx-console-session.txt`, `docs/evidence/pidin-qnx-pulse.txt`, text verbatim | **replayed** as typed text in a terminal-style page |
| 0:30-0:50 | Console: start `qnx-pulse`, `cat /dev/pulse/stats` | `docs/evidence/qnx-console-session.txt`, verbatim | **replayed** |
| 0:50-1:44 | Dashboard, four curves fill in, percentile table | real `pulseviz web --source file:docs/runs/run-20261204-tcg-1proc-1.jsonl`; badge reads "QNX 8.0 RECORDING" | real host tool, **replaying the committed recording** (147 frames, 0.5 s each) |
| 1:44-1:50 | Kernel trace excerpt | `docs/evidence/trace-priority-inheritance.md`, first code block; the yellow first line is a caption added for the draft | **replayed** |
| 1:50-2:05 | Console: `echo 'mode inherit' > /dev/pulse/ctl; ... cat /dev/pulse/stats`, then dashboard | `docs/evidence/qnx-console-session.txt` | **replayed**; the dashboard does not react, controls are off in replay |
| 2:05-2:25 | `make gate`: PASS 1.00x, FAIL 17.60x, expected failure confirmed | real output of `make gate`, run on this machine for the draft, shown in a terminal-style page | real output, not a live terminal |
| 2:25-2:40 | Findings panel, then AI explanation | dashboard findings are real (rule-based); the explanation is `docs/evidence/explain-output.txt` shown as a file, tagged "RECORDED OUTPUT". "Explain this run" was **not** clicked (the `anthropic` Python package is not installed here) | findings real, explanation **replayed** |
| 2:40-2:50 | Codelab scroll | `codelab/CODELAB.md` rendered to a simple HTML page | real document |

## Differences from the script in this take
- The spoken ratio is **"about eighteen times"**, not twenty-two: the replayed run 1 shows 2.88 ms vs 163.8 us (18x on the dashboard, 17.60x in the gate). The draft .srt has the same change. `docs/video/narration.txt` and `docs/video/subtitles.en.srt` were not changed. Only run 1 has a `.jsonl`, so only run 1 can be replayed with the curves filling in.
- The console commands are the ones in the evidence files (`qnx-pulse -q -r 200 -m fixed -l`, `echo 'mode inherit'`), not exactly the ones in the script table (`-r 200 -S 10`, `echo 'mode fixed; load on'`).
- The replay is started off screen at 0:10 so that the fixed/load curve is complete before "Here is the inversion" (1:20).

## What the founder still has to do (required, this draft cannot be submitted as it is)
1. **Record the live QNX capture.** The rules need footage of the project running on the device it was built for: QNX 8.0 in QEMU with `uname -a` and `pidin` on screen, and the dashboard badge reading **LIVE QNX**. Replace 0:12-0:50 and 1:50-2:05 at least; best is to re-record 0:12-2:05 as in the script (left console, right browser, 1920x1080, font 18 pt or larger).
2. Read the real p50 numbers of **your** take and say the ratio that is on screen.
3. Decide on the voice (the repo docs do not forbid a synthetic voice for this contest; check the official rules before publishing).
4. Optional: `pip install anthropic` in the host environment if you want to click "Explain this run" live.
5. Upload to YouTube as **Public** and put the link into `SUBMISSION.md` (deadline 15 Dec 2026, 2:00 pm ET).

## Checks against the video rules found in the repo
| Rule (`docs/DEMO-VIDEO-SCRIPT.md`, `SUBMISSION.md`) | Status |
|---|---|
| Under 3 minutes | OK, 2:50.5 |
| Footage of the project running on the target (QNX console on screen) | **NOT met**: replay of recorded evidence, clearly labelled |
| Dashboard badge "LIVE QNX", not "SIMULATED" | NOT met: badge reads "QNX 8.0 RECORDING" (not simulated, not live) |
| No third-party trademarks, no copyrighted music | no music; no logos on screen. The 2:25-2:40 evidence file names a third-party AI model in its header: review before publishing |
| English or English subtitles | OK |
| Every spoken number matches the screen | OK for this replay (18x) |
| Public on YouTube | founder |

## Gemini voice attempt (2026-12-04): NOT finished, quota stop
- No `-draft-gemini.mp4` was produced for any project. The existing drafts (macOS `say` voice) are unchanged.
- Model `gemini-3.8-flash-tts`, key sent in the `x-goog-api-key` header only. Local only, nothing uploaded.
- TTS usage, all four projects together: **12 requests, 3,344 characters** (10 returned audio, 1 HTTP 400, 1 HTTP 429).
  7 were voice and style tests, 2 are finished narration clips (YieldGuard scenes 0:00-0:16 and 0:16-0:35), then the stop.
- Stop reason: HTTP 429, free tier limit of **10 requests per day** for this model. Not retried. The full job needs 34 more requests (36 scenes in total).
- Voice chosen: **Charon**. Chosen from measurements only (pace about 190 words per minute, fewest long pauses); nobody has listened to it yet.
  Samples of the same sentences in Kore, Charon and Sulafat: `~/Projects/hackathon/.video-kit/gemini-tts/samples/plain-*.wav`.
- Style prompt: this model **reads the style instruction aloud** (three wordings tested, each added 4 to 7 s of speech) and rejects a system instruction (HTTP 400).
  So clips are generated from the transcript alone, with no style text.
- To resume this Gemini API variant: `TTS_PROVIDER=gemini python3 ~/Projects/hackathon/.video-kit/gemini-tts/build.py` (finished clips are cached). Replaced by the Cloud TTS run below.

## Google voice version (2026-12-04): `qnx-pulse-draft-voice.mp4`
- Provider: Google Cloud Text-to-Speech v1 (`text:synthesize`), voice **en-US-Chirp3-HD-Charon**, key sent in the `x-goog-api-key` header only (GCP free trial credit). Local only, nothing uploaded.
- File: `qnx-pulse-draft-voice.mp4`, duration 00:02:50.50 (same as the draft; video stream copied, burned subtitles unchanged), sidecar `qnx-pulse-draft-voice.en.srt`. The old draft is kept.
- This project: **9 requests, 1,539 characters** (one request per scene). All four projects plus 3 voice samples: **39 requests, 8,382 characters**, no errors.
- Text: the cues of the draft .srt, joined per scene. Spoken form differs only for pronunciation (for example `/dev/pulse/ctl`, `Pd1`, `EUR 480,000`); no style prompt (Chirp 3 HD takes text only).
- Timing: each scene clip starts 0.15 s after its scene start; speed-up at most 1.1x (used in 0 of 9 scenes). Last speech ends 166.7 s, before the end of the video.
- Sync spot-check on the finished file (scene start -> first speech): 0:30 -> 30.17 s, 1:20 -> 80.17 s, 2:25 -> 145.17 s.
- Still a REPLAY draft: the new voice does not change that.
- Not checked: nobody has listened to it. Voice quality and pronunciation of names need one listen. Voice samples (Charon, Kore, Sulafat): `~/Projects/hackathon/.video-kit/gemini-tts/samples-cloud/`.
- Rebuild: `python3 ~/Projects/hackathon/.video-kit/gemini-tts/build.py` (cached clips are not requested again).
