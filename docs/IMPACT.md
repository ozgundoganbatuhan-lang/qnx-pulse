# Why priority inversion matters: real incidents, standards and our own evidence

Every number below has a public source or is reproduced by a test in this repo
(`host/tests/test_inversions.py::SystemWideTraces::test_impact_figures_in_submission_are_reproducible`).
Sources were checked on 5 December 2026.

## 1. It has happened in the field, and the fix was one flag

**Mars Pathfinder, July 1997.** The lander kept resetting itself on Mars. Glenn Reeves, who led the flight software team at
JPL, wrote that the high-priority `bc_dist` task was blocked by the much lower-priority ASI/MET task holding a shared resource
(a VxWorks semaphore) while medium-priority tasks ran, so a watchdog reset the system. The team reproduced it on the ground
"in less than 18 hours" from a trace, and the fix was to change the semaphore's creation flags to **enable priority inheritance**.
- G. Reeves, reply to "What really happened on Mars?", December 1997:
  https://www.cs.unc.edu/~anderson/teach/comp790/papers/mars_pathfinder_long_version.html
- M. Jones' original summary: https://www.cs.cornell.edu/courses/cs614/1999sp/papers/pathfinder.html

This is exactly the shape qnx-pulse handles on QNX: the bug is one creation flag (`_NTO_CHF_FIXED_PRIORITY` on a channel, or a
mutex without `PTHREAD_PRIO_INHERIT`), it is invisible in review, it appears only under load, and it is diagnosed from a kernel
trace. Pathfinder needed a trace and a human team; qnx-pulse reads the `tracelogger` dump, proposes the flag change and lets the
next trace accept or reject it.

**The theory.** L. Sha, R. Rajkumar, J. P. Lehoczky, "Priority Inheritance Protocols: An Approach to Real-Time Synchronization",
IEEE Transactions on Computers 39(9):1175–1185, Sept. 1990, doi:10.1109/12.57058. Without inheritance, a high-priority task's
blocking time is unbounded (any number of medium-priority tasks can run first); with it, the blocking is bounded.

**QNX semantics.** QNX gives inheritance on message passing by default; `_NTO_CHF_FIXED_PRIORITY` turns it off for one channel:
https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/c/channelcreate.html and
https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.sys_arch/topic/ipc_Priority_inheritance_messages.html

## 2. Where it lands today: cars and robots

- **Automotive reach.** QNX says its software is embedded in more than **275 million vehicles** (press release 16 Dec 2025,
  volume figure from Counterpoint Research; a company-promoted number):
  https://www.accessnewswire.com/newsroom/en/electronics-and-engineering/qnx-embedded-technology-now-powering-more-than-275-million-vehicles-on-1117036
- **Functional safety.** ISO 26262-6:2018, informative Annex D (D.2.2 "Timing and execution"), lists *blocking of execution*,
  *deadlocks*, *livelocks*, *incorrect allocation of execution time* and *incorrect synchronization* as interference faults that a
  safety case must address (summary in the ZVEI best-practice guideline, 2020:
  https://www.zvei.org/fileadmin/user_upload/Presse_und_Medien/Publikationen/2020/Dezember/Best_Practice_Guideline_Software_for_Safety-Related_Automotive_Systems/Best-Practice-Guideline-Software-for-Safety-Related-Automotive-Systems.pdf).
  A QNX white paper notes such timing faults "can seldom be detected or reproduced by testing":
  https://blackberry.qnx.com/content/dam/qnx/whitepapers/2013/qnx_ISO26262_isolation.pdf.
  A CI gate that fails a build on any inversion episode in a kernel trace (`gate --max-inversions 0`) is evidence of the kind
  such a safety case needs. (We do not claim ISO 26262 qualification of qnx-pulse.)
- **Robotics.** ros2_control's documentation states the budget directly: at a 100 Hz controller-manager rate, all controller
  `update()` plus hardware `read()`/`write()` calls must finish in under 10 ms:
  https://control.ros.org/rolling/doc/ros2_control/controller_manager/doc/running_controllers_asynchronously.html.
  Priority inversion inside ROS 2 executors is an active research topic, e.g. "Timing Analysis and Priority-driven Enhancements
  of ROS 2 Multi-threaded Executors", arXiv:2408.08440: https://arxiv.org/abs/2408.08440.

## 3. Our evidence on a real QNX 8.0 system (traces we did not write)

`make systemwide` runs the detector on two unfiltered, system-wide `tracelogger` dumps of a stock QNX 8.0 x86_64 target
(QEMU TCG), recorded with `scripts/systrace-target.sh` and committed unedited in `docs/evidence/systemwide/`:

| Trace | MsgSend exchanges | Mutex waits | Episodes | Inverted time | Worst episode |
|---|---:|---:|---:|---:|---:|
| stock QNX services, 5 s | 8,057 | 80 | 0 | 0 | none |
| stock + one `_NTO_CHF_FIXED_PRIORITY` channel, 6.0 s | 9,372 | 98 | 446 (1 pattern) | 2,871.87 ms (48% of the window) | 18.37 ms |

Read the times as emulated time: they show the mechanism and proportions, not a hardware budget. Still, the worst single wait
of the prio-40 client (18.37 ms) is longer than a whole 10 ms period of a 100 Hz control loop, and it was caused by one flag. The
stock prio-21 threads of `io-sock`, `io-usb-otg`, `devb-eide` and `procnto` also preempted the stuck server, so the inversion is
not an artefact of our own hog alone.

## 4. What we looked for and did not find

We searched for an open, real-world QNX workload or RTOS benchmark that exercises prioritised message passing and that could run
on the QEMU QNX 8 target (the qnx-ports organisation's list, rt-tests/cyclictest, ROS 2 ports). We found no ready-made benchmark
of that kind, so the stock-system trace above is our real-world evidence: zero false positives on 8,057 exchanges between
services we did not write. Hardware (Raspberry Pi 4) numbers remain future work.
