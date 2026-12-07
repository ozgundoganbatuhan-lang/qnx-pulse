# Submission checklist: QNX Global Hackathon (qnx-pulse)

Rules read on 2026-12-07 from the official pages:
[Official Rules](https://qnx.devpost.com/rules) · [Overview](https://qnx.devpost.com/) · [Resources](https://qnx.devpost.com/resources).
Quotes below are from the Official Rules unless marked otherwise.

## Deadline
- Submission Period: November 2, 2026 (11:00 am ET) to **December 15, 2026, 2:00 pm ET** (20:00 in Türkiye, UTC+3).
- Drafts can be saved before the deadline; after it, the submission cannot be changed.

## What the submission must contain (Section 4, "Submission Requirements")
| Requirement (rules) | qnx-pulse | Status |
|---|---|---|
| Project "runs on or targets QNX 8.0"; host tools allowed if they build/test/analyze software for QNX 8.0 | probe runs on QNX 8.0 (`target/`), host tool analyzes QNX 8.0 kernel traces and drives `qcc` | OK |
| Public repo on GitHub/GitLab/Bitbucket with all source, assets and instructions | https://github.com/ozgundoganbatuhan-lang/qnx-pulse | OK |
| Open source licence file, **detectable in the repo's About section** | `LICENSE` (MIT); GitHub shows "MIT license" in About | check once on the repo page |
| Repo must show it "genuinely builds for or runs on QNX 8.0" | `target/Makefile`, `docs/evidence/qnx-build.log`, live traces in `docs/evidence/fix/` | OK |
| Build and run instructions naming **QNX version, target (hardware or QEMU), toolchain** | `README.md` "QNX setup used" + `docs/SETUP.md` (QNX SDP 8.0, QEMU x86_64 TCG, `qcc 12.2.0 -Vgcc_ntox86_64`) | OK |
| One category on the form | **Developer Tooling & Host Tools** | founder picks it |
| Text description of features and functionality | `~/Desktop/QNX-Devpost-FINAL.md` | ready |
| "Evidence of QNX use": name the files, functions, output or demo so reviewers can verify | "Where to verify the QNX connection" block in the Devpost text | ready |
| Project new or **significantly updated** after Nov 2, 2026 | repo created and built during the Submission Period (first commit after Nov 2) | OK, say so in the text |

## Video rules (Section 4)
- "should be **less than three (3) minutes**. Judges are not required to watch beyond three minutes".
- "should include **footage that shows the Project functioning on the device for which it was built**" (for us: QNX 8.0 in QEMU; the rules list QEMU as a supported target in "What to Create").
- "must be uploaded to and made **publicly visible on YouTube**" and linked on the form.
- "must **not include third party trademarks, or copyrighted music** or other material unless the Entrant has permission".
- Language: all materials in English, or with an English translation (Section 4, "Language Requirements").

**AI / synthetic voice:** the Official Rules, the overview page and the resources page contain **no rule on AI-generated or
synthetic narration** (searched 2026-12-07 for voice, narration, synthetic, AI-generated). It is therefore not forbidden. We use
a synthetic voice (Google Cloud Text-to-Speech, Chirp 3 HD "Charon", within the free-trial credit) and **disclose it** in the
YouTube description and on the end card. Rights: the narration text is ours; TTS output may be used by the account holder.
Note the IP clause (Section 4, "Intellectual Property"): third-party technical assistance is allowed if the submission is the
Entrant's own work and the Entrant owns the rights.

Our video `docs/video/final/qnx-pulse-v1.mp4` (kept out of git, size): see "Video" below.

## Judging (Section 6)
Stage One pass/fail (fits the theme, uses the QNX SDK), then four **equally weighted** criteria:
Technological Implementation · Design · Potential Impact · Innovation & AI Creativity.
Judges "may choose to judge based solely on the text description, images, and video".

## Bonus prizes (Section 6 + prize table)
- **Best Codelab/Tutorial** ($3,500): give the codelab URL in the designated form field; it must be authored during the
  Submission Period and teach a task on or for QNX 8.0. Ours: https://github.com/ozgundoganbatuhan-lang/qnx-pulse/blob/main/codelab/CODELAB.md
- **Best Use of QNX-specific Technologies** ($3,500): open to any eligible submission ("native message passing, resource managers,
  microkernel architecture, ... real-time services").
- A project can win **one Overall prize, one Bonus prize and one Community Choice prize**. Enter both bonus prizes if the form offers a checkbox.

## Form fields (Devpost "Enter a Submission" page)
| Field | Where the text is |
|---|---|
| Project name, elevator pitch (tagline) | `~/Desktop/QNX-Devpost-FINAL.md`, top |
| About the project (Inspiration, What it does, How we built it, Challenges, Accomplishments, What we learned, What's next) | same file |
| Built with | same file |
| "Try it out" links | repo + codelab |
| Image gallery (images) | same file, "Gallery" with captions |
| Video demo link (YouTube, public) | upload `docs/video/final/qnx-pulse-v1.mp4`, title + description in the same file |
| Category | Developer Tooling & Host Tools |
| Repository URL | https://github.com/ozgundoganbatuhan-lang/qnx-pulse |
| Codelab URL (bonus) | codelab link above |
| Official Rules checkbox | founder ticks it |

## Founder: the last steps
1. Upload `docs/video/final/qnx-pulse-v1.mp4` to YouTube as **Public** (not Unlisted), paste title + description from the Devpost file; upload `qnx-pulse-v1.srt` as English captions.
2. Open the Devpost form, paste each section from `~/Desktop/QNX-Devpost-FINAL.md`, upload the gallery images in the listed order.
3. Pick the category, add the codelab URL, tick both bonus prizes if offered, tick the rules box, Submit before **15 Dec, 14:00 ET**.
