# Runs ON the QNX 8.0 target (ksh). Records an UNFILTERED, system-wide kernel trace while
# stock QNX utilities generate message traffic, and uploads the traceprinter dump to the host.
#   $1 = tag   $2 = seconds   $3 = "stock" (stock utilities only) or "mixed" (+ qnx-pulse fixed/load)
# Driven by scripts/systrace.py through the serial console and the file drop (scripts/xfer-server.py).
TAG=$1; S=$2; MODE=$3
tracelogger -w -F1 -F2 -s $S -f /dev/shmem/$TAG.kev >/dev/null 2>&1 & T=$!
sleep 0.3
if [ "$MODE" = "mixed" ]; then
  /system/bin/qnx-pulse -m fixed -l -r 200 -p 0 -n -q -t $(( S - 1 )) > /tmp/$TAG.probe 2>&1 &
fi
( while :; do
    find /proc/boot /system/bin -name 'x*' > /dev/null 2>&1
    pidin -f anp > /dev/null 2>&1
    ls -lR /dev > /dev/null 2>&1
    slog2info > /dev/null 2>&1
    sleep 0.2
  done ) & W=$!
( sleep 2; pidin -f anp > /tmp/$TAG.pidin 2>&1 ) &   # names of every process alive during the trace
wait $T
kill $W 2>/dev/null
sleep 1
traceprinter -p '%t CPU:%02C %Z:%z' -f /dev/shmem/$TAG.kev > /tmp/$TAG.txt
curl -s -T /tmp/$TAG.txt http://10.0.2.2:8088/$TAG.txt
curl -s -T /tmp/$TAG.pidin http://10.0.2.2:8088/$TAG.pidin
rm -f /dev/shmem/$TAG.kev /tmp/$TAG.txt /tmp/$TAG.pidin /tmp/$TAG.probe
echo "@@SYSDONE@@ $TAG ok"
