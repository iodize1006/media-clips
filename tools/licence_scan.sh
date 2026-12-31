#!/bin/sh
# Licence scan inside the built image: the licences of what the image ships,
# to check before publishing one. Run on the server, from the checkout:
#
#   tools/licence_scan.sh                          # a throwaway container of media-clips:local
#   tools/licence_scan.sh --image media-clips:1.0  # another image tag
#   tools/licence_scan.sh --exec media-clips       # inside the running container instead
#
# Writes licence-scan-<date>.txt in the current folder (and says where).
# It holds, from inside the image:
#   1. the base (Debian and Python versions);
#   2. pip-licenses for every installed Python package (pip-licenses is
#      installed into a temporary folder for the scan only, and its own
#      packages are left out of the list);
#   3. for each Debian package in DEB (below): its version and the
#      License: lines of /usr/share/doc/<package>/copyright (the first lines
#      of the file when it isn't in the machine-readable format);
#   4. ffmpeg -L's licence line.
# Reads only; changes nothing in the image or the running container. Needs
# network from the container for the pip-licenses download.
set -eu

image=media-clips:local
mode=run
target=
while [ $# -gt 0 ]; do
    case "$1" in
        --image) image=$2; shift 2 ;;
        --exec) mode=exec; target=$2; shift 2 ;;
        -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
        *) echo "unknown option: $1 (see --help)" >&2; exit 2 ;;
    esac
done

out="licence-scan-$(date +%Y-%m-%d).txt"

inner() {
cat <<'SCAN'
set -u
DEB="ffmpeg intel-media-va-driver-non-free libmfx-gen1.2 mesa-va-drivers vainfo fontconfig fonts-dejavu-core fonts-noto-cjk fonts-tlwg-loma-otf tesseract-ocr tesseract-ocr-eng"
echo "# Media Clips licence scan, $(date -u +%Y-%m-%dT%H:%MZ)"
echo
echo "## 1. Base"
echo "Debian $(cat /etc/debian_version 2>/dev/null || echo '?') · $(python3 --version 2>&1)"
echo
echo "## 2. Python packages (pip-licenses)"
T=$(mktemp -d)
if python3 -m pip install --quiet --no-cache-dir --disable-pip-version-check --no-warn-script-location \
        --target "$T" pip-licenses >"$T.log" 2>&1; then
    # Its own packages (and their dependencies) are in $T only: listed apart and left out.
    own=$(ls "$T" | sed -n 's/^\(.*\)-[^-]*\.dist-info$/\1/p' | tr '\n' ' ')
    echo "(pip-licenses $(PYTHONPATH="$T" python3 -m piplicenses --version 2>/dev/null | awk '{print $NF}'); scan-only packages left out: $own)"
    echo
    # shellcheck disable=SC2086
    PYTHONPATH="$T" python3 -m piplicenses --from=mixed --with-urls --format=markdown --order=license \
        --ignore-packages $own 2>&1
else
    echo "pip-licenses couldn't be installed (no network from the container?):"
    tail -5 "$T.log"
fi
rm -rf "$T" "$T.log"
echo
echo "## 3. Debian packages"
for p in $DEB; do
    v=$(dpkg-query -W -f='${Version}' "$p" 2>/dev/null || echo "not installed")
    echo
    echo "### $p ($v)"
    f=/usr/share/doc/$p/copyright
    if [ ! -f "$f" ]; then
        echo "(no $f)"
    elif grep -q '^Format:' "$f"; then
        grep '^License:' "$f" | sort | uniq -c | sed 's/^ *//'
    else
        echo "(not machine-readable; first lines)"
        head -n 25 "$f"
    fi
done
echo
echo "## 4. ffmpeg"
ffmpeg -hide_banner -L 2>&1 | grep -i -m 3 -E 'license|gpl' || echo "(no licence line from ffmpeg -L)"
ffmpeg -hide_banner -buildconf 2>&1 | grep -o -E -- '--enable-(gpl|version3|nonfree)' | sort -u | tr '\n' ' '
echo
SCAN
}

if [ "$mode" = exec ]; then
    inner | docker exec -i "$target" sh -s >"$out"
else
    inner | docker run --rm -i --entrypoint sh "$image" -s >"$out"
fi
echo "Written: $(pwd)/$out ($(wc -l <"$out") lines)."
