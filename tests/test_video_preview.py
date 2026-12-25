"""Video preview (POST /api/video-preview, then poll, then the file) on a
generated file, and the preview flags of clipper.build_cmd.
Run: python3 tools/run_tests.py test_video_preview"""
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from datetime import datetime
from unittest import mock

import clipper as c
from test_search_api import HAVE_HTTPX, setup_app

HAVE_FFMPEG = bool(shutil.which("ffmpeg"))
H = {"X-Media-Clips": "1"}


def make_item(src, duration=60):
    fps, transfer, dovi, size, vcodec, matrix, sar = c.video_info(src)
    return c.Item(row_id=None, rating_key="1", sd={}, md={"title": "Ep", "parent_media_index": "1", "media_index": "2"},
                  kind="episode", show="Show", year="2020", top="Shows", ep="S01E002", tag_title="Show S01E002",
                  duration=duration, version={}, part={"streams": [{"type": "2", "id": 1}]}, src=src, dyn="SDR",
                  fps=fps, transfer=transfer, dovi=dovi, size=size, hdr=False, tm_desc="none", vcodec=vcodec, sar=sar)


class BuildCmd(unittest.TestCase):
    def plan(self):
        item = c.Item(row_id=None, rating_key="1", sd={}, md={}, kind="movie", show="M", year="2010", top="Movies", ep="",
                      tag_title="M (2010)", duration=600, version={}, part={"streams": []}, src="/x.mkv", dyn="SDR",
                      fps="24000/1001", transfer="bt709", dovi=None, size=(1920, 1080), hdr=False, tm_desc="none")
        return c.Plan(item=item, start=10, end=20, dest="share", encoder="h264_qsv", quality=20, a_idx=0, a_desc="",
                      sub=None, sub_pos=None, sub_codec="", image_sub=False, sub_desc="off", saved=datetime.now().astimezone(),
                      target="/share/x.mp4", staging="/share/.staging", comment="", height=c.PREVIEW_HEIGHT)

    def test_preview_has_audio_and_short_gop(self):
        cmd, _ = c.build_cmd(self.plan(), tempfile.gettempdir(), "/tmp/o.mp4", preview="libx264", audio_af="anull")
        s = " ".join(cmd)
        self.assertIn("-map 0:a:0", s)
        self.assertIn("-c:a aac -b:a 128k -af anull", s)
        self.assertNotIn("title=", s)
        self.assertIn("-g 12", s)                     # 23.976 fps -> a keyframe every half second
        self.assertIn("scale=640:360,setsar=1", s)

    def test_gif_preview_crop_is_by_share_of_the_frame(self):
        p = self.plan()
        p.gif_preview = True
        p.gif_crop = (1920, 804, 0, 138)
        s = " ".join(c.build_cmd(p, tempfile.gettempdir(), "/tmp/o.mp4", preview="libx264")[0])
        self.assertIn("crop=w='min(iw,ceil(iw*1.000000/2)*2)-floor(iw*0.000000/2)*2'", s)
        self.assertLess(s.index("scale=640:360"), s.index("crop=w="))   # after the scale: preview pixels
        p.gif_crop = None
        self.assertNotIn("crop=", " ".join(c.build_cmd(p, tempfile.gettempdir(), "/tmp/o.mp4", preview="libx264")[0]))

    def test_gif_preview_at_the_gifs_frame_rate(self):
        p = self.plan()
        p.gif_preview = True
        cmd, _ = c.build_cmd(p, tempfile.gettempdir(), "/tmp/o.mp4", preview="libx264", audio_af="anull")
        s = " ".join(cmd)
        self.assertIn("fps=24000/2002", s)            # every other film frame, as the GIF
        self.assertIn("*not(mod(round((t-0.0000)*23.976024),2))'", s)   # on the film's own grid (gif.grid_chain)
        self.assertIn("key=mc.f:file=", s)            # each frame's time, for the page's loop
        # Silent: the audio is never mapped, so a track that
        # can't be decoded (a TrueHD track) doesn't fail a GIF's preview.
        self.assertIn("-an", cmd)
        self.assertNotIn("0:a:0", s)
        self.assertNotIn("-c:a", cmd)
        # The read stops past the stretch: the pick drops later frames, so the
        # output's -t alone is never reached and the whole film gets decoded.
        i = cmd.index("/x.mkv")
        self.assertEqual(cmd[i - 3:i - 1], ["-t", c.ff_secs(p.end - p.start + 0.5)])
        self.assertIn("-g 6", s)                      # still a keyframe every half second

    def test_export_unchanged(self):
        cmd, _ = c.build_cmd(self.plan(), tempfile.gettempdir(), "/tmp/o.mp4")
        s = " ".join(cmd)
        self.assertIn("-map 0:a:0", s)
        self.assertIn("-c:v h264_qsv -preset medium -global_quality 20", s)

    def test_codec_args(self):
        q = c.preview_codec_args("h264_qsv", "25/1")
        self.assertEqual(q[:2], ["-c:v", "h264_qsv"])
        self.assertEqual(q[q.index("-q:v") + 1], "24")     # CQP; ICQ 30 shows visible compression artefacts
        self.assertNotIn("-global_quality", q)
        self.assertEqual(q[q.index("-i_qfactor") + 1], "1")  # keyframes at the same QP: no pulse
        self.assertEqual(q[q.index("-i_qoffset") + 1], "0")
        v = c.preview_codec_args("h264_vaapi", "25/1")
        self.assertEqual(v[v.index("-i_qfactor") + 1], "1")
        y = c.preview_codec_args("libx264", "30000/1001")
        self.assertEqual(y[y.index("-g") + 1], "15")
        self.assertIn("12", c.preview_codec_args("libx264", "bad"))
        x = c.preview_codec_args("libx264", "24/1")
        self.assertEqual(x[x.index("-crf") + 1], "23")      # 30 shows visible compression artefacts
        self.assertEqual(x[x.index("-x264-params") + 1], "ipratio=1.0")   # no keyframe pulse


@unittest.skipUnless(HAVE_HTTPX and HAVE_FFMPEG, "httpx or ffmpeg missing")
class VideoPreview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = setup_app(cls.tmp.name)
        cls.src = os.path.join(cls.tmp.name, "v.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=24:d=60",
                        "-f", "lavfi", "-i", "sine=f=440:d=60", "-map", "0", "-map", "1",
                        "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", cls.src], check=True)
        cls.item = make_item(cls.src)
        cls.cl = TestClient(cls.app.app, base_url="https://testserver")

    @classmethod
    def tearDownClass(cls):
        cls.app.IW._worker.stop()
        cls.tmp.cleanup()

    def setUp(self):
        self.app.PV._preview_times.clear()
        self.app.PV._previews.clear()
        for p in (mock.patch.object(self.app.PX, "_get_item", return_value=self.item),
                  mock.patch.object(c, "PREVIEW_ENCODER", "libx264")):
            p.start()
            self.addCleanup(p.stop)

    def start(self, **kw):
        return self.cl.post("/api/video-preview", params={"start": 8, "end": 14, "library_key": 1, **kw}, headers=H)

    def wait(self, pid, timeout=60):
        t0 = time.time()
        while time.time() - t0 < timeout:
            j = self.cl.get(f"/api/video-preview/{pid}").json()
            if j["state"] not in ("queued", "rendering"):
                return j
            time.sleep(0.2)
        self.fail("preview never finished")

    def test_render_and_serve(self):
        r = self.start()
        self.assertEqual(r.status_code, 200, r.text)
        j = self.wait(r.json()["id"])
        self.assertEqual(j["state"], "done", j)
        self.assertEqual((j["start"], j["end"]), (8, 14))
        f = self.cl.get(j["url"])
        self.assertEqual(f.headers["content-type"], "video/mp4")
        out = os.path.join(self.tmp.name, "p.mp4")
        with open(out, "wb") as fh:
            fh.write(f.content)
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration",
                                "-of", "default=nw=1", out], capture_output=True, text=True).stdout
        self.assertIn("width=640", probe)
        self.assertIn("height=360", probe)
        self.assertIn("codec_type=audio", probe)          # one player: picture and sound together
        self.assertAlmostEqual(float(probe.split("duration=")[1].split()[0]), 6, delta=0.3)
        # The same range again: the same job, no second render.
        self.assertEqual(self.start().json()["id"], j["id"])

    def test_parts_for_a_player_given_the_sound_only_to_end(self):
        """Picture and sound apart, each in pieces, on the preview's own
        clock (the page gives the player the sound only up to
        End, so Bluetooth can't run it on). A GIF's preview has no parts."""
        j = self.wait(self.start().json()["id"])
        self.assertEqual(j["state"], "done", j)
        parts = j["parts"]
        self.assertTrue(parts, j)
        whole = os.path.join(self.tmp.name, "whole.mp4")
        with open(whole, "wb") as fh:
            fh.write(self.cl.get(j["url"]).content)

        def first(path, stream):
            return float(subprocess.run(["ffprobe", "-v", "error", "-select_streams", stream, "-show_entries", "packet=pts_time",
                                         "-read_intervals", "%+#1", "-of", "csv=p=0", path],
                                        capture_output=True, text=True).stdout.strip().split("\n")[0].strip(","))
        for kind, stream, other in (("video", "v:0", "audio"), ("audio", "a:0", "video")):
            f = self.cl.get(parts[kind])
            self.assertEqual(f.status_code, 200, f.text)
            self.assertEqual(f.headers["content-type"], f"{kind}/mp4")
            self.assertIn(b"moof", f.content)                 # in pieces
            self.assertLess(f.content.index(b"moov"), f.content.index(b"moof"))
            out = os.path.join(self.tmp.name, f"part-{kind}.mp4")
            with open(out, "wb") as fh:
                fh.write(f.content)
            types = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", out],
                                   capture_output=True, text=True).stdout.split()
            self.assertEqual(types, [kind])                   # one track each
            # The part's first packet plus its offset is the whole file's first packet of that track.
            off = parts["v_off" if kind == "video" else "a_off"]
            self.assertAlmostEqual(first(out, stream) + off, first(whole, stream), places=4)
        self.assertEqual(self.cl.get(f"/api/video-preview/{j['id']}/subtitles").status_code, 422)
        g = self.wait(self.start(gif="true").json()["id"])
        self.assertEqual(g["state"], "done", g)
        self.assertIsNone(g["parts"])
        self.assertEqual(self.cl.get(f"/api/video-preview/{g['id']}/audio").status_code, 404)

    def test_parts_failing_leaves_the_one_file(self):
        with mock.patch.object(c, "_first_pts", return_value=None):
            j = self.wait(self.start(start=20, end=26).json()["id"])
        self.assertEqual(j["state"], "done", j)
        self.assertIsNone(j["parts"])
        self.assertEqual(self.cl.get(j["url"]).status_code, 200)

    def test_gif_preview_is_its_own_render(self):
        a = self.start().json()["id"]
        self.assertEqual(self.wait(a)["state"], "done")
        g = self.start(gif="true").json()
        self.assertNotEqual(g["id"], a)                # not the video's render
        self.assertEqual(self.wait(g["id"])["state"], "done")
        self.assertEqual(self.start(gif="true", sub_id="9").json()["id"], g["id"])   # subtitles ignored for a GIF

    def test_gif_preview_lists_its_frames(self):
        # The page loops on exactly the GIF's frames.
        g = self.wait(self.start(gif="true").json()["id"])
        fr = g["frames"]
        self.assertEqual(g["start"], fr[0])                    # the page's clock starts at the first frame
        self.assertTrue(all(abs(b - a - 1 / 12) < .002 for a, b in zip(fr, fr[1:])))   # 24 fps -> every other frame
        self.assertTrue(8 - .001 <= fr[0] < 8.09 and fr[-1] < 14)
        out = os.path.join(self.tmp.name, "g.mp4")
        with open(out, "wb") as fh:
            fh.write(self.cl.get(g["url"]).content)
        n = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v", "-show_entries",
                            "stream=nb_read_frames", "-of", "csv=p=0", out], capture_output=True, text=True).stdout
        self.assertEqual(int(n), len(fr))                      # the list and the video agree
        self.assertIsNone(self.wait(self.start().json()["id"])["frames"])   # a Video preview: no list

    def test_cuts_endpoint(self):
        import cuts as CU
        with mock.patch.object(CU, "find_cuts", return_value=[3.5, 12.25]) as fc:
            CU._cache.clear()
            j = self.cl.get("/api/cuts", params={"start": 2, "end": 18, "library_key": 1}, headers=H).json()
            self.assertEqual(j, {"start": 2.0, "end": 18.0, "cuts": [[3.5, 3.5], [12.25, 12.25]], "fps": 24.0})
            n = fc.call_count
            self.cl.get("/api/cuts", params={"start": 5, "end": 15, "library_key": 1}, headers=H)
            self.assertEqual(fc.call_count, n)                  # cached by chunk: nothing read again
        r = self.cl.get("/api/cuts", params={"start": 5, "end": 5, "library_key": 1}, headers=H)
        self.assertGreaterEqual(r.status_code, 400)

    def test_newer_preview_cancels_older(self):
        a = self.start(start=0, end=30).json()["id"]
        b = self.start(start=30, end=40).json()["id"]
        self.assertEqual(self.app.PV._previews[a]["state"], "cancelled")
        self.assertEqual(self.wait(b)["state"], "done")

    def test_failed_render_goes_to_problems(self):
        # A failed preview is recorded as a problem, not only logged.
        with mock.patch.object(c, "render_preview", side_effect=c.ClipError("preview render failed: boom", status=500)), \
             mock.patch.object(self.app.CM.T, "error") as rec:
            j = self.wait(self.start().json()["id"])
        self.assertEqual(j["state"], "error")
        rec.assert_called_once()
        self.assertIn("video preview failed", rec.call_args.args[1])
        self.assertEqual(rec.call_args.kwargs["detail"]["title"], "Show S01E002")

    def test_cancelled_preview_is_not_a_problem(self):
        with mock.patch.object(self.app.CM.T, "error") as rec:
            a = self.start(start=0, end=30).json()["id"]
            b = self.start(start=30, end=40).json()["id"]
            self.wait(b)
            time.sleep(0.3)
        self.assertEqual(self.app.PV._previews[a]["state"], "cancelled")
        rec.assert_not_called()

    def test_end_near_the_files_end(self):
        # Duration 59.97: an end clamped to it must round down (59.9), not up past the end.
        item = make_item(self.src, duration=59.97)
        with mock.patch.object(self.app.PX, "_get_item", return_value=item):
            r = self.start(start=50, end=59.97)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["end"], 59.9)
        self.assertEqual(self.wait(r.json()["id"])["state"], "done")

    def test_failed_request_leaves_older_running(self):
        a = self.start(start=0, end=30).json()["id"]
        with mock.patch.object(self.app.PX, "_get_item", side_effect=c.ClipError("gone", status=404)):
            self.assertEqual(self.start(start=30, end=40).status_code, 404)
        self.assertIn(self.app.PV._previews[a]["state"], ("queued", "rendering", "done"))

    def test_length_cap_and_other_accounts(self):
        r = self.start(start=0, end=320)
        self.assertEqual(r.status_code, 400)
        pid = self.start().json()["id"]
        self.app.app.dependency_overrides[self.app.AC.account] = lambda: "someone-else"
        self.addCleanup(self.app.app.dependency_overrides.pop, self.app.AC.account, None)
        self.assertEqual(self.cl.get(f"/api/video-preview/{pid}").status_code, 404)


if __name__ == "__main__":
    unittest.main()
