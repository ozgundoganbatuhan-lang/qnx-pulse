# Setup: QNX SDP 8.0 + QEMU target (Linux host, or macOS via a container)

QNX SDP 8.0 host tools officially support **Ubuntu 22.04/24.04 LTS, RHEL 9 and Windows 10/11 (x86_64)**.
macOS and ARM hosts are **not** supported. On an **Intel Mac**, run the Linux host tools in an Ubuntu 24.04 amd64
container (colima/Docker, native x86_64, no emulation). The published results come from a QNX target that runs in QEMU with
**TCG** (software CPU emulation) inside that same container: colima offers no nested KVM, and Homebrew no longer ships QEMU
bottles for Intel Macs, so HVF was not used.
Apple Silicon Macs cannot run the x86_64 host tools natively; use a Linux/Windows PC or a cloud VM there.

Steps marked **[you]** need a human with the myQNX account. Everything else is scripted.

## 1. License and account [you]

1. Sign in at <https://www.qnx.com/account/> (myQNX).
2. Get the free non-commercial license from <https://qnx.software/en/developers/get-started/qnx-everywhere>.
3. In the **myQNX License Manager**, *accept* the license and *deploy* it to your own account. The QNX Quickstart guide describes these steps under "Installation".

## 2. Install QNX Software Center and SDP 8.0

### Linux host [you: sign-in]
1. Download the QNX Software Center installer for Linux (`qnx-setup-*-linux.run`) from myQNX → Downloads.
2. `chmod +x qnx-setup-*-linux.run && ./qnx-setup-*-linux.run`, then start QSC and sign in with your myQNX credentials.
3. **Add Installation → QNX Software Development Platform 8.0**, install to `~/qnx800`.
4. Also install the package **`com.qnx.qnx800.quickstart.qemu`** (QEMU quickstart image) if you want the prebuilt target image.
   It lands in `~/qnx800/images/qemu`. Run `unpack_qemu_image.sh` there.

### macOS (Intel) host
```sh
brew install colima docker            # qemu from brew is optional (see step 4)
colima start --cpu 4 --memory 6 --disk 60
mkdir -p ~/qnx-installer && cp ~/Downloads/qnx-setup-*-linux.run ~/qnx-installer/qnx-setup-linux.run
# extract only (nothing is installed on the Mac); run inside the container:
DOCKER_HOST=unix://$HOME/.colima/default/docker.sock docker run --rm --platform linux/amd64 \
  -v $HOME/qnx-installer:/inst qnx-pulse-host:24.04 sh /inst/qnx-setup-linux.run --noexec --target /inst/stage
scripts/qsc-install.sh                # [you] prompts for myQNX e-mail + password (hidden), then installs
```
`scripts/qsc-install.sh` drives `qnxsoftwarecenter_clt` (QSC 2.0.4 command-line client) in the container:
`-syncLicenseKeys`, `-installBaseline com.qnx.qnx800 -destination ~/qnx800`, `-installPackage com.qnx.qnx800.quickstart.qemu`.
To verify: `scripts/qnx-env.sh qcc -V` lists `gcc_ntox86_64` and `gcc_ntoaarch64le`.

## 3. Build
```sh
scripts/qnx-env.sh make -C target            # macOS
source ~/qnx800/qnxsdp-env.sh && make -C target   # Linux
file target/build/x86_64/qnx-pulse           # ELF 64-bit LSB executable, x86-64 ... (QNX Neutrino)
```

## 4. Boot the QNX 8.0 target

* **Linux (official path):** `cd ~/qnx800/images/qemu/qemu && mkqnximage --run`. This uses bridge `virbr0`.
  `mkqnximage --getip` prints the target IP, and `mkqnximage --stop` stops it.
* **macOS, qemu without brew (default on Intel Macs in 2026):** `IMG_DIR=~/qnx800/images/qemu/qemu scripts/run-qemu-docker.sh`.
  This runs QEMU with TCG inside the container (colima has no nested KVM). It is slower, but the target is real QNX 8.0.
* **macOS with a native QEMU (HVF), untested by us:** `IMG_DIR=~/qnx800/images/qemu/qemu scripts/run-qemu-macos.sh`. This uses user-mode networking:
  `localhost:2222` reaches target ssh and `localhost:7311` reaches the probe stream. Log in on the serial console as `root` / `root`
  (the QEMU quickstart image default).
* **Lean image instead of the desktop image:** in the container, `mkdir img && cd img && mkqnximage --type=qemu --arch=x86_64 --build`,
  then point `IMG_DIR` at that directory.

### What was actually used for the published results (Intel Mac, Dec 2026)
```sh
scripts/qnx-env.sh bash -c 'mkdir -p vm/img && cd vm/img && mkqnximage --noprompt --type=qemu --arch=x86_64 --cpu=2 --ram=1G --hostname=qnxpulse --ssh-ident=none --build'
cat > vm/img/local/snippets/system_files.custom <<'X'
[perms=555] bin/qnx-pulse=/work/target/build/x86_64/qnx-pulse
[perms=555] bin/qnxping=/work/codelab/code/ping
[perms=555] bin/pingdev=/work/codelab/code/pingdev
[perms=555] bin/traceprinter=usr/bin/traceprinter
X
scripts/qnx-env.sh bash -c 'cd vm/img && mkqnximage --noprompt --build'   # binaries land in /system/bin
IMG_DIR=vm/img scripts/run-qemu-docker.sh                                # boots, waits for "Startup complete"
python3 scripts/qnx-console.py 'uname -a' 'qnx-pulse -q -r 200 -S 10 -t 81 &'    # add -x for two processes
cd host && python3 -m pulseviz dump --source tcp:127.0.0.1:7311 --record ../docs/runs/run-$(date +%Y%m%d-%H%M).jsonl --wait 79
```
Each published run is two full sweep cycles (4 scenarios x 10 s x 2). It was repeated three times per mode; see `docs/runs/`.
`tracelogger` is part of the default `mkqnximage` image (`/system/bin/tracelogger`, instrumented kernel `procnto-smp-instr`);
`traceprinter` is added by the line above. `docs/evidence/trace-priority-inheritance.md` shows how the kernel trace was captured.
Under TCG with `-cpu max`, the image's OpenSSH `sshd` dies with a memory fault, and `-cpu qemu64` does not boot. That is why the workflow uses
the serial console (TCP 4444) and qnx-pulse's own TCP stream instead of ssh/scp. With hardware virtualization (KVM) the normal
ssh path is expected to work; we could not test that on this machine.

## 5. Deploy and run
```sh
scp -P 2222 target/build/x86_64/qnx-pulse root@127.0.0.1:/tmp/        # or: scripts/demo.sh
# target console:
/tmp/qnx-pulse -S 5 &
cat /dev/pulse/stats
pidin -p qnx-pulse                         # threads pulse-client/-load/-srv-* with prio 40/20/10
# host:
cd host && python3 -m pulseviz web --source tcp:127.0.0.1:7311
```
If sshd on the image does not allow root logins, copy the file as the image's non-root user, or enable it on the
console (`/etc/ssh/sshd_config`, `PermitRootLogin yes`, restart sshd) **only on this throwaway VM**.

## Known limits
* QEMU numbers include host noise (vCPU preemption, VM exits). They demonstrate mechanisms, not hardware budgets.
* At 1 kHz the timer metric reflects the target's clock period. `qnx-pulse -k 100000` sets a 100 µs tick (root).
