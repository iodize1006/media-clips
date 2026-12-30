"""Routes: health checks and hardware acceleration."""
import os
import re
import shutil
import subprocess
import tempfile
import threading
from fastapi.responses import JSONResponse
from pydantic import BaseModel
import auth as AU
import clipper as c
import encoders as E
import index_db as IX
import servers as MS
import settings as S
from fastapi import APIRouter
from web import common as CM


router = APIRouter()


# ---------- health ----------

def _run_check(fn):
    try:
        return {"ok": True, "detail": fn()}
    except Exception as e:
        return {"ok": False, "detail": f"{type(e).__name__}: {e}"}


def _ffmpeg():
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg not on PATH")
    if E.CPU_ENCODER not in E.listed():
        raise RuntimeError(f"{E.CPU_ENCODER} missing: exports can't fall back to the CPU")
    hw = sorted(e for k in E.ORDER for e in (E.KINDS[k]["h264"], E.KINDS[k]["hevc"]) if e in E.listed())
    return ", ".join([E.CPU_ENCODER, *hw]) + " present"


def _render_node():
    """Only a GPU server needs it: without one, decoding and exports run on
    the CPU, so a missing node isn't a failure. One that's there but can't
    be opened is (a missing render group)."""
    if not os.path.exists(CM.RENDER_NODE):
        if E.nvidia_present():
            return f"no {CM.RENDER_NODE}; NVIDIA GPU present (NVDEC / NVENC)"
        return f"no {CM.RENDER_NODE}: decoding and encoding on the CPU"
    if not os.access(CM.RENDER_NODE, os.R_OK | os.W_OK):
        raise RuntimeError(f"no read/write on {CM.RENDER_NODE} (is the host's render group added?)")
    return f"{CM.RENDER_NODE} read/write"


def _media():
    bad = c.unmounted_folders()
    if bad:
        raise RuntimeError(", ".join(f"{title} · {folder}: {why}" for title, folder, why in bad))
    out = []
    for root in c.media_roots():
        root = root.rstrip("/")
        n = len(os.listdir(root))   # raises if missing or unreadable
        if os.access(root, os.W_OK):
            raise RuntimeError(f"{root} is writable. Mount it :ro")
        out.append(f"{root} ({n} entries, read-only)")
    if not out:
        raise RuntimeError("no movie or show library folders on the media server")
    return "; ".join(out)


def _owner_name(uid):
    return "root" if uid == 0 else f"UID {uid}"


def _whose_token():
    """Where the owner's ID is found: said outright when plex.tv answers.
    For the log only."""
    try:
        return f"PLEX_TOKEN belongs to account {MS.token_account()}: if that token is the server owner's, that's the number."
    except (OSError, ValueError):
        return "With PLEX_TOKEN set to the owner's token, this line gives the number. It couldn't be read from plex.tv this time."


def start_problems():
    """What stops the app at start: no owner set (or not a number), /config
    or /share missing or not writable, or /clips mounted but not writable
    (no /clips at all: the vault is off, c.vault_on). Docker creates a
    missing bind-mounted folder owned by root, and the app never runs as
    root, so it couldn't write there.

    Each problem is (key, text): the key picks the fixed short line the
    "can't start" page shows (web/setupmode.py); the text names the fix,
    with the values, and goes to the log only."""
    out = []
    if not c.OWNER_PLEX_ID:
        out.append(("owner_unset", f"OWNER_PLEX_ID isn't set. Set it to the server owner's Plex account ID in media-clips.env. {_whose_token()}"))
    elif not re.fullmatch(r"\d{1,12}", c.OWNER_PLEX_ID):
        out.append(("owner_not_number", f"OWNER_PLEX_ID must be a number (the server owner's Plex account ID); "
                    f"it's {c.OWNER_PLEX_ID!r}. {_whose_token()}"))
    uid, gid = os.getuid(), os.getgid()
    for name, path in (("config", S.CONFIG_DIR), ("share", c.SHARE), ("clips", c.CLIPS)):
        if path == c.CLIPS and not os.path.isdir(path):
            continue                    # optional: no vault
        if not os.path.isdir(path):
            out.append((f"{name}_missing", f"{path} is missing. Mount a folder there (see compose.example.yml)."))
        elif not os.access(path, os.W_OK):
            out.append((f"{name}_not_writable",
                        f"{path} isn't writable by UID {uid} (owned by {_owner_name(os.stat(path).st_uid)}). "
                        f"Create the folder before the first start, or run: sudo chown {uid}:{gid} "
                        f"<the folder mounted at {path}> (or it's mounted read-only)"))
    return out


def _writable(path):
    def check():
        if not os.path.isdir(path):
            raise RuntimeError(f"{path} missing")
        if not os.access(path, os.W_OK):
            raise RuntimeError(f"{path} not writable as UID {os.getuid()}")
        return f"{path} writable"
    return check


def _tautulli():
    e = c.tautulli_check()      # reachable, key accepted, OWNER_PLEX_ID one of its users
    if e:
        raise e
    if not MS.tracker():
        return "not set up: History comes from Plex"
    return f"Tautulli {MS.tracker_version()}"


def _plex():
    # /identity answers without a token; a token check comes with the real calls.
    return f"Plex {MS.plex.version()} at {MS.CFG.PLEX_URL}"


@router.get("/api/health")
def health():
    checks = {
        "ffmpeg": _run_check(_ffmpeg),
        "render_node": _run_check(_render_node),
        "media": _run_check(_media),
        "clips": _run_check(_writable(c.CLIPS) if c.vault_on() else (lambda: "not mounted: vault off")),
        "share": _run_check(_writable("/share")),
        "settings": _run_check(S.writable),
        "auth": _run_check(AU.check),
        "dialogue_index": _run_check(IX.describe),
        "tautulli": _run_check(_tautulli),
        "plex": _run_check(_plex),
    }
    ok = all(ch["ok"] for ch in checks.values())
    return JSONResponse({"ok": ok, "uid": os.getuid(), "checks": checks},
                        status_code=200 if ok else 503)


# ---------- hardware acceleration (/admin → Server settings) ----------
# One toggle (hardware_acceleration) for decoding and encoding: a check line
# for each, and switching on runs a one-second test decode first; a failure
# switches it back off with the reason. The encoder itself is encoders.py's
# pick (the Encoder setting under the switch; the CPU when off).

_hw_error = None                   # the last failed switch-on, until switched on again or off


def _gpu_first_run():
    """Hardware acceleration ships On; a server with no GPU at all, that
    never set it, gets it Off instead of On with a red "No GPU found".
    Checked once per install, on the first start: later starts never change
    it (a GPU missing after a restart keeps the red line, and a value set by
    hand stays)."""
    try:
        if not S.first_time("gpu_first_run_checked"):
            return
        if S.stored("hardware_acceleration") or os.path.exists(c.RENDER_NODE) or E.nvidia_present():
            return
        S.update({"hardware_acceleration": 0})
        CM.log.info("hardware acceleration: no GPU found on first start; set to Off")
    except Exception as e:
        CM.log.warning("hardware acceleration: first-start check: %s", e)


def _hw_view():
    node = c.RENDER_NODE
    exists = os.path.exists(node)
    vendor = E.gpu_vendor(node) if exists else None
    if c.hw_decoder() == "vaapi":
        dec = {"ok": True, "detail": f"VA-API ({vendor})" if vendor else "VA-API", "node": node}
    elif E.nvidia_present():
        # NVIDIA through the container toolkit: no render node needed (NVDEC).
        # Its own render node, if passed too, isn't used (no VA driver for it).
        vendor = "NVIDIA"
        dec = {"ok": True, "detail": "NVDEC (NVIDIA)",
               "node": "/dev/dxg" if os.path.exists("/dev/dxg") else "/dev/nvidia0"}
    elif exists:
        dec = {"ok": False, "detail": f"No read/write on {node} (add the container to the render group)", "node": node}
    else:
        dec = {"ok": False, "detail": f"No GPU found: {node} isn't passed through to the container", "node": node}
    enc = E.status(tuple(dict.fromkeys((c.OUTPUT_CODEC, c.SHARE_CODEC))), gpu_vendor=vendor)
    return {"on": bool(S.get("hardware_acceleration")), "decode": dec, "encode": enc, "error": _hw_error}


def _hw_test():
    """A one-second test decode on the GPU. Raises with the reason."""
    if not c.hw_decoder():
        raise RuntimeError(_hw_view()["decode"]["detail"])
    with tempfile.TemporaryDirectory(prefix="hwtest-") as d:
        src = os.path.join(d, "t.mp4")
        made = False
        for codec in ("libx264", "mpeg2video"):
            r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24",
                                "-t", "1", "-c:v", codec, "-pix_fmt", "yuv420p", src], capture_output=True, timeout=30)
            if r.returncode == 0:
                made = True
                break
        if not made:
            raise RuntimeError("couldn't make a test file to decode")
        # Through the GPU scale and download too, as every real run does: a
        # missing scale_cuda would otherwise pass here and fail every file.
        scale = "scale_cuda" if c.hw_decoder() == "cuda" else "scale_vaapi"
        r = subprocess.run(["ffmpeg", "-v", "error", *c.hw_input_args(), "-i", src,
                            "-vf", f"{scale}=w=320:h=180:format=nv12,hwdownload,format=nv12", "-f", "null", "-"],
                           capture_output=True, text=True, errors="replace", timeout=30)
        if r.returncode != 0 or c.gpu_error(r.stderr):
            last = (r.stderr or "").strip().splitlines()[-1:] or [f"ffmpeg exit {r.returncode}"]
            raise RuntimeError(f"Test decode failed: {last[0][:200]}")


class HwSwitch(BaseModel):
    on: bool


@router.get("/api/admin/hardware")
def admin_hardware():
    return _hw_view()


_hw_lock = threading.Lock()


@router.put("/api/admin/hardware")
def admin_hardware_set(req: HwSwitch):
    """One switch at a time (two tabs: an Off during the test must not be
    undone by the test finishing)."""
    with _hw_lock:
        return _hw_set(req.on)


def _hw_set(on):
    global _hw_error
    if on:
        try:
            _hw_test()
            _hw_error = None
            S.update({"hardware_acceleration": 1})
        except Exception as e:
            _hw_error = str(e) if isinstance(e, RuntimeError) else f"{type(e).__name__}: {e}"
            S.update({"hardware_acceleration": 0})
            CM.log.warning("admin: hardware acceleration test failed: %s", _hw_error)
    else:
        _hw_error = None
        S.update({"hardware_acceleration": 0})
    return _hw_view()
