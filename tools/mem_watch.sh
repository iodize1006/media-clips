#!/usr/bin/env bash
# Logs the media-clips container's memory with what it's doing, one line per
# sample, so a spike can be matched to the work that caused it afterwards.
#
#   nohup /path/to/media-clips/tools/mem_watch.sh >/dev/null 2>&1 &
#   tail -40 ~/mc-mem.log          # read it
#   grep -E "SPIKE|PEAK|RESTART" ~/mc-mem.log
#   pkill -f mem_watch.sh          # stop it
#
# Each line: time, anon (the app's own memory), shmem (/tmp in RAM), file
# (reclaimable cache), the change in anon since the last line, what's running
# (every child process with its input file and memory: ffmpeg, ffprobe,
# Tesseract...), and everything the app logged
# since the last line (titles finished, clips, listening, searches).
#
#   SPIKE    anon rose by SPIKE_MB or more since the last sample
#   PEAK     the highest anon so far in this run of the watcher
#   RESTART  the container started again (out of memory, a deploy, a restart)
#
# Settings by environment: CONTAINER (media-clips), INTERVAL seconds (30),
# SPIKE_MB (300), LOG (~/mc-mem.log).

CONTAINER=${CONTAINER:-media-clips}
INTERVAL=${INTERVAL:-30}
SPIKE_MB=${SPIKE_MB:-300}
LOG=${LOG:-$HOME/mc-mem.log}

# Runs inside the container: memory figures in MB, then what's running.
read -r -d '' PY <<'EOF'
import os
st = {}
for line in open("/sys/fs/cgroup/memory.stat"):
    k, v = line.split()
    if k in ("anon", "file", "shmem"):
        st[k] = int(v) >> 20
me = str(os.getpid())
seen = {}
for pid in os.listdir("/proc"):
    if not pid.isdigit() or pid in ("1", me):
        continue
    try:
        args = [a.decode("utf-8", "replace") for a in open(f"/proc/{pid}/cmdline", "rb").read().split(b"\0") if a]
        rss = 0
        for line in open(f"/proc/{pid}/status"):
            if line.startswith("VmRSS:"):
                rss = int(line.split()[1]) >> 10
    except OSError:
        continue
    if not args:
        continue
    names = [os.path.basename(a) for a in args]
    prog = next((n for n in names if n not in ("nice", "ionice", "-n", "-c", "19", "3", "sh", "timeout")), names[0] if names else "?")
    if prog in ("python3", "python3.12") and any("cgroup" in a for a in args):
        continue
    src = ""
    for i, a in enumerate(args):
        if a == "-i" and i + 1 < len(args):
            src = args[i + 1]
            break
    if not src:
        src = next((a for a in args[1:] if a.startswith("/data") or a.startswith("/media")), "")
    if src.startswith("movie="):
        src = src[6:].split("[")[0].strip("'")
    key = prog + (": " + os.path.basename(src)[:60] if src else "")
    n, r = seen.get(key, (0, 0))
    seen[key] = (n + 1, r + rss)
busy = [f"{k}{' x' + str(n) if n > 1 else ''} {r}MB" for k, (n, r) in sorted(seen.items())]
print(st.get("anon", 0), st.get("shmem", 0), st.get("file", 0), "; ".join(busy) or "-")
EOF

prev=0
peak=0
started=""
last=$(date -u +%Y-%m-%dT%H:%M:%SZ)
echo "$(date '+%F %T') watcher started: every ${INTERVAL}s, spike at +${SPIKE_MB} MB, container ${CONTAINER}" >>"$LOG"

while true; do
    now=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    ts=$(date '+%F %T')
    s=$(docker inspect -f '{{.State.StartedAt}}' "$CONTAINER" 2>/dev/null)
    if [ -z "$s" ]; then
        echo "$ts container not found" >>"$LOG"
        sleep "$INTERVAL"
        continue
    fi
    flags=""
    if [ -n "$started" ] && [ "$s" != "$started" ]; then
        flags="RESTART (started $s)"
        prev=0
        peak=0
    fi
    started=$s

    out=$(docker exec "$CONTAINER" python3 -c "$PY" 2>/dev/null)
    if [ -z "$out" ]; then
        echo "$ts no reading (container starting or stopped) $flags" >>"$LOG"
        sleep "$INTERVAL"
        continue
    fi
    read -r anon shmem file busy <<<"$out"

    delta=0
    [ "$prev" -gt 0 ] && delta=$((anon - prev))
    if [ "$prev" -gt 0 ] && [ "$delta" -ge "$SPIKE_MB" ]; then
        flags="$flags SPIKE"
    fi
    if [ "$anon" -gt "$peak" ]; then
        peak=$anon
        [ "$prev" -gt 0 ] && flags="$flags PEAK"
    fi

    # What the app logged since the last sample (finished reads, clips, listening, searches).
    did=$(docker logs --since "$last" "$CONTAINER" 2>&1 \
        | grep -vE '"(GET|HEAD|POST) /' \
        | sed -E 's/^(INFO|WARNING|ERROR): +//' | cut -c1-110 | tail -4 | paste -sd '|' -)

    printf '%s anon %5d MB (%+5d) shmem %4d file %5d | %-8s | %s | %s\n' \
        "$ts" "$anon" "$delta" "$shmem" "$file" "${flags# }" "$busy" "${did:--}" >>"$LOG"

    prev=$anon
    last=$now
    sleep "$INTERVAL"
done
