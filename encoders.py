"""Which video encoder exports and previews use, so a server without an
Intel GPU (or without any) can still export:

- /admin's Hardware acceleration Off: the CPU (libx264).
- On, Encoder Auto (default): the first hardware encoder that passes a short
  test encode (Quick Sync, NVIDIA NVENC, then VA-API), else the CPU.
- On, a specific encoder: that one; if it fails its test, the CPU, with the
  reason shown on /admin.

The CPU encodes H.264 only (libx265 is far too slow for a 4K Keep in vault),
at libx264's veryfast preset. The quality setting's number is used as
libx264's CRF: the same 0-51 scale, lower is better, and close enough to
Quick Sync's ICQ that 20 is a sensible default for both.

A test result is remembered (a pass for good, a failure for FAIL_TTL), so
an export doesn't wait on a test each time; a hardware encode that fails at
export marks its encoder failed (fail()) and the export retries on the CPU.
"""
import logging
import os
import subprocess
import threading
import time

import settings as S

log = logging.getLogger("uvicorn.error")


def _cuda_cache():
    """Where the NVIDIA driver keeps the CUDA kernels it compiles for this
    card (ffmpeg's scale_cuda). Its default is ~/.nv/ComputeCache, but the
    container runs as UID 1000 with HOME=/, which it can't write: every
    ffmpeg run would compile them again, about 2.7 s on each NVIDIA preview
    and export (measured on an RTX 4060 laptop). /config keeps them across
    restarts and rebuilds; /tmp when /config isn't there (hwtest.py).
    A CUDA_CACHE_PATH set in .env wins. Nothing on hosts without NVIDIA."""
    if os.environ.get("CUDA_CACHE_PATH"):
        return
    places = [os.path.join(S.CONFIG_DIR, "cuda-cache")] if os.path.isdir(S.CONFIG_DIR) else []
    for d in [*places, "/tmp/cuda-cache"]:
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            continue
        if os.access(d, os.W_OK):
            os.environ["CUDA_CACHE_PATH"] = d
            return


_cuda_cache()

# The Encoder setting's values (settings.py "encoder"). New hardware kinds
# get new numbers; existing ones never change (they're stored).
AUTO, QSV, CPU, VAAPI, NVENC = 0, 1, 2, 3, 4
CHOICE_KIND = {QSV: "qsv", CPU: "cpu", VAAPI: "vaapi", NVENC: "nvenc"}

KINDS = {
    "qsv": {"label": "Intel Quick Sync", "h264": "h264_qsv", "hevc": "hevc_qsv"},
    # VA-API: AMD through Mesa's radeonsi driver, and any Intel
    # GPU through iHD. Software frames are uploaded (hwupload) at the end of
    # the filter graph; everything before it (tone-map, subtitles) is the same.
    "vaapi": {"label": "VA-API", "h264": "h264_vaapi", "hevc": "hevc_vaapi"},
    # NVENC: NVIDIA through the NVIDIA container toolkit (the image asks for
    # its video capability). Takes the same software nv12 frames as Quick
    # Sync; no upload or device options. Tested on an RTX 4060 laptop under
    # Windows and Linux.
    "nvenc": {"label": "NVIDIA NVENC", "h264": "h264_nvenc", "hevc": "hevc_nvenc"},
    "cpu": {"label": "CPU", "h264": "libx264", "hevc": "libx264"},   # H.264 only on the CPU
}
# Hardware Auto tries, in order. NVENC before VA-API: on a box with an AMD
# or Intel iGPU and an NVIDIA card, the NVIDIA one is the one passed in for this.
ORDER = ["qsv", "nvenc", "vaapi"]
CPU_ENCODER = "libx264"
CPU_PRESET = "veryfast"
FAIL_TTL = 600           # a failed test is tried again after 10 minutes
DEFAULT_NODE = "/dev/dri/renderD128"
RENDER_NODE = os.environ.get("RENDER_NODE", DEFAULT_NODE)
VENDORS = {"0x8086": "Intel", "0x1002": "AMD", "0x10de": "NVIDIA"}
# libva picks its driver per device from the kernel driver (i915/xe → iHD,
# amdgpu → radeonsi; the image has both), so nothing forces one: a forced
# name would be wrong for the other GPU on a two-GPU machine.
# LIBVA_DRIVER_NAME in .env still overrides.
_low_power = set()       # VA-API encoders that open only in low-power mode (newer Intel)


def nvidia_present():
    """An NVIDIA GPU handed to the container: /dev/nvidia* from the container
    toolkit on Linux, or /dev/dxg under Docker Desktop on Windows (WSL2's
    GPU passthrough, which Docker only offers for NVIDIA)."""
    return any(os.path.exists(d) for d in ("/dev/nvidiactl", "/dev/nvidia0", "/dev/dxg"))


def gpu_vendor(node=None):
    """'Intel' | 'AMD' | 'NVIDIA' | None, from the render node's PCI vendor."""
    try:
        name = os.path.basename(os.path.realpath(node or RENDER_NODE))   # by-path links too
        with open(f"/sys/class/drm/{name}/device/vendor") as f:
            return VENDORS.get(f.read().strip().lower())
    except OSError:
        return None

_lock = threading.Lock()
_tests = {}              # encoder name -> (ok, reason, when)
_failed = {}             # encoder name -> (reason, when): a real export failed on it (fail())
_running = {}            # encoder name -> Lock: one test at a time per encoder
_listed = None           # encoders this ffmpeg build has


def listed():
    """Video encoder names in ffmpeg -encoders (cached)."""
    global _listed
    if _listed is None:
        try:
            out = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"],
                                 capture_output=True, text=True, errors="replace", timeout=10).stdout
            _listed = {ln.split()[1] for ln in out.splitlines() if ln.strip().startswith("V") and len(ln.split()) > 1}
        except (OSError, subprocess.SubprocessError):
            return set()
    return _listed


def _test_cmd(name, low_power=None):
    """A quarter second of test picture through the encoder, fed as the
    exports feed it (software nv12 frames, a stated frame rate, uploaded
    for VA-API)."""
    return ["ffmpeg", "-nostdin", "-v", "error", *device_args(name), "-f", "lavfi",
            "-i", "testsrc2=size=320x240:rate=24", "-t", "0.25", "-vf", "format=nv12" + upload_filter(name),
            "-c:v", name, *quality_args(name, 25), *(["-low_power", "1"] if low_power else []), "-f", "null", "-"]


def _run_test(name):
    """(ok, reason). Hardware encoders need the render node first."""
    if name not in listed():
        return False, f"{name} isn't in this ffmpeg build"
    if is_nvenc(name):
        if not nvidia_present():
            return False, "no NVIDIA GPU in the container (--gpus all / the NVIDIA container toolkit)"
    elif name != CPU_ENCODER and not os.access(RENDER_NODE, os.R_OK | os.W_OK):
        return False, f"no access to {RENDER_NODE}"
    def run(low_power=False):
        try:
            r = subprocess.run(_test_cmd(name, low_power), capture_output=True, text=True, errors="replace", timeout=20)
        except (OSError, subprocess.SubprocessError) as e:
            return False, f"test encode didn't run: {e}"
        if r.returncode != 0:
            last = (r.stderr or "").strip().splitlines()[-1:] or [f"ffmpeg exit {r.returncode}"]
            return False, f"test encode failed: {last[0][:160]}"
        return True, ""
    ok, why = run()
    if not ok and is_vaapi(name) and run(low_power=True)[0]:
        # Intel Arc and Meteor Lake on offer only the low-power entrypoint
        # (VAEntrypointEncSliceLP); h264_vaapi won't open there without it.
        _low_power.add(name)
        return True, ""
    return ok, why


def _cached(name, fresh):
    """The remembered (ok, reason), or None when a test is due. A failed
    export (fail()) holds for FAIL_TTL even against a fresh test: the test
    clip can pass where real footage failed."""
    f = _failed.get(name)
    if f and time.monotonic() - f[1] < FAIL_TTL:
        return False, f[0]
    hit = _tests.get(name)
    if hit and not fresh and (hit[0] or time.monotonic() - hit[2] < FAIL_TTL):
        return hit[0], hit[1]
    return None


def test(name, fresh=False):
    """(ok, reason) for one encoder, from the remembered result unless fresh
    or a failure has aged out. Callers asking at once share one test."""
    with _lock:
        hit = _cached(name, fresh)
        if hit:
            return hit
        gate = _running.setdefault(name, threading.Lock())
    t0 = time.monotonic()
    with gate:
        with _lock:
            done = _tests.get(name)
            if done and done[2] >= t0:         # another caller tested it while this one waited
                return _cached(name, fresh=False)
        ok, why = _run_test(name)
        with _lock:
            _tests[name] = (ok, why, time.monotonic())
            hit = _cached(name, fresh=False)    # a fail() that landed meanwhile wins
    if not ok:
        log.info("encoders: %s unavailable (%s)", name, why)
    return hit


def fail(name, why):
    """A real export on this hardware encoder failed (and the CPU retry
    worked): use the CPU for FAIL_TTL, then test again."""
    if name == CPU_ENCODER or name not in {e for k in ORDER for e in (KINDS[k]["h264"], KINDS[k]["hevc"])}:
        return
    with _lock:
        _failed[name] = (why, time.monotonic())
    log.warning("encoders: %s failed an export, the CPU encodes for %d min: %s", name, FAIL_TTL // 60, why)


def _kind_ok(kind, codecs, fresh=False):
    for codec in codecs:
        ok, why = test(KINDS[kind][codec], fresh)
        if not ok:
            return False, why
    return True, ""


def resolve(codecs=("h264",), fresh=False, tried=None):
    """(kind, note): the encoder kind to use for these output codecs and,
    when it isn't the hardware asked for, why (for /admin and the log).
    tried: a dict to fill with each hardware kind Auto passed over and why."""
    if not S.get("hardware_acceleration"):
        return "cpu", "Hardware acceleration is off"
    choice = S.get("encoder")
    if choice == CPU:
        return "cpu", "CPU set in /admin"
    if choice in CHOICE_KIND:
        kind = CHOICE_KIND[choice]
        ok, why = _kind_ok(kind, codecs, fresh)
        return (kind, "") if ok else ("cpu", f"{KINDS[kind]['label']}: {why}")
    for kind in ORDER:
        ok, why = _kind_ok(kind, codecs, fresh)
        if ok:
            return kind, ""
        if tried is not None:
            tried[kind] = why
    return "cpu", "No hardware encoder found"


def encoder_for(codec):
    """The ffmpeg encoder for an export in codec ('h264' | 'hevc')."""
    kind, _ = resolve((codec,))
    return KINDS[kind][codec]


def preview_encoder():
    """The H.264 encoder a preview tries first."""
    return encoder_for("h264")


def is_hardware(name):
    return name != CPU_ENCODER


def is_hevc(name):
    return name.startswith("hevc_") or name == "libx265"


def is_vaapi(name):
    return name.endswith("_vaapi")


def is_nvenc(name):
    return name.endswith("_nvenc")


def device_args(name):
    """Global ffmpeg options the encoder needs before the inputs: VA-API
    encodes from a device the filter graph uploads to."""
    if is_vaapi(name):
        return ["-init_hw_device", f"vaapi=enc:{RENDER_NODE}", "-filter_hw_device", "enc"]
    if name.endswith("_qsv") and RENDER_NODE != DEFAULT_NODE:
        # Quick Sync opens the first render node by itself, so on a box whose
        # Intel GPU is another node it would fail its test or encode on the
        # wrong GPU. Named through VA-API. Only when RENDER_NODE is set
        # elsewhere: the default needs no device options.
        return ["-init_hw_device", f"vaapi=qsva:{RENDER_NODE}", "-init_hw_device", "qsv=qs@qsva"]
    return []


def low_power_args(name):
    return ["-low_power", "1"] if name in _low_power else []


def upload_filter(name):
    """Appended after the graph's last format=nv12 (',hwupload' or '')."""
    return ",hwupload" if is_vaapi(name) else ""


# Added to Encode quality's number for hardware H.264 exports, so a number
# means about the same picture whichever encoder makes it (measured with
# hwtest.py --quality 20,24,...). Hardware encoders spend more bits than
# libx264 for the same picture; each offset leans toward picture over size:
# files stay a little bigger than libx264's, never noticeably worse.
#   Quick Sync: 0 (ICQ 20 within ~10% of libx264's size, on a UHD 770).
#   AMD VA-API: +2 (swept on an RX 7900 XT: size matches at +3, but the
#     picture there is ~0.7 dB SSIM behind; +2 is ~1.2x the size, 0.4 dB
#     behind).
#   Intel VA-API: +5 (video ~2.2x libx264 at 20 on a UHD 770; Auto picks
#     Quick Sync on Intel, so only a forced VA-API uses it).
#   NVENC: +8 (2.5-4.5x at 20 on an RTX 4060; the low end of +8 to +13).
# HEVC keeps the number as is: the sweeps were H.264 only.
QUALITY_OFFSET = {"qsv": 0, "vaapi AMD": 2, "vaapi Intel": 5, "nvenc": 8}


def quality_offset(name):
    """Encode quality's offset for this encoder (0 for the CPU and HEVC).
    VA-API on an unknown vendor takes AMD's, the smaller one."""
    if name == CPU_ENCODER or is_hevc(name):
        return 0
    if is_vaapi(name):
        return QUALITY_OFFSET["vaapi Intel" if gpu_vendor() == "Intel" else "vaapi AMD"]
    if is_nvenc(name):
        return QUALITY_OFFSET["nvenc"]
    return QUALITY_OFFSET["qsv"]


def quality_args(name, quality):
    """Quality-based rate control at the quality setting's number plus the
    encoder's offset (quality_offset). VA-API: constant QP (what AMD's
    driver offers; Intel's ICQ isn't there)."""
    quality = min(51, quality + quality_offset(name))
    if name == CPU_ENCODER:
        return ["-crf", str(quality)]
    if is_vaapi(name):
        return ["-rc_mode", "CQP", "-qp", str(quality)]
    if is_nvenc(name):
        # Constant quality (VBR with no bitrate target): NVENC's closest to ICQ/CRF.
        return ["-rc", "vbr", "-cq", str(quality), "-b:v", "0"]
    return ["-global_quality", str(quality)]


def export_args(name, quality, kbps=0):
    """Video codec options for an export. kbps: Make smaller's budget, a
    capped bitrate instead of quality-based."""
    rate = (["-b:v", f"{kbps}k", "-maxrate", f"{kbps}k", "-bufsize", f"{2 * kbps}k"]
            if kbps else quality_args(name, quality))
    if name == CPU_ENCODER:
        return ["-c:v", name, "-preset", CPU_PRESET, *rate, "-pix_fmt", "yuv420p"]
    if is_vaapi(name):
        # No B-frames on VA-API H.264: on AMD (RX 7900 XT, Mesa 25.0.7) the
        # B-frames come out with black blocks along the picture's bottom edge
        # (worst bottom-edge frame 30 dB against the source with B-frames,
        # 46 dB without). AMD's HEVC encoder makes no B-frames either way.
        # Previews have none.
        return ["-c:v", name, *(["-rc_mode", "VBR"] if kbps else []), *rate, *low_power_args(name),
                *(["-tag:v", "hvc1"] if is_hevc(name) else ["-bf", "0"])]
    if is_nvenc(name):
        # High profile for H.264 (NVENC defaults to Main, without the 8x8
        # transform); spatial AQ and a short lookahead, the usual quality adds.
        return ["-c:v", name, "-preset", "p5", "-tune", "hq", *(["-profile:v", "high"] if not is_hevc(name) else []),
                "-spatial-aq", "1", "-rc-lookahead", "20", *(["-rc", "vbr"] if kbps else []), *rate,
                *(["-tag:v", "hvc1"] if is_hevc(name) else [])]
    return ["-c:v", name, "-preset", "medium", *rate, *(["-tag:v", "hvc1"] if is_hevc(name) else [])]


# The GPU vendor whose hardware encoder kind is expected (gpu_vendor):
# under Auto, that kind failing its test is a problem worth showing in red,
# not just "no hardware encoder" (an AMD box failing Quick Sync is normal).
VENDOR_KIND = {"Intel": "qsv", "AMD": "vaapi", "NVIDIA": "nvenc"}


def status(codecs=("h264",), gpu_vendor=None):
    """/admin's Encoding line: {ok, detail, kind}. ok is False when a chosen
    hardware encoder failed, or under Auto when the GPU's own kind did
    (exports still work, on the CPU). Each codec is resolved on its own, as
    exports do (OUTPUT_CODEC=hevc can land on the CPU while H.264 doesn't)."""
    choice = S.get("encoder") if S.get("hardware_acceleration") else CPU
    asked = CHOICE_KIND.get(choice)
    per, tried = {}, {}
    for codec in codecs:
        per[codec] = resolve((codec,), fresh=True, tried=tried)
    kinds = {k for k, _ in per.values()}
    if len(kinds) > 1:
        parts = [f"{KINDS[k]['label']} ({'HEVC' if c == 'hevc' else 'H.264'})" for c, (k, _) in per.items()]
        notes = [n for k, n in per.values() if k == "cpu" and n]
        return {"ok": False, "kind": "mixed", "detail": " · ".join(parts) + (f". {notes[0]}" if notes else "")}
    kind, note = next(iter(per.values()))
    if kind != "cpu":
        label = KINDS[kind]["label"] + (f" ({gpu_vendor})" if kind == "vaapi" and gpu_vendor else "")
        return {"ok": True, "kind": kind, "detail": label}
    if asked and asked != "cpu":
        return {"ok": False, "kind": "cpu", "detail": f"{note}. Exports use the CPU (H.264)."}
    own = VENDOR_KIND.get(gpu_vendor)
    if choice == AUTO and own in tried:
        return {"ok": False, "kind": "cpu",
                "detail": f"{KINDS[own]['label']}: {tried[own]}. Exports use the CPU (H.264)."}
    detail = "CPU (H.264)" + (" · no hardware encoder found" if choice == AUTO else "")
    return {"ok": True, "kind": "cpu", "detail": detail}


def warm():
    """Run the tests once in the background at start, so the first export
    doesn't wait on them."""
    threading.Thread(target=lambda: resolve(("h264", "hevc")), name="encoder-test", daemon=True).start()
