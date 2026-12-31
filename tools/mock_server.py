"""Dev-only: run the real app against a fake Plex and Tautulli, for headless
checks of the page (Playwright) without a server. Not used in the image.

    python3 tools/mock_server.py [--port 8765] [--hdr]

Search uses test_search_api's fixtures (Harbor Lights, The Long Quiet...).
Northbound (800) is the same file with no subtitle tracks listed.
Opening The Long Quiet (library item 700) gives a generated 10-minute
file with two English text tracks (dialogue, and a forced track selected as
"watched with", so Dialogue mode shows the burn-in / dialogue split), so Timeline, Dialogue mode, stills and Preview all run.
Thumbnails and posters are drawn from the file by ffmpeg.
Previews use libvpx-vp9 (Playwright's Chromium can't play H.264).
"""
import argparse
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(os.path.dirname(HERE), "tests"), os.path.dirname(HERE)]   # its fake Plex comes from the tests
os.chdir(os.path.dirname(HERE))


def make_media(tmp, hdr=False, dur=600, late_ms=0, two_line=False, silences=False):
    src = os.path.join(tmp, "long-quiet.mkv")
    if os.path.exists(src):
        return src
    a, b = os.path.join(tmp, "a.srt"), os.path.join(tmp, "b.srt")
    words = ["Meet me at the lighthouse.", "Nobody has been out there since the storm.", "The ferry stopped running in March.",
             "The keeper's log stops that night.", "Or someone tore the pages out.", "We should go back.",
             "Not before low tide.", "You can see it from the pass.", "That light was never supposed to work.",
             "Then who keeps lighting it?"]

    def srt(path, sdh):
        with open(path, "w") as f:
            for i in range((dur - 10) // 3):
                t = 6 + i * 3
                if silences and (90 <= t < 150 or 300 <= t < 345):   # two long silences (Frames from a gap row)
                    continue
                line = words[i % len(words)]
                if two_line and i % 3 == 0:     # a subtitle on two lines, as most discs have
                    line = f"{line}\n{words[(i + 4) % len(words)]}"
                if sdh and i % 8:            # the forced track: a few lines only
                    continue
                ts = lambda x: f"{x // 3600:02d}:{x % 3600 // 60:02d}:{x % 60:02d}"
                f.write(f"{i + 1}\n{ts(t)},{late_ms:03d} --> {ts(t + 2)},500\n{line}\n\n")
    srt(a, False)
    srt(b, True)
    vf = ["-vf", "format=yuv420p10le", "-color_trc", "smpte2084", "-color_primaries", "bt2020",
          "-colorspace", "bt2020nc"] if hdr else []
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s={'1280x720' if dur <= 600 else '426x240'}:r=24:d={dur}",
                    "-f", "lavfi", "-i", f"sine=f=330:d={dur}", "-i", a, "-i", b,
                    "-map", "0", "-map", "1", "-map", "2", "-map", "3", *vf,
                    "-c:v", "libx265" if hdr else "libx264", "-preset", "ultrafast", "-c:a", "aac", "-c:s", "srt",
                    "-metadata:s:s:0", "language=eng", "-metadata:s:s:1", "language=eng",
                    "-metadata:s:s:1", "title=English (Forced)", src], check=True)
    return src


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--hdr", action="store_true")
    ap.add_argument("--long", action="store_true", help="a 90-minute file (small picture), for long lengths")
    ap.add_argument("--four3", action="store_true", help="4:3 preview thumbnails, like a DVD-era show's")
    ap.add_argument("--paused-at", type=float, default=184, help="Now playing's paused spot, seconds (lines start at 6 s)")
    ap.add_argument("--stopped-result", action="store_true",
                    help="Harbor Lights S03E006 (the 'lighthouse' result) stopped at 20:00, for its stop spot (use with --long)")
    ap.add_argument("--late-ms", type=int, default=0, choices=range(0, 500), metavar="0-499",
                    help="every line starts this much after its whole second, so a pause can fall between two lines (use a new --tmp)")
    ap.add_argument("--two-line", action="store_true", help="every third subtitle on two lines (use a new --tmp)")
    ap.add_argument("--silences", action="store_true", help="no lines 1:30-2:30 and 5:00-5:45, for `without dialogue` rows (use a new --tmp)")
    ap.add_argument("--h264", action="store_true", help="previews in H.264 and AAC, as on a real server (for a browser that plays them: real Chrome, not Playwright's Chromium)")
    ap.add_argument("--no-tautulli", action="store_true", help="a server without Tautulli: History is Plex's last-watched list")
    ap.add_argument("--tmp", default=os.path.join(tempfile.gettempdir(), "mc-mock"))
    a = ap.parse_args()
    os.makedirs(a.tmp, exist_ok=True)
    # Its own scratch folder: otherwise two mocks at once (VP9 and --h264) render
    # the same preview id into the one /tmp/video-previews and swap files.
    os.environ["TMPDIR"] = a.tmp
    tempfile.tempdir = None
    for d in ("share", "clips", "config"):
        os.makedirs(os.path.join(a.tmp, d), exist_ok=True)
    os.environ.update(SETTINGS_DB=os.path.join(a.tmp, "config", "s.db"), OWNER_PLEX_ID="1",
                      PREVIEW_ENCODER="libx264" if a.h264 else "libvpx-vp9",
                      TAUTULLI_API_KEY="" if a.no_tautulli else "mock", TAUTULLI_URL="")
    dur = 5400 if a.long else 600
    src = make_media(a.tmp, a.hdr, dur, a.late_ms, a.two_line, a.silences)

    import test_search_api as F
    # A long show name, for the scope pill and the pinned eye.
    F.SHOWS[600] = ("Static Valley and the Unreasonably Long Name of Its Second Season", 2019)
    idx = os.path.join(a.tmp, "config", "idx.db")
    if os.path.exists(idx):
        os.remove(idx)
    import index_db as IX
    import indexer
    IX.DB_PATH = idx
    indexer.RAW_DIR = os.path.join(a.tmp, "config", "raw") if hasattr(indexer, "RAW_DIR") else None
    F.build_index(idx)
    import app
    import auth as AU
    import clipper as c
    c.OWNER_PLEX_ID = "1"
    # Every request is the server owner's: the session lookup is replaced
    # here, in the mock only. The app has no switch that turns sign-in off.
    AU.session_user = lambda token=None: {"id": "1", "username": "admin", "thumb": None, "admin": True,
                                          "blocked": False}
    c.SHARE, c.CLIPS = os.path.join(a.tmp, "share"), os.path.join(a.tmp, "clips")
    c.SHARE_STAGING = os.path.join(c.SHARE, ".staging")
    c.VAULT_STAGING = os.path.join(c.CLIPS, ".staging")
    c.MEDIA_ROOTS = (os.path.dirname(src) + "/",)
    app.PX._plex_json = F.fake_plex
    if a.stopped_result:              # the server's resume point: the Clip screen's stop spot
        def plex_json(path, timeout=None):
            d = F.fake_plex(path, timeout)
            if path.split("?")[0] == "/library/metadata/506":
                for m in d.get("MediaContainer", {}).get("Metadata") or []:
                    m["viewOffset"] = 1200000
            return d
        app.PX._plex_json = plex_json

    fps, transfer, dovi, size, vcodec, matrix, sar = c.video_info(src)
    streams = [{"type": "1", "id": 1},
               {"type": "2", "id": 2, "audio_language_code": "eng", "audio_codec": "aac", "audio_channels": 2},
               {"type": "3", "id": 3, "subtitle_codec": "srt", "subtitle_language_code": "eng", "title": ""},
               {"type": "3", "id": 4, "subtitle_codec": "srt", "subtitle_language_code": "eng",
                "title": "English (Forced)", "subtitle_forced": "1", "selected": "1"}]

    def inspect_library(rating_key, selected=None):
        # 800 (Northbound): the same file listed with no subtitle tracks, for
        # the "Unavailable · no subtitle track" screen.
        none = str(rating_key) == "800"
        title = "Northbound" if none else "The Long Quiet"
        md = {"media_type": "movie", "title": title, "year": "2019", "rating_key": str(rating_key),
              "duration": str(dur * 1000), "media_info": []}
        return c.Item(row_id=None, rating_key=str(rating_key), sd={"subtitles": "0" if none else "1"}, md=md, kind="movie",
                      show=title, year="2019", top="Movies", ep="", tag_title=f"{title} (2019)",
                      duration=dur, version={"video_full_resolution": "720p"},
                      part={"id": int(rating_key) * 10, "file": src,
                            "streams": [x for x in streams if not (none and x["type"] == "3")]},
                      src=src, dyn="HDR10" if a.hdr else "SDR",
                      fps=fps, transfer=transfer, dovi=dovi, size=size, hdr=transfer in c.HDR_TRANSFERS,
                      tm_desc="mock", vcodec=vcodec)
    c.inspect_library = inspect_library

    # History and Now playing: a few fake Tautulli plays and one paused
    # session, all opening The Long Quiet's file.
    import time as _t
    import servers as MS
    real_tautulli = MS.tautulli.call
    now = int(_t.time())
    ep = lambda i, s, e, name, title="Harbor Lights": {
        "media_type": "episode", "grandparent_title": title, "title": name, "parent_media_index": s,
        "media_index": e, "grandparent_rating_key": "700", "rating_key": "700", "year": "2019"}
    plays = [
        {"row_id": 9001, "date": now - 3600, "percent_complete": 64, **ep(1, 1, 4, "Low Tide")},
        {"row_id": 9002, "date": now - 7200, "percent_complete": 100, "media_type": "movie",
         "title": "The Long Quiet", "rating_key": "700", "year": "2019"},
        {"row_id": 9003, "date": now - 86400, "percent_complete": 100, **ep(2, 1, 3, "The Keeper's Log")},
        {"row_id": 9004, "date": now - 2 * 86400, "percent_complete": 100,
         **ep(3, 2, 11, "A Very Long Episode Title That Will Not Fit On One Line", "Static Valley")},
    ]
    session = {"session_key": "55", "user_id": "1", "state": "paused", "player": "TV",
               "view_offset": str(int(a.paused_at * 1000)), "duration": str(dur * 1000), **ep(0, 1, 5, "Signal Fire")}

    def tautulli(cmd, **params):
        if cmd == "get_history":
            rows = plays
            if params.get("media_type"):
                rows = [r for r in rows if r["media_type"] == params["media_type"]]
            if params.get("rating_key"):
                rows = [r for r in rows if str(r["rating_key"]) == str(params["rating_key"])]
            return {"data": rows, "recordsFiltered": len(rows)}
        return real_tautulli(cmd, **params)
    MS.tautulli.call = tautulli

    def last_watched(kinds, starts, size, token=None, search=""):
        rows = [("1", 0, {**F.meta(700), "lastViewedAt": now - 7200, "duration": dur * 1000, "viewOffset": 184000}),
                ("2", 0, {**F.meta(506), "lastViewedAt": now - 3600, "duration": dur * 1000})]
        return ([r for r in rows if r[2]["type"] in kinds and r[1] >= starts.get(r[0], 0)], {"1": 1, "2": 1})
    MS.last_watched = last_watched
    MS.thumb_spacing = lambda part_id: 2.0
    MS.sessions = lambda owner_id: [session]

    # The opened item carries the play's own title and label, so the
    # header's fly lands on the same text the row showed.
    def as_play(row_id, p):
        item = inspect_library(700)
        kind = p["media_type"]
        md = {**item.md, **p}
        show = p["grandparent_title"] if kind == "episode" else p["title"]
        for k, v in dict(row_id=row_id, md=md, kind=kind, show=show).items():
            setattr(item, k, v)
        return item
    c.inspect = lambda row_id, rating_key: as_play(row_id, next(p for p in plays if str(p["row_id"]) == str(row_id)))
    c.inspect_session = lambda session_key, user_id=None: (as_play(None, session), session)

    # Thumbnails and posters drawn from the file.
    from starlette.responses import Response

    def frame(t, w, four3=False):
        vf = f"scale={w}:{w * 3 // 4}" if four3 else f"scale={w}:-2"
        r = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", src, "-frames:v", "1",
                            "-vf", vf, "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"], capture_output=True)
        return r.stdout

    @app.app.middleware("http")
    async def fakes(request, call_next):
        p = request.url.path
        if p.startswith("/api/thumb/") or (p.startswith("/api/now-playing/") and "/frame/" in p):
            return Response(frame(min(dur - 1, int(p.rsplit("/", 1)[1])), 320, a.four3), media_type="image/jpeg")
        if p.startswith("/api/poster/"):
            return Response(frame(30, 160), media_type="image/jpeg")
        return await call_next(request)

    import uvicorn
    uvicorn.run(app.app, host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
