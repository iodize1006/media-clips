"""Encoder choice (encoders.py) and real CPU exports through clipper.encode.
No GPU here: Quick Sync's test fails for real (no /dev/dri), which is
exactly the server-without-Intel case the CPU path exists for.
Run: python3 tools/run_tests.py test_encoders"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from unittest import mock

import clipper as c
import encoders as E
import settings as S

HERE = os.path.dirname(os.path.abspath(__file__))
HAVE_FFMPEG = bool(shutil.which("ffmpeg"))
_real_get = S.get


def with_settings(**over):
    return mock.patch.object(S, "get", side_effect=lambda k: over[k] if k in over else _real_get(k))


def fresh_tests():
    E._tests.clear()
    E._failed.clear()


class Choice(unittest.TestCase):
    def setUp(self):
        fresh_tests()
        self.addCleanup(fresh_tests)

    def test_off_is_cpu(self):
        with with_settings(hardware_acceleration=0, encoder=E.QSV):
            self.assertEqual(E.resolve(), ("cpu", "Hardware acceleration is off"))
            self.assertEqual(E.encoder_for("h264"), "libx264")
            self.assertEqual(E.encoder_for("hevc"), "libx264")      # H.264 only on the CPU

    def test_cpu_picked(self):
        with with_settings(hardware_acceleration=1, encoder=E.CPU):
            self.assertEqual(E.resolve()[0], "cpu")

    def test_auto_without_gpu_falls_to_cpu(self):
        with with_settings(hardware_acceleration=1, encoder=E.AUTO), mock.patch.object(E, "RENDER_NODE", "/nonexistent"):
            self.assertEqual(E.resolve(), ("cpu", "No hardware encoder found"))
            st = E.status()
            self.assertTrue(st["ok"])
            self.assertEqual(st["detail"], "CPU (H.264) · no hardware encoder found")

    def test_forced_qsv_failing_says_why(self):
        with with_settings(hardware_acceleration=1, encoder=E.QSV), mock.patch.object(E, "RENDER_NODE", "/nonexistent"):
            kind, note = E.resolve()
            self.assertEqual(kind, "cpu")
            self.assertIn("Intel Quick Sync", note)
            st = E.status()
            self.assertFalse(st["ok"])
            self.assertIn("Exports use the CPU", st["detail"])

    def test_auto_picks_qsv_when_it_passes(self):
        with with_settings(hardware_acceleration=1, encoder=E.AUTO), \
                mock.patch.object(E, "_run_test", return_value=(True, "")):
            self.assertEqual(E.encoder_for("h264"), "h264_qsv")
            self.assertEqual(E.encoder_for("hevc"), "hevc_qsv")
            self.assertEqual(E.status(("h264", "hevc"))["detail"], "Intel Quick Sync")

    def test_results_remembered_and_fail_marks(self):
        calls = []

        def run(name):
            calls.append(name)
            return name.endswith("_qsv"), ""       # Quick Sync only (an Intel box without VA-API encode)
        with with_settings(hardware_acceleration=1, encoder=E.AUTO), mock.patch.object(E, "_run_test", side_effect=run):
            E.encoder_for("h264")
            E.encoder_for("h264")
            self.assertEqual(calls, ["h264_qsv"])           # tested once
            E.fail("h264_qsv", "MFX session failed")
            self.assertEqual(E.encoder_for("h264"), "libx264")   # failed: the CPU until FAIL_TTL
            self.assertEqual(calls, ["h264_qsv", "h264_nvenc", "h264_vaapi"])
            E.fail("libx264", "x")                          # never marks the CPU
            self.assertNotIn("libx264", E._tests)

    def test_failed_export_holds_against_fresh_tests(self):
        """Opening /admin re-tests, but a real failure keeps the CPU for FAIL_TTL."""
        with with_settings(hardware_acceleration=1, encoder=E.AUTO), \
                mock.patch.object(E, "_run_test", side_effect=lambda n: (n.endswith("_qsv"), "")):
            self.assertEqual(E.encoder_for("h264"), "h264_qsv")
            E.fail("h264_qsv", "Error during encoding")
            self.assertEqual(E.resolve(fresh=True)[0], "cpu")
            with mock.patch.object(E.time, "monotonic", return_value=E.time.monotonic() + E.FAIL_TTL + 1):
                self.assertEqual(E.encoder_for("h264"), "h264_qsv")      # aged out: tested again, passes

    def test_auto_failure_red_on_intel_only(self):
        with with_settings(hardware_acceleration=1, encoder=E.AUTO), \
                mock.patch.object(E, "_run_test", return_value=(False, "test encode failed: MFX")):
            intel = E.status(gpu_vendor="Intel")
            self.assertFalse(intel["ok"])
            self.assertIn("Intel Quick Sync: test encode failed", intel["detail"])
            self.assertIn("VA-API:", E.status(gpu_vendor="AMD")["detail"])   # AMD's own kind is VA-API
        with with_settings(hardware_acceleration=1, encoder=E.AUTO), \
                mock.patch.object(E, "_run_test", side_effect=lambda n: (True, "") if n.endswith("_vaapi") else (False, "x")):
            st = E.status(gpu_vendor="AMD")                            # no Quick Sync on AMD: normal
            self.assertEqual((st["ok"], st["detail"]), (True, "VA-API (AMD)"))

    def test_status_per_codec(self):
        with with_settings(hardware_acceleration=1, encoder=E.AUTO), \
                mock.patch.object(E, "_run_test", side_effect=lambda n: (n == "h264_qsv", "" if n == "h264_qsv" else "no")):
            st = E.status(("hevc", "h264"))
            self.assertFalse(st["ok"])
            self.assertIn("CPU (HEVC)", st["detail"])
            self.assertIn("Intel Quick Sync (H.264)", st["detail"])

    def test_one_test_for_callers_at_once(self):
        import threading
        calls = []

        def slow(name):
            calls.append(name)
            E.time.sleep(0.3)
            return True, ""
        with with_settings(hardware_acceleration=1, encoder=E.AUTO), mock.patch.object(E, "_run_test", side_effect=slow):
            ts = [threading.Thread(target=E.encoder_for, args=("h264",)) for _ in range(4)]
            [t.start() for t in ts]
            [t.join() for t in ts]
        self.assertEqual(calls, ["h264_qsv"])

    def test_args(self):
        a = E.export_args("libx264", 20)
        self.assertEqual(a[:4], ["-c:v", "libx264", "-preset", "veryfast"])
        self.assertIn("-crf", a)
        self.assertNotIn("-global_quality", a)
        self.assertNotIn("-tag:v", a)
        self.assertIn("-global_quality", E.export_args("h264_qsv", 20))
        self.assertEqual(E.export_args("hevc_qsv", 20)[-2:], ["-tag:v", "hvc1"])
        k = E.export_args("libx264", 20, kbps=900)
        self.assertIn("900k", k)
        self.assertNotIn("-crf", k)

    def test_encoder_error_log(self):
        self.assertTrue(c.encoder_error("[h264_qsv @ 0x5] Error initializing an internal MFX session"))
        self.assertTrue(c.encoder_error("Error while opening encoder for output stream #0:0"))
        self.assertFalse(c.encoder_error("[matroska @ 0x1] Invalid timestamps"))
        # Quick Sync and libva chatter on runs that fail for other reasons.
        self.assertFalse(c.encoder_error("[h264_qsv @ 0x5] Warning in encoder initialization: partial acceleration"))
        self.assertFalse(c.encoder_error("libva info: VA-API version 1.20.0"))


class Nvenc(unittest.TestCase):
    """NVIDIA: NVENC encode, NVDEC (CUDA) decode. No GPU here."""

    def setUp(self):
        fresh_tests()
        self.addCleanup(fresh_tests)

    def test_auto_order_and_label(self):
        ok = lambda n: (n.endswith("_nvenc") or n.endswith("_vaapi"), "")
        with with_settings(hardware_acceleration=1, encoder=E.AUTO), mock.patch.object(E, "_run_test", side_effect=ok):
            self.assertEqual(E.encoder_for("h264"), "h264_nvenc")       # before VA-API (iGPU + NVIDIA card)
            st = E.status(gpu_vendor="NVIDIA")
            self.assertEqual(st["detail"], "NVIDIA NVENC")
        with with_settings(hardware_acceleration=1, encoder=E.AUTO), \
                mock.patch.object(E, "_run_test", return_value=(False, "Cannot load libnvidia-encode.so.1")):
            st = E.status(gpu_vendor="NVIDIA")
            self.assertFalse(st["ok"])
            self.assertIn("NVIDIA NVENC: Cannot load", st["detail"])

    def test_needs_nvidia_not_render_node(self):
        with mock.patch.object(E, "listed", return_value={"h264_nvenc"}), \
                mock.patch.object(E, "nvidia_present", return_value=False):
            ok, why = E._run_test("h264_nvenc")
            self.assertFalse(ok)
            self.assertIn("--gpus all", why)
        ran = []
        with mock.patch.object(E, "listed", return_value={"h264_nvenc"}), \
                mock.patch.object(E, "nvidia_present", return_value=True), \
                mock.patch.object(E.os, "access", return_value=False), \
                mock.patch.object(E.subprocess, "run",
                                  side_effect=lambda cmd, **k: ran.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", "")):
            self.assertEqual(E._run_test("h264_nvenc"), (True, ""))
        self.assertNotIn("-init_hw_device", ran[0])
        self.assertIn("-cq", ran[0])

    def test_args(self):
        a = E.export_args("h264_nvenc", 20)
        self.assertEqual(a, ["-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq", "-profile:v", "high",
                             "-spatial-aq", "1", "-rc-lookahead", "20", "-rc", "vbr", "-cq", "28", "-b:v", "0"])   # 20 + NVENC's 8
        h = E.export_args("hevc_nvenc", 20)
        self.assertEqual(h[-2:], ["-tag:v", "hvc1"])
        self.assertNotIn("high", h)
        k = E.export_args("h264_nvenc", 20, kbps=900)
        self.assertIn("900k", k)
        self.assertNotIn("-cq", k)
        self.assertEqual(E.device_args("h264_nvenc"), [])
        self.assertEqual(E.upload_filter("h264_nvenc"), "")
        self.assertEqual(c.preview_codec_args("h264_nvenc", "24/1")[:4], ["-c:v", "h264_nvenc", "-preset", "p2"])

    def test_cuda_decode_when_no_render_node(self):
        it = SimpleItem()
        with mock.patch.object(c, "RENDER_NODE", "/nonexistent"), mock.patch.object(E, "nvidia_present", return_value=True), \
                with_settings(hardware_acceleration=1):
            self.assertEqual(c.hw_decoder(), "cuda")
            self.assertEqual(c.hw_decode_why_not(it), "")
            self.assertEqual(c.hw_input_args(), ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"])
            chain = c.hw_scale(it, 1280, 720)
            self.assertTrue(chain[0].startswith("scale_cuda=w=1280:h=720:format=p010le"), chain)
            self.assertEqual(chain[1:3], ["hwdownload", "format=p010le"])
        with mock.patch.object(c, "RENDER_NODE", "/nonexistent"), mock.patch.object(E, "nvidia_present", return_value=False), \
                with_settings(hardware_acceleration=1):
            self.assertEqual(c.hw_decoder(), "")
            self.assertIn("no NVIDIA GPU", c.hw_decode_why_not(it))

    def test_nvidia_render_node_left_for_cuda(self):
        """nvidia-drm gives the card a render node too; the image has no VA
        driver for it, so decoding goes through CUDA."""
        with mock.patch.object(c.os, "access", return_value=True), \
                mock.patch.object(E, "gpu_vendor", return_value="NVIDIA"), \
                mock.patch.object(E, "nvidia_present", return_value=True):
            self.assertEqual(c.hw_decoder(), "cuda")
        with mock.patch.object(c.os, "access", return_value=True), \
                mock.patch.object(E, "gpu_vendor", return_value="AMD"), \
                mock.patch.object(E, "nvidia_present", return_value=True):
            self.assertEqual(c.hw_decoder(), "vaapi")

    def test_windows_wsl_counts(self):
        real = os.path.exists
        with mock.patch.object(E.os.path, "exists", side_effect=lambda d: d == "/dev/dxg" or (real(d) and d != "/dev/nvidia0")):
            self.assertTrue(E.nvidia_present())

    def test_nvidia_log_lines(self):
        enc = "[h264_nvenc @ 0x5] Cannot load libnvidia-encode.so.1"
        self.assertTrue(c.encoder_error(enc))
        self.assertFalse(c.gpu_error(enc))
        self.assertTrue(c.encoder_error("[h264_nvenc @ 0x5] OpenEncodeSessionEx failed: unsupported device (2)"))
        self.assertTrue(c.gpu_error("[hevc @ 0x2] Failed setup for format cuda: hwaccel initialisation returned error."))


def SimpleItem():
    return c.Item(row_id=None, rating_key="1", sd={}, md={}, kind="movie", show="M", year="2010", top="Movies", ep="",
                  tag_title="M (2010)", duration=600, version={}, part={"streams": []}, src="/x.mkv", dyn="HDR10",
                  fps="24000/1001", transfer="smpte2084", dovi=None, size=(3840, 2160), hdr=True, tm_desc="hable",
                  vcodec=("hevc", "yuv420p10le"), matrix="bt2020nc")


class Vaapi(unittest.TestCase):
    """VA-API (AMD, Intel through iHD). No GPU here: the commands are
    checked for shape, then run for real with the upload swapped for a
    no-op and libx264 standing in, which proves the graph itself holds."""

    def setUp(self):
        fresh_tests()
        self.addCleanup(fresh_tests)

    def test_choice_and_auto_order(self):
        def run(name):
            return (name.endswith("_vaapi"), "" if name.endswith("_vaapi") else "test encode failed: MFX")
        with with_settings(hardware_acceleration=1, encoder=E.AUTO), mock.patch.object(E, "_run_test", side_effect=run):
            self.assertEqual(E.encoder_for("h264"), "h264_vaapi")      # Quick Sync fails, VA-API next
            self.assertEqual(E.encoder_for("hevc"), "hevc_vaapi")
            self.assertEqual(E.status(gpu_vendor="AMD")["detail"], "VA-API (AMD)")
        with with_settings(hardware_acceleration=1, encoder=E.VAAPI), mock.patch.object(E, "_run_test", return_value=(True, "")):
            self.assertEqual(E.encoder_for("h264"), "h264_vaapi")     # picked by hand over a passing Quick Sync

    def test_amd_without_vaapi_is_red_under_auto(self):
        with with_settings(hardware_acceleration=1, encoder=E.AUTO), \
                mock.patch.object(E, "_run_test", return_value=(False, "test encode failed: no profile")):
            st = E.status(gpu_vendor="AMD")
            self.assertFalse(st["ok"])
            self.assertTrue(st["detail"].startswith("VA-API: test encode failed"))

    def test_args(self):
        self.assertEqual(E.device_args("h264_vaapi"),
                         ["-init_hw_device", f"vaapi=enc:{E.RENDER_NODE}", "-filter_hw_device", "enc"])
        self.assertEqual(E.device_args("h264_qsv"), [])          # the default node: nothing to name
        with mock.patch.object(E, "RENDER_NODE", "/dev/dri/renderD129"):
            self.assertEqual(E.device_args("hevc_qsv"), ["-init_hw_device", "vaapi=qsva:/dev/dri/renderD129",
                                                         "-init_hw_device", "qsv=qs@qsva"])
        self.assertEqual(E.upload_filter("hevc_vaapi"), ",hwupload")
        a = E.export_args("h264_vaapi", 20)
        # No B-frames on VA-API H.264 (AMD's come out with black blocks
        # along the bottom edge); HEVC keeps its tag only.
        self.assertEqual(a, ["-c:v", "h264_vaapi", "-rc_mode", "CQP", "-qp", "22", "-bf", "0"])   # no vendor here: AMD's +2
        self.assertIn("hvc1", E.export_args("hevc_vaapi", 20))
        self.assertNotIn("-bf", E.export_args("hevc_vaapi", 20))
        k = E.export_args("h264_vaapi", 20, kbps=900)
        self.assertEqual(k[2:4], ["-rc_mode", "VBR"])
        self.assertIn("900k", k)
        self.assertNotIn("-qp", k)
        self.assertEqual(c.preview_codec_args("h264_vaapi", "24/1")[:6],
                         ["-c:v", "h264_vaapi", "-rc_mode", "CQP", "-qp", "30"])
        cmd = E._test_cmd("h264_vaapi")
        self.assertLess(cmd.index("-init_hw_device"), cmd.index("-i"))
        self.assertIn("format=nv12,hwupload", cmd)

    def test_low_power_retry(self):
        """Newer Intel through VA-API opens only in low-power mode: the test
        tries again with it, and exports then carry -low_power 1."""
        seen = []

        def fake(cmd, **k):
            lp = "-low_power" in cmd
            seen.append(lp)
            return subprocess.CompletedProcess(cmd, 0 if lp else 1, "", "" if lp else "No usable encoding entrypoint")
        with mock.patch.object(E, "listed", return_value={"h264_vaapi"}), \
                mock.patch.object(E.os, "access", return_value=True), \
                mock.patch.object(E.subprocess, "run", side_effect=fake):
            self.assertEqual(E._run_test("h264_vaapi"), (True, ""))
        self.addCleanup(E._low_power.clear)
        self.assertEqual(seen, [False, True])
        self.assertIn("-low_power", E.export_args("h264_vaapi", 20))
        self.assertIn("-low_power", c.preview_codec_args("h264_vaapi", "24/1"))

    def test_vendor_through_by_path_link(self):
        with tempfile.TemporaryDirectory() as d:
            link = os.path.join(d, "pci-0000:03:00.0-render")
            os.symlink("/dev/dri/renderD128", link)
            with mock.patch("builtins.open", mock.mock_open(read_data="0x1002\n")) as m:
                self.assertEqual(E.gpu_vendor(link), "AMD")
            self.assertEqual(m.call_args[0][0], "/sys/class/drm/renderD128/device/vendor")

    def test_encoder_lines_arent_decode_failures(self):
        log = "[h264_vaapi @ 0x1] Failed to end picture encode issue: 24 (internal encoding error)."
        self.assertTrue(c.encoder_error(log))
        self.assertFalse(c.gpu_error(log))
        self.assertTrue(c.gpu_error("[hevc @ 0x2] Failed to end picture decode issue\n" + log))
        self.assertTrue(c.encoder_error("Device creation failed: -22."))


def item_for(src, duration=12):
    fps, transfer, dovi, size, vcodec, matrix, sar = c.video_info(src)
    hdr = transfer in c.HDR_TRANSFERS
    return c.Item(row_id=None, rating_key="1", sd={}, md={}, kind="movie", show="M", year="2010", top="Movies",
                  ep="", tag_title="M (2010)", duration=duration, version={}, part={"streams": []}, src=src,
                  dyn="HDR10" if hdr else "SDR", fps=fps, transfer=transfer, dovi=dovi, size=size, hdr=hdr,
                  tm_desc="hable" if hdr else "none", vcodec=vcodec, sar=sar, matrix=matrix)


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "stream=codec_type,codec_name,width,height,pix_fmt,color_transfer:format=bit_rate,duration",
                          "-of", "json", path], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg missing")
class CpuExports(unittest.TestCase):
    """Real exports with Hardware acceleration off: the server-without-a-GPU case."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = cls.tmp.name
        cls.sdr = os.path.join(t, "sdr.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=24000/1001:d=12",
                        "-f", "lavfi", "-i", "sine=d=12", "-c:v", "libx264", "-preset", "ultrafast",
                        "-c:a", "aac", cls.sdr], check=True)
        cls.hdr = os.path.join(t, "hdr.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=24:d=12",
                        "-f", "lavfi", "-i", "sine=d=12", "-pix_fmt", "yuv420p10le", "-c:v", "libx265",
                        "-preset", "ultrafast", "-x265-params",
                        "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:log-level=error",
                        "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
                        "-c:a", "aac", cls.hdr], check=True)
        # A VobSub track: the image-subtitle overlay path (PGS takes the same graph).
        sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
        import vobsub_make as M
        srt = os.path.join(t, "s.srt")
        with open(srt, "w") as f:
            f.write("1\n00:00:01,000 --> 00:00:11,000\nBurned in on the CPU.\n")
        idx = os.path.join(t, "s.idx")
        with open(srt) as f:
            M.make_idx_sub(M.P.parse_srt(f.read()), idx)
        cls.vob = os.path.join(t, "vob.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=720x480:r=24:d=12",
                        "-f", "lavfi", "-i", "sine=d=12", "-i", idx, "-map", "0:v", "-map", "1:a", "-map", "2:s",
                        "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-c:s", "copy", cls.vob], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        fresh_tests()
        self.addCleanup(fresh_tests)
        for p in (with_settings(hardware_acceleration=0), mock.patch.object(c, "PREVIEW_ENCODER", "")):
            p.start()
            self.addCleanup(p.stop)

    def plan(self, it, name, *, height=720, image_sub=False, kbps=0, encoder=None, start=2, end=8):
        return c.Plan(item=it, start=start, end=end, dest="share", encoder=encoder or E.encoder_for("h264"),
                      quality=20, a_idx=0, a_desc="", sub={"id": 1} if image_sub else None,
                      sub_pos=0 if image_sub else None, sub_codec="dvd_subtitle" if image_sub else "",
                      image_sub=image_sub, sub_desc="", saved=datetime.now().astimezone(),
                      target=os.path.join(self.tmp.name, "out", name), staging=os.path.join(self.tmp.name, "stg"),
                      comment="", height=height, kbps=kbps)

    def video(self, path):
        return next(s for s in probe(path)["streams"] if s["codec_type"] == "video")

    def _vaapi_cmd_runs(self, p, preview=None, hw=False):
        """Build for VA-API, check its shape, then run it with the upload a
        no-op, no device and libx264: the rest of the graph is real."""
        out = os.path.join(self.tmp.name, f"va-{len(os.listdir(self.tmp.name))}.mp4")
        cmd, _ = c.build_cmd(p, self.tmp.name, out, audio_af="anull", preview=preview, hw=hw)
        text = " ".join(cmd)
        self.assertIn("-init_hw_device vaapi=enc:", text)
        self.assertLess(cmd.index("-init_hw_device"), cmd.index("-i"))
        self.assertIn("format=nv12,hwupload", text)
        self.assertEqual(text.count("hwupload"), 1)
        enc = preview or p.encoder
        self.assertEqual(cmd[cmd.index("-c:v") + 1], enc)
        i = cmd.index("-init_hw_device")
        del cmd[i:i + 4]
        cmd = [x.replace(",hwupload", "") for x in cmd]
        j = cmd.index("-c:v")
        end = cmd.index("-c:a") if "-c:a" in cmd else cmd.index("-an")
        cmd[j:end] = ["-c:v", "libx264", "-preset", "ultrafast"]
        r = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr[-600:])
        self.assertEqual(self.video(out)["codec_name"], "h264")

    def test_vaapi_graphs(self):
        from attribution import fixed
        sdr, hdr, vob = item_for(self.sdr), item_for(self.hdr), item_for(self.vob)
        self._vaapi_cmd_runs(self.plan(sdr, "a.mp4", encoder="h264_vaapi"))                       # plain -vf
        self._vaapi_cmd_runs(self.plan(hdr, "b.mp4", encoder="hevc_vaapi"))                       # tone-map
        self._vaapi_cmd_runs(self.plan(vob, "c.mp4", encoder="h264_vaapi", height=480, image_sub=True))  # overlay
        p = self.plan(sdr, "d.mp4", encoder="h264_vaapi")
        p.attrib = fixed(p.item)                                                                  # label overlay
        self._vaapi_cmd_runs(p)
        self._vaapi_cmd_runs(self.plan(sdr, "e.mp4", height=c.PREVIEW_HEIGHT), preview="h264_vaapi")
        self.assertIn("hvc1", " ".join(c.build_cmd(self.plan(hdr, "f.mp4", encoder="hevc_vaapi"),
                                                   self.tmp.name, "/dev/null", audio_af="anull")[0]))

    def test_plan_picks_cpu(self):
        self.assertEqual(self.plan(item_for(self.sdr), "x.mp4").encoder, "libx264")

    def test_sdr_export(self):
        final, _ = c.encode(self.plan(item_for(self.sdr), "sdr.mp4"))
        v = self.video(final)
        self.assertEqual((v["codec_name"], v["width"], v["height"], v["pix_fmt"]), ("h264", 1280, 720, "yuv420p"))
        self.assertAlmostEqual(float(probe(final)["format"]["duration"]), 6, delta=0.2)

    def test_hdr_export_tone_mapped(self):
        final, _ = c.encode(self.plan(item_for(self.hdr), "hdr.mp4"))
        v = self.video(final)
        self.assertEqual((v["codec_name"], v["height"], v["pix_fmt"], v.get("color_transfer")),
                         ("h264", 720, "yuv420p", "bt709"))

    def test_image_subs_burned(self):
        it = item_for(self.vob)
        with_sub = c.encode(self.plan(it, "vob.mp4", height=480, image_sub=True))[0]
        plain = c.encode(self.plan(it, "vob-plain.mp4", height=480))[0]
        self.assertEqual(self.video(with_sub)["codec_name"], "h264")
        # The text is drawn: the frames differ where the subtitle sits.
        grab = lambda f: subprocess.run(["ffmpeg", "-v", "error", "-ss", "2", "-i", f, "-frames:v", "1",
                                         "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True).stdout
        self.assertNotEqual(grab(with_sub), grab(plain))

    def test_make_smaller_budget(self):
        final, _ = c.encode(self.plan(item_for(self.sdr), "small.mp4", kbps=600))
        kbps = int(probe(final)["format"]["bit_rate"]) / 1000
        self.assertLess(kbps, 600 + 192 + 120)      # video budget + audio + container slack

    def test_hardware_encoder_failing_retries_on_cpu(self):
        """A plan made for Quick Sync on a machine where it can't open: the
        export still lands, on libx264, and later exports skip Quick Sync."""
        p = self.plan(item_for(self.sdr), "retry.mp4", encoder="h264_qsv")
        with self.assertLogs("uvicorn.error", "INFO") as logs:
            final, _ = c.encode(p)
        self.assertEqual(self.video(final)["codec_name"], "h264")
        self.assertEqual(p.encoder, "libx264")
        text = "\n".join(logs.output)
        self.assertIn("retrying with libx264", text)
        self.assertIn("encoded with libx264", text)
        self.assertIn("h264_qsv", E._failed)             # the CPU run worked: Quick Sync was the cause

    def test_other_failures_not_retried_on_cpu(self):
        """A failure that isn't the encoder's (here a missing source) isn't
        run a third time on the CPU, and doesn't mark Quick Sync failed."""
        p = self.plan(item_for(self.sdr), "gone.mp4", encoder="h264_qsv")
        p.item.src = os.path.join(self.tmp.name, "missing.mkv")
        with mock.patch.object(c, "check_audio"), self.assertRaises(c.ClipError):
            c.encode(p)
        self.assertEqual(p.encoder, "h264_qsv")
        self.assertNotIn("h264_qsv", E._failed)

    def test_preview_uses_cpu_directly(self):
        calls = []
        real = c.build_cmd

        def spy(*a, **k):
            calls.append(k.get("preview"))
            return real(*a, **k)
        out = os.path.join(self.tmp.name, "pv.mp4")
        with mock.patch.object(c, "build_cmd", side_effect=spy):
            c.render_preview(self.plan(item_for(self.sdr), "pv.mp4", height=c.PREVIEW_HEIGHT), out)
        self.assertEqual(calls, ["libx264"])           # no Quick Sync attempt first
        self.assertEqual(self.video(out)["height"], 360)



class CudaCache(unittest.TestCase):
    """The CUDA cache folder: as UID 1000 with HOME=/ the driver can't keep
    its compiled CUDA kernels by itself, and every NVIDIA preview pays ~2.7 s."""

    def run_it(self, env, config_dir):
        with mock.patch.dict(os.environ, env), mock.patch.object(E.S, "CONFIG_DIR", config_dir):
            if "CUDA_CACHE_PATH" not in env:
                del os.environ["CUDA_CACHE_PATH"]       # set at import; restored on exit
            E._cuda_cache()
            return os.environ.get("CUDA_CACHE_PATH")

    def test_config_dir_when_there(self):
        with tempfile.TemporaryDirectory() as d:
            got = self.run_it({}, d)
            self.assertEqual(got, os.path.join(d, "cuda-cache"))
            self.assertTrue(os.path.isdir(got))

    def test_tmp_without_config(self):
        self.assertEqual(self.run_it({}, "/nonexistent-config"), "/tmp/cuda-cache")

    def test_env_wins(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.run_it({"CUDA_CACHE_PATH": "/x/own"}, d), "/x/own")


class QualityOffset(unittest.TestCase):
    """Encode quality's per-encoder offset: H.264 exports only."""

    def q(self, args, key):
        return int(args[args.index(key) + 1])

    def test_offsets(self):
        self.assertEqual(self.q(E.export_args("libx264", 20), "-crf"), 20)
        self.assertEqual(self.q(E.export_args("h264_qsv", 20), "-global_quality"), 20)
        self.assertEqual(self.q(E.export_args("h264_nvenc", 20), "-cq"), 28)
        with mock.patch.object(E, "gpu_vendor", return_value="AMD"):
            self.assertEqual(self.q(E.export_args("h264_vaapi", 20), "-qp"), 22)
        with mock.patch.object(E, "gpu_vendor", return_value="Intel"):
            self.assertEqual(self.q(E.export_args("h264_vaapi", 20), "-qp"), 25)
        with mock.patch.object(E, "gpu_vendor", return_value=None):
            self.assertEqual(self.q(E.export_args("h264_vaapi", 20), "-qp"), 22)

    def test_hevc_and_cap(self):
        self.assertEqual(self.q(E.export_args("hevc_nvenc", 20), "-cq"), 20)
        self.assertEqual(self.q(E.export_args("hevc_vaapi", 20), "-qp"), 20)
        self.assertEqual(self.q(E.export_args("h264_nvenc", 48), "-cq"), 51)

    def test_make_smaller_and_previews_untouched(self):
        k = E.export_args("h264_nvenc", 20, kbps=900)
        self.assertNotIn("-cq", k)
        self.assertEqual(c.preview_codec_args("h264_vaapi", "24/1")[:6],
                         ["-c:v", "h264_vaapi", "-rc_mode", "CQP", "-qp", "30"])

if __name__ == "__main__":
    unittest.main()
