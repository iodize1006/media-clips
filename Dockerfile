# Media Clips image. Debian trixie + Intel's iHD driver give h264_qsv /
# hevc_qsv / av1_qsv (verified on a UHD 770).
# mesa-va-drivers: AMD's VA-API driver (radeonsi) for
# h264_vaapi / hevc_vaapi decode and encode; Debian builds it with the H.264
# and HEVC codecs on (Debian bug #1016687). libva loads the right one per
# GPU by itself (i915/xe → iHD, amdgpu → radeonsi), so none is forced.
# Pinned by digest (Debian 13.8, Python 3.12.16, the versions the licence
# notices were checked against), so every build starts from the same base.
# Bump on purpose.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# Debian ships main only; the Intel media driver lives in non-free.
RUN sed -i 's/^Components: main$/Components: main non-free non-free-firmware/' \
        /etc/apt/sources.list.d/debian.sources \
 && apt-get update \
 && apt-get install -y --no-install-recommends \
        ffmpeg intel-media-va-driver-non-free libmfx-gen1.2 mesa-va-drivers vainfo \
        fontconfig fonts-dejavu-core fonts-noto-cjk fonts-tlwg-loma-otf \
        tesseract-ocr tesseract-ocr-eng \
 && rm -f /usr/share/fonts/opentype/noto/NotoSerifCJK-*.ttc \
 && rm -rf /var/lib/apt/lists/*

# tesseract-ocr(-eng): OCR of image subtitles (pgs.py, vobsub.py); ~30 MB.

# English OCR model: tessdata_best (15.4 MB, the model the accuracy tests
# used) instead of Debian's tessdata_fast (4.1 MB; tesseract-ocr pulls it
# in anyway). Pinned to the 4.1.0 tag and checked by hash. Downloaded in a RUN,
# not ADD, so the folder and file modes are set here: with ADD the app (UID
# 1000) can't load it ("Failed loading language 'eng'"). The last
# line fails the build if UID 1000 can't read it.
RUN mkdir -p /usr/local/share/tessdata \
 && python3 -c "import hashlib, urllib.request as u; d = u.urlopen('https://raw.githubusercontent.com/tesseract-ocr/tessdata_best/4.1.0/eng.traineddata').read(); assert hashlib.sha256(d).hexdigest() == '8280aed0782fe27257a68ea10fe7ef324ca0f8d85bd2fd145d1c2b560bcb66ba', 'eng.traineddata hash mismatch'; open('/usr/local/share/tessdata/eng.traineddata', 'wb').write(d)" \
 && chmod 755 /usr/local/share/tessdata && chmod 644 /usr/local/share/tessdata/eng.traineddata \
 && setpriv --reuid=1000 --regid=1000 --clear-groups test -r /usr/local/share/tessdata/eng.traineddata \
 && TESSDATA_PREFIX=/usr/local/share/tessdata setpriv --reuid=1000 --regid=1000 --clear-groups tesseract --list-langs | grep -qx eng

# fonts-dejavu-core: fallback for subtitle burn-in (the slim image has no
# fonts). fonts-noto-cjk (Chinese, Japanese, Korean; ~40 MB, its serif files
# removed above) and fonts-tlwg-loma-otf (Thai): the letters DejaVu and Anton
# lack, picked by fontconfig letter by letter for burn-in and GIF captions,
# and by attribution.py for the label. XDG_CACHE_HOME: fontconfig needs a writable cache as UID 1000.
# LIBVA_MESSAGING_LEVEL=1: hide the libva info lines, keep errors.
# No LIBVA_DRIVER_NAME here (forcing iHD is wrong on AMD); the env file can
# still set one.
# NVIDIA_DRIVER_CAPABILITIES: on an NVIDIA host (container toolkit, --gpus),
# "video" mounts libnvidia-encode / libnvcuvid for NVENC and NVDEC; the
# toolkit's default (compute,utility) leaves them out. Ignored elsewhere.
# TESSDATA_PREFIX: Tesseract reads the best model above, not Debian's.
# HF_HOME / WHISPER_MODELS: the Whisper model (listen.py) and its download
# bookkeeping live under /config, which persists; HF_HUB_DISABLE_TELEMETRY:
# the one download sends nothing else.
# SQLITE_TMPDIR: a full VACUUM's temp copy of the index (about its size)
# goes beside it on /config, not on Docker's own disk via /var/tmp.
ENV NVIDIA_DRIVER_CAPABILITIES=compute,video,utility \
    WHISPER_MODELS=/config/whisper-models \
    HF_HOME=/config/whisper-models/hf \
    HF_HUB_DISABLE_TELEMETRY=1 \
    TESSDATA_PREFIX=/usr/local/share/tessdata \
    LIBVA_MESSAGING_LEVEL=1 \
    XDG_CACHE_HOME=/tmp \
    PYTHONUNBUFFERED=1 \
    SQLITE_TMPDIR=/config/.tmp

WORKDIR /app

# Python deps in their own layer, so code edits don't reinstall them.
COPY requirements.txt constraints.txt /app/
RUN pip install --no-cache-dir -c /app/constraints.txt -r /app/requirements.txt

COPY . /app

# Never root: ffmpeg, Tesseract and the web server
# read untrusted media files, so the image drops root even when it's run
# without compose's user: line (plain docker run, Unraid or Portainer forms).
# 1000:1000 is what the build checks above and the compose example use;
# compose's user: still overrides it. The volumes (/config, /clips, /share)
# must be writable by that user.
USER 1000:1000

# Overriding the command with "python3 /app/clip.py ..." runs the
# command-line clipper from the same image.
# Port 2547 (CLIP on a phone keypad; 8000 is crowded: Portainer's edge
# tunnel, Coolify, Paperless-ngx). PORT in the env file changes it.
EXPOSE 2547
CMD ["sh", "-c", "exec uvicorn app:app --host 0.0.0.0 --port \"${PORT:-2547}\""]
