#!/usr/bin/env bash
# NAS-sized test: the app's own background work and page requests, on a
# NAS's budget (2 CPUs, 2 GB, no swap, 512 MB /tmp), in a throwaway
# container beside the live app. Nothing is stopped, nothing to undo, no
# rebuild needed: it runs the live container's own image, with this
# checkout's tools/nas_test.py mounted in.
#
#   cd /path/to/media-clips
#   tools/nas_test.sh              # start it (about an hour, in the background)
#   tools/nas_test.sh status       # what it's doing
#   tools/nas_test.sh report       # the report, once it's done
#   tools/nas_test.sh stop         # end after the current job; start again to carry on
#
# Start options: --fresh (start over: a new copy of the index, new picks),
# --only TEXT (pick only titles or paths containing TEXT), --ocr-minutes N
# (OCR budget, default 20). Settings by environment: CONTAINER
# (media-clips), OUT (~/nas-test), and the limits CPUS (2), MEMORY (2g),
# TMP_SIZE (512m). New limits run every job again with the same picks
# (the earlier results are kept beside): `MEMORY=3g tools/nas_test.sh`
# after a run that ran out.
#
# From the live container (docker container inspect) it takes: the image,
# its user and groups, the media mounts (read-only here), the network and
# the settings (so the media server can be asked about each file; they go
# through a private temporary file, deleted once the container is
# created). /config is not mounted: the dialogue index is copied into OUT
# first; the Whisper model and the stored raw tracks are mounted read-only.
set -euo pipefail

CONTAINER=${CONTAINER:-media-clips}
OUT=${OUT:-$HOME/nas-test}
CPUS=${CPUS:-2}
MEMORY=${MEMORY:-2g}
TMP_SIZE=${TMP_SIZE:-512m}
NAME=media-clips-nas-test
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
DOCKER=${DOCKER:-docker}

cmd=start
case "${1:-}" in
    start|status|stop|report) cmd=$1; shift ;;
    ""|-*) ;;
    *) echo "unknown command: $1 (start, status, stop or report)" >&2; exit 2 ;;
esac

running() { [ -n "$($DOCKER ps -q --filter "name=^/${NAME}$")" ]; }
exists() { $DOCKER container inspect "$NAME" >/dev/null 2>&1; }

case "$cmd" in
    status)
        if running; then echo "running"; else echo "not running"; fi
        [ -f "$OUT/run.log" ] && tail -n 15 "$OUT/run.log"
        if ! running && [ -s "$OUT/container.log" ]; then
            echo "--- its last output:"
            tail -n 8 "$OUT/container.log"
        fi
        [ -f "$OUT/report.md" ] && echo "report: tools/nas_test.sh report"
        exit 0 ;;
    stop)
        if ! running; then echo "not running"; exit 0; fi
        touch "$OUT/STOP"
        echo "stopping after the current job (tools/nas_test.sh status to watch; start again to carry on)"
        exit 0 ;;
    report)
        if [ -f "$OUT/report.md" ]; then cat "$OUT/report.md"; else echo "no report yet ($OUT/report.md)"; exit 1; fi
        exit 0 ;;
esac

if running; then
    echo "already running: tools/nas_test.sh status" >&2
    exit 1
fi
if exists; then                     # ours, left created but never started (a failed start, Ctrl-C)
    $DOCKER container rm "$NAME" >/dev/null
fi
if ! $DOCKER container inspect "$CONTAINER" >/dev/null 2>&1; then
    echo "no container named $CONTAINER (set CONTAINER=...)" >&2
    exit 1
fi

fresh=0
for a in "$@"; do [ "$a" = "--fresh" ] && fresh=1; done

inspect() { $DOCKER container inspect -f "$1" "$CONTAINER"; }
IMAGE=$(inspect '{{.Image}}')
ENVS=$(inspect '{{range .Config.Env}}{{println .}}{{end}}')
MOUNTS=$(inspect '{{range .Mounts}}{{.Type}}|{{.Name}}|{{.Source}}|{{.Destination}}{{println}}{{end}}')
NETMODE=$(inspect '{{.HostConfig.NetworkMode}}')
NETS=$(inspect '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{println}}{{end}}')
LIVE_USER=$(inspect '{{.Config.User}}')
GROUPS_ADD=$(inspect '{{range .HostConfig.GroupAdd}}{{println .}}{{end}}')

env_of() { printf '%s\n' "$ENVS" | sed -n "s/^$1=//p" | head -n 1; }

# A path inside the live container -> the same file on this machine.
host_path() {
    local p=$1 best="" src="" type name s d
    while IFS='|' read -r type name s d; do
        [ -n "$d" ] && [ "$type" = bind ] || continue
        case "$p" in
            "$d"|"$d"/*) if [ ${#d} -gt ${#best} ]; then best=$d; src=$s; fi ;;
        esac
    done <<< "$MOUNTS"
    [ -n "$best" ] && printf '%s%s\n' "$src" "${p#"$best"}"
}

INDEX_DB=$(env_of INDEX_DB); INDEX_DB=${INDEX_DB:-/config/dialogue-index.db}
RAW_DIR=$(env_of DIALOGUE_RAW_DIR); RAW_DIR=${RAW_DIR:-/config/dialogue-raw}
MODELS=$(env_of WHISPER_MODELS); MODELS=${MODELS:-/config/whisper-models}

CONFIG_HOST=$(host_path /config || true)
mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd -P)
if [ -n "$CONFIG_HOST" ]; then
    CONFIG_REAL=$(cd "$CONFIG_HOST" 2>/dev/null && pwd -P || echo "$CONFIG_HOST")
    case "$OUT/" in
        "$CONFIG_REAL"/*) echo "OUT ($OUT) is inside the live app's /config: pick another folder" >&2; exit 1 ;;
    esac
fi
rm -f "$OUT/STOP"

# The live index, copied (the live file is only read). Copied again if the
# live app wrote to it meanwhile (a checkpoint mid-copy tears pages); the
# copy is checked in full before use. Kept on a rerun so the picks stay
# the same; --fresh copies it again.
LIVE_DB=$(host_path "$INDEX_DB" || true)
if [ "$fresh" = 1 ] || [ ! -f "$OUT/live-index.db" ]; then
    if [ -z "$LIVE_DB" ]; then
        echo "can't find the live dialogue index: $INDEX_DB isn't on one of $CONTAINER's mounts" >&2
        exit 1
    fi
    if [ ! -r "$LIVE_DB" ]; then
        echo "can't read the live dialogue index at $LIVE_DB" >&2
        exit 1
    fi
    echo "copying the dialogue index ($(du -h "$LIVE_DB" | cut -f1))…"
    rm -f "$OUT/live-index.db" "$OUT/live-index.db-wal" "$OUT/live-index.db-shm"
    sig() { stat -c '%s %y' "$LIVE_DB" "$LIVE_DB-wal" 2>/dev/null || true; }
    copied=0
    for try in 1 2 3 4 5; do
        before=$(sig)
        cp "$LIVE_DB" "$OUT/live-index.db.part"
        rm -f "$OUT/live-index.db.part-wal"
        if [ -f "$LIVE_DB-wal" ]; then cp "$LIVE_DB-wal" "$OUT/live-index.db.part-wal"; fi
        if [ "$(sig)" = "$before" ]; then copied=1; break; fi
        echo "  the live app wrote to it meanwhile: copying again ($try)"
        sleep 5
    done
    if [ "$copied" != 1 ]; then
        echo "the live index kept changing while being copied: try again when the app is quieter" >&2
        rm -f "$OUT/live-index.db.part" "$OUT/live-index.db.part-wal"
        exit 1
    fi
    if [ -f "$OUT/live-index.db.part-wal" ]; then mv "$OUT/live-index.db.part-wal" "$OUT/live-index.db-wal"; fi
    mv "$OUT/live-index.db.part" "$OUT/live-index.db"
fi

RAW_HOST=$(host_path "$RAW_DIR" || true)
RAW_BYTES=""
if [ -n "$RAW_HOST" ] && [ -d "$RAW_HOST" ]; then
    RAW_BYTES=$(du -sb "$RAW_HOST" 2>/dev/null | cut -f1 || true)
fi
LIVE_MEM=""
if [ "$(inspect '{{.State.Running}}')" = true ]; then
    LIVE_MEM=$($DOCKER stats --no-stream --format '{{.MemUsage}}' "$CONTAINER" 2>/dev/null || true)
fi

ENVFILE=$(mktemp "$OUT/.env.XXXXXX")
chmod 600 "$ENVFILE"
trap 'rm -f "$ENVFILE"' EXIT
# Only whole NAME=value lines (a value with a line break can't go through
# an env file: its first line is kept, the rest dropped).
printf '%s\n' "$ENVS" | grep -E '^[A-Za-z_][A-Za-z0-9_]*=' \
    | grep -vE '^(HOSTNAME|HOME|INDEX_OCR_THREADS|WHISPER_THREADS|WHISPER_MODELS|HF_HOME|HF_HUB_OFFLINE|SQLITE_TMPDIR|INDEX_DB|SETTINGS_DB|DIALOGUE_RAW_DIR|TMPDIR|NAS_[A-Z_]*)=' \
    > "$ENVFILE" || true

RUN_USER=${LIVE_USER:-$(id -u):$(id -g)}
case "${RUN_USER%%:*}" in
    "$(id -u)") ;;
    *[!0-9]*) ;;
    *) echo "note: the live app runs as user ${RUN_USER%%:*}, you as $(id -u): $OUT must be writable by it" ;;
esac
args=(create --name "$NAME" --rm --init --user "$RUN_USER"
      --cpus "$CPUS" --memory "$MEMORY" --memory-swap "$MEMORY"
      --tmpfs "/tmp:size=$TMP_SIZE,mode=1777"
      --env-file "$ENVFILE"
      -e INDEX_OCR_THREADS=1 -e WHISPER_THREADS=1 -e WHISPER_MODELS=/models -e HOME=/scratch
      -e NAS_IN_CONTAINER=1 -e "NAS_RAW_BYTES=$RAW_BYTES" -e "NAS_IMAGE=$IMAGE" -e "NAS_LIVE_MEM=$LIVE_MEM")
while read -r g; do [ -n "$g" ] && args+=(--group-add "$g"); done <<< "$GROUPS_ADD"

# A read-only bind mount (--mount for paths with a colon, which -v can't take).
bind_ro() {
    case "$1$2" in
        *:*) args+=(--mount "type=bind,src=$1,dst=$2,readonly") ;;
        *) args+=(-v "$1:$2:ro") ;;
    esac
}
args+=(-v "$OUT:/scratch")
bind_ro "$HERE/nas_test.py" /nas/nas_test.py

MODELS_HOST=$(host_path "$MODELS" || true)
if [ -n "$MODELS_HOST" ] && [ -d "$MODELS_HOST" ]; then
    bind_ro "$MODELS_HOST" /models
else
    echo "note: no Whisper model folder found (listening will show as not tested)"
fi
if [ -n "$RAW_HOST" ] && [ -d "$RAW_HOST" ]; then
    bind_ro "$RAW_HOST" /live-raw
fi

# Media: every other folder the live container has, read-only.
while IFS='|' read -r type name src dst; do
    [ -n "$dst" ] || continue
    case "$dst" in
        /config|/config/*|/clips|/clips/*|/share|/share/*|/tmp|/tmp/*|/dev/*|/scratch|/nas|/nas/*|/models|/live-raw) continue ;;
    esac
    case "$type" in
        bind) bind_ro "$src" "$dst" ;;
        volume) args+=(--mount "type=volume,src=$name,dst=$dst,readonly") ;;
        *) echo "WARNING: $type mount $dst not passed on: files there will be missing from the test" ;;
    esac
done <<< "$MOUNTS"

extra_nets=()
case "$NETMODE" in
    host|container:*|none) args+=(--network "$NETMODE") ;;
    *)
        first=""
        while read -r n; do
            [ -n "$n" ] || continue
            if [ -z "$first" ]; then first=$n; else extra_nets+=("$n"); fi
        done <<< "$NETS"
        [ -n "$first" ] && args+=(--network "$first") ;;
esac

# Its output goes to OUT/container.log too, so a start-up failure is still
# there after --rm takes the container away.
args+=(--entrypoint sh "$IMAGE" -c 'exec python3 /nas/nas_test.py "$@" >>/scratch/container.log 2>&1'
       nas_test --scratch /scratch "$@")

: > "$OUT/container.log"
$DOCKER "${args[@]}" >/dev/null
rm -f "$ENVFILE"
started=0
cleanup_created() { [ "$started" = 1 ] || $DOCKER container rm -f "$NAME" >/dev/null 2>&1 || true; }
trap 'rm -f "$ENVFILE"; cleanup_created' EXIT
for n in "${extra_nets[@]}"; do $DOCKER network connect "$n" "$NAME"; done
$DOCKER start "$NAME" >/dev/null
started=1

sleep 3
if ! running; then
    echo "it has already ended; its output:"
    tail -n 15 "$OUT/container.log"
    exit 0
fi
echo "started: $NAME (limits: $CPUS CPUs, $MEMORY memory, no swap, $TMP_SIZE /tmp), results in $OUT"
echo "  tools/nas_test.sh status    # progress"
echo "  tools/nas_test.sh report    # once it says report: …"
echo "  tools/nas_test.sh stop      # end after the current job"
