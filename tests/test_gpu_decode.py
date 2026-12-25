"""GPU decode (clipper.hw_decode_why_not, hw_scale, build_cmd hw=True) and
the CPU fallback when the GPU won't run. There's no GPU here, so the
fallback tests point RENDER_NODE at /dev/null: the GPU attempt fails for
real and the CPU run must still deliver.
Run: python3 tools/run_tests.py test_gpu_decode"""
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from datetime import datetime
from unittest import mock

import clipper as c

HAVE_FFMPEG = bool(shutil.which("ffmpeg"))


def item(**kw):
    base = dict(row_id=None, rating_key="1", sd={}, md={}, kind="movie", show="M", year="2010", top="Movies", ep="",
                tag_title="M (2010)", duration=600, version={}, part={"streams": []}, src="/x.mkv", dyn="SDR",
                fps="24000/1001", transfer="bt709", dovi=None, size=(3840, 2160), hdr=False, tm_desc="none",
                vcodec=("hevc", "yuv420p10le"))
    base.update(kw)
    return c.Item(**base)


def plan(it, height=720, image_sub=False, sub_pos=None):
    return c.Plan(item=it, start=10, end=20, dest="share", encoder="h264_qsv", quality=20, a_idx=0, a_desc="",
                  sub={"id": 5} if image_sub else None, sub_pos=sub_pos, sub_codec="pgs" if image_sub else "",
                  image_sub=image_sub, sub_desc="", saved=datetime.now().astimezone(),
                  target="/share/x.mp4", staging="/share/.staging", comment="", height=height)


class WhichFiles(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(c, "RENDER_NODE", "/dev/null")
        p.start()
        self.addCleanup(p.stop)

    def test_supported(self):
        for v in [("hevc", "yuv420p10le"), ("hevc", "yuv420p"), ("h264", "yuv420p"), ("av1", "yuv420p10le"),
                  ("vp9", "yuv420p"), ("mpeg2video", "yuv420p"), ("vc1", "yuv420p")]:
            self.assertEqual(c.hw_decode_why_not(item(vcodec=v)), "", v)

    def test_not_supported(self):
        self.assertIn("yuv420p10le", c.hw_decode_why_not(item(vcodec=("h264", "yuv420p10le"))))   # Hi10P
        self.assertIn("yuv422p10le", c.hw_decode_why_not(item(vcodec=("hevc", "yuv422p10le"))))
        self.assertIn("mpeg4", c.hw_decode_why_not(item(vcodec=("mpeg4", "yuv420p"))))
        self.assertIn("size", c.hw_decode_why_not(item(size=(0, 0))))
        self.assertIn("earlier", c.hw_decode_why_not(item(hw_failed=True)))

    def test_setting_off(self):
        real = c.S.get
        with mock.patch.object(c.S, "get", side_effect=lambda k: 0 if k == "hardware_acceleration" else real(k)):
            self.assertIn("CPU", c.hw_decode_why_not(item()))

    def test_no_render_node(self):
        with mock.patch.object(c, "RENDER_NODE", "/nonexistent/renderD128"):
            self.assertIn("no access", c.hw_decode_why_not(item()))


class GpuErrors(unittest.TestCase):
    def test_patterns(self):
        self.assertTrue(c.gpu_error("[h264 @ 0x1] Failed to initialise VAAPI connection: -1 (unknown libva error)."))
        self.assertTrue(c.gpu_error("Impossible to convert between the formats supported by the filter 'Parsed_null_0'"))
        self.assertTrue(c.gpu_error("[AVHWDeviceContext @ 0x2] No VA display found for device /dev/dri/renderD128."))
        self.assertFalse(c.gpu_error("[h264_qsv @ 0x3] Error initializing an internal MFX session: unsupported (-3)"))
        self.assertFalse(c.gpu_error("[Parsed_subtitles_2 @ 0x4] Unable to open sub.ass"))
        self.assertFalse(c.gpu_error(""))

    def test_output_errors(self):
        self.assertTrue(c.output_error("[out#0/mp4 @ 0x5] Error opening output /out/x.mp4: Permission denied"))
        self.assertTrue(c.output_error("av_interleaved_write_frame(): No space left on device"))
        self.assertFalse(c.output_error("[h264_nvenc @ 0x1] OpenEncodeSessionEx failed: out of memory (10)"))
        self.assertFalse(c.output_error("[AVHWDeviceContext @ 0x2] cu->cuInit(0) failed"))
        self.assertFalse(c.output_error("Error opening output file /tmp/p.mp4.\n"
                                        "Error opening output files: Generic error in an external library"))
        self.assertFalse(c.output_error(""))


class Commands(unittest.TestCase):
    def cmd(self, p, **kw):
        cmd, _ = c.build_cmd(p, tempfile.gettempdir(), "/tmp/o.mp4", **kw)
        return cmd, " ".join(cmd)

    # Guards against memory kills: no other test fails if one of these three
    # safeguards is lost.
    def test_cpu_hdr_shrinks_before_the_tonemap(self):
        """Tone-mapping HDR on the CPU at full 4K is ~3x slower and sets the
        memory peak. The shrink comes before zscale."""
        _, s = self.cmd(plan(item(hdr=True, transfer="smpte2084")))
        self.assertIn("zscale=t=linear", s)
        self.assertLess(s.index("scale=1280:720"), s.index("zscale=t=linear"), s)

    def test_hdr_image_subs_shrink_before_the_tonemap(self):
        """At full size, a 4K HDR export with PGS subtitles holds ~6.8 GB,
        enough for a container's memory limit to kill it. The video shrinks
        before the tone-map on that path too."""
        _, s = self.cmd(plan(item(hdr=True, transfer="smpte2084"), image_sub=True, sub_pos=0))
        g = s.split("-filter_complex ")[1]
        self.assertIn("zscale=t=linear", g)
        self.assertLess(g.index("scale=1280:720"), g.index("zscale=t=linear"), g)

    def test_dolby_vision_7_drops_the_enhancement_layer(self):
        """Dolby Vision profile 7's 1080p enhancement layer can reach the 4K
        graph after a seek, and ffmpeg then grows until it is OOM-killed (at
        54 GB on a 4K film). Its NAL units are dropped before decoding."""
        bsf = "filter_units=remove_types=62|63"
        cmd, _ = self.cmd(plan(item(hdr=True, transfer="smpte2084", dovi={"dv_profile": 7})))
        self.assertIn(bsf, cmd)
        i = cmd.index(bsf)
        self.assertEqual(cmd[i - 1], "-bsf:v")
        self.assertLess(i, cmd.index("-i"))
        for prof in (8, 5):
            cmd, _ = self.cmd(plan(item(hdr=True, transfer="smpte2084", dovi={"dv_profile": prof})))
            self.assertNotIn(bsf, cmd, prof)

    def test_sdr_export_scales_on_gpu(self):
        cmd, s = self.cmd(plan(item(vcodec=("h264", "yuv420p"), size=(1920, 1080), matrix="bt709")), hw=True)
        self.assertLess(cmd.index("-hwaccel"), cmd.index("-i"))
        self.assertIn("-hwaccel vaapi -hwaccel_device", s)
        self.assertIn("scale_vaapi=w=1280:h=720:format=nv12,hwdownload,format=nv12", s)
        self.assertNotIn("setparams", s)
        self.assertNotIn("zscale", s)

    def test_untagged_sdr_is_tagged_before_the_gpu_scale(self):
        """Left untagged, a Blu-ray remux comes out green on GPU decode."""
        _, s = self.cmd(plan(item(vcodec=("h264", "yuv420p"), size=(1920, 1080))), hw=True)
        self.assertIn("-vf setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709,"
                      "scale_vaapi=w=1280:h=720:format=nv12,hwdownload", s)
        _, s = self.cmd(plan(item(vcodec=("mpeg2video", "yuv420p"), size=(720, 480)), height=480), hw=True)
        self.assertIn("setparams=range=tv:colorspace=smpte170m:color_primaries=smpte170m:color_trc=smpte170m,"
                      "scale_vaapi", s)

    def test_tagged_and_hdr_files_keep_their_tags(self):
        _, s = self.cmd(plan(item(vcodec=("h264", "yuv420p"), size=(1920, 1080), matrix="bt709")), hw=True)
        self.assertNotIn("setparams", s)
        _, s = self.cmd(plan(item(hdr=True, transfer="smpte2084")), hw=True)
        self.assertNotIn("colorspace=bt709", s)
        _, s = self.cmd(plan(item(vcodec=("h264", "yuv420p"), size=(1920, 1080))))   # CPU decode: unchanged
        self.assertNotIn("setparams", s)

    def test_hdr_export_keeps_cpu_tonemap(self):
        _, s = self.cmd(plan(item(hdr=True, transfer="smpte2084")), hw=True)
        self.assertIn("scale_vaapi=w=1280:h=720:format=p010,hwdownload,format=p010le,"
                      "setparams=range=tv:color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc,"
                      + c.TONEMAP, s)

    def test_scope_film_keeps_its_shape(self):
        _, s = self.cmd(plan(item(size=(3840, 1600))), hw=True)
        self.assertIn("scale_vaapi=w=1280:h=532:", s)

    def test_image_subs_download_before_select(self):
        _, s = self.cmd(plan(item(hdr=True, transfer="arib-std-b67"), image_sub=True, sub_pos=0), hw=True)
        g = s.split("-filter_complex ")[1]
        self.assertTrue(g.startswith("[0:V:0]scale_vaapi=w=1280:h=720:format=p010,hwdownload"), g)
        self.assertIn("color_trc=arib-std-b67", g)
        self.assertIn("[0:s:0]scale=1280:720", g)        # the canvas shrinks with the video, as on the CPU

    def test_no_cpu_scale_after_gpu_scale(self):
        # The GPU already shrank to the output size; a CPU scale after it
        # turns AMD's SD frames green (seen on a DVD rip).
        _, s = self.cmd(plan(item(vcodec=("hevc", "yuv420p"), size=(720, 576), matrix="smpte170m", sar=16 / 15),
                             height=720), hw=True)
        self.assertIn("scale_vaapi=w=768:h=576:format=nv12,hwdownload,format=nv12,setpts=PTS-STARTPTS,setsar=1,fps=", s)
        self.assertNotIn("scale=768:576", s)
        _, s = self.cmd(plan(item()), hw=True)
        self.assertNotIn("scale='min(iw", s)

    def test_preview_size(self):
        _, s = self.cmd(plan(item(), height=c.PREVIEW_HEIGHT), hw=True, preview="h264_qsv")
        self.assertIn("scale_vaapi=w=640:h=360:", s)

    def test_cpu_unchanged(self):
        _, s = self.cmd(plan(item(hdr=True, transfer="smpte2084")))
        self.assertNotIn("hwaccel", s)
        self.assertIn("scale=1280:720,setsar=1", s)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg missing")
class Fallback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.src = os.path.join(cls.tmp.name, "v.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=24:d=30",
                        "-f", "lavfi", "-i", "sine=f=440:d=30", "-map", "0", "-map", "1",
                        "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", cls.src], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        fps, transfer, dovi, size, vcodec, matrix, sar = c.video_info(self.src)
        self.item = item(src=self.src, fps=fps, transfer=transfer, size=size, vcodec=vcodec)
        for p in (mock.patch.object(c, "RENDER_NODE", "/dev/null"),       # "accessible", but no GPU behind it
                  mock.patch.object(c, "PREVIEW_ENCODER", "libx264")):
            p.start()
            self.addCleanup(p.stop)

    def test_preview_falls_back_and_remembers(self):
        self.assertEqual(c.hw_decode_why_not(self.item), "")
        out = os.path.join(self.tmp.name, "p.mp4")
        with self.assertLogs("uvicorn.error", "INFO") as logs:
            c.render_preview(plan(self.item, height=c.PREVIEW_HEIGHT), out)
        self.assertTrue(os.path.getsize(out) > 0)
        self.assertTrue(self.item.hw_failed)       # /dev/null: a real VA-API error
        text = "\n".join(logs.output)
        self.assertIn("GPU run failed", text)
        self.assertIn("video decode: CPU, preview", text)

    def test_export_falls_back(self):
        p = plan(self.item, height=720)
        p.encoder = "libx264"     # no Quick Sync here either
        p.staging = os.path.join(self.tmp.name, "staging")
        p.target = os.path.join(self.tmp.name, "out", "x.mp4")
        with mock.patch.object(c, "build_cmd", side_effect=lambda *a, **k: _x264(c._real_build_cmd(*a, **k))):
            with self.assertLogs("uvicorn.error", "INFO") as logs:
                final, _ = c.encode(p)
        self.assertTrue(os.path.getsize(final) > 0)
        self.assertTrue(self.item.hw_failed)
        self.assertIn("video decode: CPU, export", "\n".join(logs.output))

    def _crash_on_gpu(self, *a, **k):
        """The GPU run segfaults (exit -11); the CPU run is real."""
        if k.get("hw"):
            return ["sh", "-c", "kill -SEGV $$"], None
        return _x264(c._real_build_cmd(*a, **k))

    def test_export_crash_retries_on_cpu(self):
        p = plan(self.item, height=720)
        p.encoder = "libx264"
        p.staging = os.path.join(self.tmp.name, "staging-crash")
        p.target = os.path.join(self.tmp.name, "out", "crash.mp4")
        with mock.patch.object(c, "build_cmd", side_effect=self._crash_on_gpu):
            with self.assertLogs("uvicorn.error", "INFO") as logs:
                final, _ = c.encode(p)
        self.assertTrue(os.path.getsize(final) > 0)
        self.assertTrue(self.item.hw_failed)
        text = "\n".join(logs.output)
        self.assertIn("exit -11", text)
        self.assertIn("video decode: CPU, export", text)

    def test_preview_crash_retries_on_cpu(self):
        out = os.path.join(self.tmp.name, "crash.mp4")
        with mock.patch.object(c, "build_cmd", side_effect=self._crash_on_gpu):
            with self.assertLogs("uvicorn.error", "INFO") as logs:
                c.render_preview(plan(self.item, height=c.PREVIEW_HEIGHT), out)
        self.assertTrue(os.path.getsize(out) > 0)
        self.assertTrue(self.item.hw_failed)
        self.assertIn("video decode: CPU, preview", "\n".join(logs.output))

    def test_preview_encoder_crash_on_cpu_decode_falls_back_to_libx264(self):
        """A hardware encoder that crashes (a driver fault) on a CPU-decoded
        preview doesn't end the preview: libx264 gets its run."""
        runs = []

        def crash_hw_encoder(*a, **k):
            runs.append((k.get("hw"), k.get("preview")))
            if k.get("preview") != "libx264":
                return ["sh", "-c", "kill -SEGV $$"], None
            return c._real_build_cmd(*a, **k)
        out = os.path.join(self.tmp.name, "enc-crash.mp4")
        with mock.patch.object(c, "build_cmd", side_effect=crash_hw_encoder), \
                mock.patch.object(c, "PREVIEW_ENCODER", "h264_vaapi"), \
                mock.patch.object(c, "hw_decode_why_not", return_value="test"):
            with self.assertLogs("uvicorn.error", "INFO"):
                c.render_preview(plan(self.item, height=c.PREVIEW_HEIGHT), out)
        self.assertTrue(os.path.getsize(out) > 0)
        self.assertEqual(runs, [(False, "h264_vaapi"), (False, "libx264")])

    def test_hung_export_is_stopped(self):
        """An ffmpeg that makes no progress is stopped after EXPORT_STALL
        instead of holding the only encode worker for good."""
        p = plan(self.item, height=720)
        p.encoder = "libx264"
        p.staging = os.path.join(self.tmp.name, "staging-hang")
        p.target = os.path.join(self.tmp.name, "out", "hang.mp4")
        t0 = time.monotonic()
        with mock.patch.object(c, "build_cmd", return_value=(["sh", "-c", "sleep 60"], None)), \
                mock.patch.object(c, "EXPORT_STALL", 1.5), \
                mock.patch.object(c, "hw_decode_why_not", return_value="test"):
            with self.assertLogs("uvicorn.error", "WARNING"):
                with self.assertRaises(c.ClipError) as e:
                    c.encode(p)
        self.assertEqual(e.exception.status, 504)
        self.assertIn("stopped making progress", str(e.exception))
        self.assertLess(time.monotonic() - t0, 20)
        self.assertEqual(os.listdir(p.staging), [])

    def test_memory_kill_says_so(self):
        """An export killed for memory (SIGKILL that isn't Cancel export)
        names the cause."""
        p = plan(self.item, height=720)
        p.encoder = "libx264"
        p.staging = os.path.join(self.tmp.name, "staging-oom")
        p.target = os.path.join(self.tmp.name, "out", "oom.mp4")
        with mock.patch.object(c, "build_cmd", return_value=(["sh", "-c", "kill -KILL $$"], None)), \
                mock.patch.object(c, "hw_decode_why_not", return_value="test"):
            with self.assertRaises(c.ClipError) as e:
                c.encode(p)
        self.assertIn("ran out of memory", str(e.exception))
        self.assertEqual(e.exception.status, 500)

    def test_hung_gif_is_stopped(self):
        import gif as G
        p = c.plan(self.item, 10, 12, dest="share", fmt="gif", caption=[], check_limit=False)
        p.staging = os.path.join(self.tmp.name, "staging-ghang")
        p.target = os.path.join(self.tmp.name, "out", "hang.gif")
        with mock.patch.object(G, "build_cmd", return_value=["sh", "-c", "sleep 60"]), \
                mock.patch.object(c, "EXPORT_STALL", 1.5):
            with self.assertRaises(c.ClipError) as e:
                c.encode(p)
        self.assertEqual(e.exception.status, 504)

    def test_killed_preview_is_not_retried(self):
        """SIGKILL (memory, or a newer preview) gives up at once."""
        calls = []

        def killed(*a, **k):
            calls.append(k.get("hw"))
            return ["sh", "-c", "kill -KILL $$"], None
        with mock.patch.object(c, "build_cmd", side_effect=killed):
            with self.assertRaises(c.ClipError):
                c.render_preview(plan(self.item, height=c.PREVIEW_HEIGHT), os.path.join(self.tmp.name, "k.mp4"))
        self.assertEqual(calls, [True])


    _UNWRITABLE = ["sh", "-c", "echo '[out#0/mp4 @ 0x1] Error opening output /out/x.mp4: Permission denied' >&2; exit 1"]

    def test_unwritable_preview_is_not_retried(self):
        """A preview that can't write its file isn't a GPU failure, so there is
        no retry on the CPU. It fails once, GPU left trusted."""
        calls = []

        def unwritable(*a, **k):
            calls.append(k.get("hw"))
            return self._UNWRITABLE, None
        with mock.patch.object(c, "build_cmd", side_effect=unwritable):
            with self.assertRaises(c.ClipError) as e:
                c.render_preview(plan(self.item, height=c.PREVIEW_HEIGHT), os.path.join(self.tmp.name, "u.mp4"))
        self.assertEqual(calls, [True])
        self.assertIn("Permission denied", str(e.exception))
        self.assertFalse(self.item.hw_failed)

    def test_unwritable_export_is_not_retried(self):
        p = plan(self.item, height=720)
        p.encoder = "h264_nvenc"
        p.staging = os.path.join(self.tmp.name, "staging-u")
        p.target = os.path.join(self.tmp.name, "out-u", "x.mp4")
        calls = []

        def unwritable(*a, **k):
            calls.append((k.get("hw"), p.encoder))
            return self._UNWRITABLE, None
        with mock.patch.object(c, "build_cmd", side_effect=unwritable):
            with self.assertRaises(c.ClipError) as e:
                c.encode(p)
        self.assertEqual(len(calls), 1)
        self.assertEqual(p.encoder, "h264_nvenc")       # not swapped to libx264
        self.assertIn("Permission denied", str(e.exception))
        self.assertFalse(self.item.hw_failed)


c._real_build_cmd = c.build_cmd


def _x264(res):
    cmd, sub = res
    i = cmd.index("-c:v")
    cmd[i + 1:i + 2] = ["libx264"]
    if "-global_quality" in cmd:
        j = cmd.index("-global_quality")
        del cmd[j:j + 2]
    return cmd, sub


if __name__ == "__main__":
    unittest.main()
