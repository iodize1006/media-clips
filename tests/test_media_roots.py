"""The path allowlist: the media server's movie and show library folders,
or MEDIA_ROOTS when set, and the folders the container can't see."""
import http.server
import json
import os
import tempfile
import threading
import unittest
from unittest import mock

import clipper as c
from servers import config as CFG  # noqa: E402


class FakePlex(http.server.BaseHTTPRequestHandler):
    dirs = []
    calls = 0

    def log_message(self, *a):
        pass

    def do_GET(self):
        FakePlex.calls += 1
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"MediaContainer": {"Directory": FakePlex.dirs}}).encode())


def section(kind, title, *paths):
    return {"type": kind, "title": title, "Location": [{"id": i, "path": p} for i, p in enumerate(paths)]}


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.HTTPServer(("127.0.0.1", 0), FakePlex)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = os.path.realpath(self.tmp.name)
        self.movies = os.path.join(self.d, "media", "Movies")
        self.shows = os.path.join(self.d, "media2", "Shows")
        for p in (self.movies, self.shows, os.path.join(self.d, "config")):
            os.makedirs(p)
        FakePlex.dirs = [section("movie", "Movies", self.movies), section("show", "Shows", self.shows + "/"),
                         section("artist", "Music", os.path.join(self.d, "music"))]
        FakePlex.calls = 0
        # The test's folders sit under the temp folder, itself one of the app's
        # own: the app folders here are this test's config folder only.
        self.config = os.path.join(self.d, "config") + "/"
        server = mock.patch.multiple(CFG, PLEX_URL=f"http://127.0.0.1:{self.srv.server_port}", PLEX_TOKEN="t")
        server.start()
        self.addCleanup(server.stop)
        self.p = mock.patch.multiple(c, MEDIA_ROOTS=(), _lib_roots={"at": 0.0, "roots": None, "err": None},
                                     _app_dirs=lambda: (self.config, "/proc/"))
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def file(self, folder, name="Some Title (2001).mkv"):
        path = os.path.join(folder, name)
        with open(path, "w") as f:
            f.write("x")
        return path


class Roots(Base):
    def test_entries(self):
        self.assertEqual(c._roots(["/a/b", "/a/b/", "", "/", "relative/x", "D:\\Movies", "/a/./b"]), ("/a/b/",))

    def test_movie_and_show_libraries_only(self):
        self.assertEqual(c.media_roots(), (self.movies + "/", self.shows + "/"))

    def test_read_once_per_ttl(self):
        c.media_roots()
        c.media_roots()
        self.assertEqual(FakePlex.calls, 1)
        c._lib_roots["at"] -= c.ROOTS_TTL + 1
        c.media_roots()
        self.assertEqual(FakePlex.calls, 2)

    def test_app_and_system_folders_never_count(self):
        # A library reported at the app's config folder, at a folder holding it,
        # or at a system folder: dropped from the allowlist, and named.
        FakePlex.dirs += [section("movie", "Bad", self.config, self.d, "/proc/self")]
        self.assertEqual(c.media_roots(), (self.movies + "/", self.shows + "/"))
        with self.assertRaises(c.ClipError) as cm:
            c.check_source(self.file(self.config, "settings.db"))
        self.assertEqual(cm.exception.status, 403)
        self.assertEqual([w for t, f, w in c.unmounted_folders() if t == "Bad"], ["an app or system folder"] * 3)

    def test_empty_read_is_kept(self):
        FakePlex.dirs = []
        self.assertEqual(c.media_roots(), ())
        c.media_roots()
        self.assertEqual(FakePlex.calls, 1, "an empty list is a real answer, kept like any other")

    def test_reply_of_the_wrong_shape(self):
        with mock.patch.object(c, "library_folders", side_effect=AttributeError("'list' object has no attribute 'get'")):
            with self.assertRaises(c.RootsUnknown):
                c.media_roots()

    def test_a_slow_read_holds_nobody_up(self):
        first = c.media_roots()
        c._lib_roots["at"] -= c.ROOTS_TTL + 1
        started, release = threading.Event(), threading.Event()

        def slow():
            started.set()
            release.wait(5)
            return [("Movies", self.movies)]
        with mock.patch.object(c, "library_folders", slow):
            t = threading.Thread(target=c.media_roots)
            t.start()
            started.wait(5)
            self.assertEqual(c.media_roots(), first, "the last list, at once, while another thread reads")
            release.set()
            t.join(5)
        self.assertEqual(c.media_roots(), (self.movies + "/",))

    def test_override(self):
        with mock.patch.object(c, "MEDIA_ROOTS", c._roots([self.movies])):
            self.assertEqual(c.media_roots(), (self.movies + "/",))
        self.assertEqual(FakePlex.calls, 0, "MEDIA_ROOTS set: the media server isn't asked")

    def test_server_away_keeps_last_list(self):
        first = c.media_roots()
        c._lib_roots["at"] -= c.ROOTS_TTL + 1
        with mock.patch.object(CFG, "PLEX_URL", "http://127.0.0.1:9"):
            self.assertEqual(c.media_roots(), first)

    def test_server_away_with_no_list_allows_nothing(self):
        with mock.patch.object(CFG, "PLEX_URL", "http://127.0.0.1:9"):
            with self.assertRaises(c.ClipError) as cm:
                c.check_source(self.file(self.movies))
        self.assertEqual(cm.exception.status, 502)
        self.assertEqual(cm.exception.public, "Media server unavailable")
        calls = FakePlex.calls
        with self.assertRaises(c.ClipError):       # not asked again straight away
            c.media_roots()
        self.assertEqual(FakePlex.calls, calls)


class CheckSource(Base):
    def test_files_in_libraries(self):
        for folder in (self.movies, self.shows):
            p = self.file(folder)
            self.assertEqual(c.check_source(p), p)

    def test_a_missing_file_and_an_unmounted_folder_read_differently(self):
        self.file(self.movies)
        with self.assertRaises(c.ClipError) as cm:
            c.check_source(os.path.join(self.movies, "Gone (1999).mkv"))
        self.assertIn("file not found (removed or upgraded?)", str(cm.exception))
        p = os.path.join(self.shows, "Gull's Rest", "S01E01.mkv")
        for unmount in (lambda: None, lambda: os.rmdir(self.shows)):    # an empty mount point, then no folder
            unmount()
            with self.assertRaises(c.ClipError) as cm:
                c.check_source(p)
            self.assertEqual(str(cm.exception), f"Library folder not mounted: {self.shows}")
            self.assertEqual((cm.exception.status, cm.exception.public), (404, "Library folder not mounted"))

    def test_outside_refused(self):
        for p in (self.file(os.path.join(self.d, "config"), "settings.db"),
                  os.path.join(self.movies, "..", "..", "config", "settings.db")):
            with self.assertRaises(c.ClipError) as cm:
                c.check_source(p)
            self.assertEqual(cm.exception.status, 403)

    def test_sibling_prefix_refused(self):
        other = os.path.join(self.d, "media", "Movies2")
        os.makedirs(other)
        with self.assertRaises(c.ClipError) as cm:
            c.check_source(self.file(other))
        self.assertEqual(cm.exception.status, 403)

    def test_symlink_out_refused(self):
        secret = self.file(os.path.join(self.d, "config"), "secret.db")
        link = os.path.join(self.movies, "link.mkv")
        os.symlink(secret, link)
        with self.assertRaises(c.ClipError) as cm:
            c.check_source(link)
        self.assertEqual(cm.exception.status, 403)

    def test_no_libraries_allows_nothing(self):
        FakePlex.dirs = []
        with self.assertRaises(c.ClipError) as cm:
            c.check_source(self.file(self.movies))
        self.assertEqual(cm.exception.status, 403)


class Unmounted(Base):
    def test_all_visible(self):
        self.assertEqual(c.unmounted_folders(), [])

    def test_not_mounted(self):
        FakePlex.dirs.append(section("show", "Anime", "/nowhere/anime", "D:\\Anime"))
        self.assertEqual(c.unmounted_folders(), [("Anime", "/nowhere/anime", "not mounted"),
                                                 ("Anime", "D:\\Anime", "not mounted")])

    def test_outside_override(self):
        with mock.patch.object(c, "MEDIA_ROOTS", c._roots([self.movies])):
            self.assertEqual(c.unmounted_folders(), [("Shows", self.shows + "/", "outside MEDIA_ROOTS")])

    def test_admin_endpoint(self):
        from web import api_admin_index as AI
        FakePlex.dirs.append(section("movie", "4K", "/nowhere/4k"))
        self.assertEqual(AI.admin_media_folders(),
                         {"missing": [{"title": "4K", "folder": "/nowhere/4k", "why": "not mounted"}]})
        with mock.patch.object(CFG, "PLEX_URL", "http://127.0.0.1:9"):
            self.assertEqual(AI.admin_media_folders(), {"missing": []})


class AppDirs(unittest.TestCase):
    def test_the_real_list(self):
        dirs = c._app_dirs()
        for d in ("/config/", "/share/", "/clips/", "/proc/", "/etc/"):
            self.assertIn(os.path.realpath(d.rstrip("/")) + "/", dirs)
        self.assertIn(os.path.dirname(os.path.abspath(c.__file__)) + "/", dirs)
        self.assertTrue(c._app_overlap("/"), "/ holds them all")
        self.assertFalse(c._app_overlap("/data/media/"))


class Worker(Base):
    def test_unknown_folders_are_an_outage(self):
        # No list yet and the media server's library list unreadable: the
        # background reader must not record that against the file.
        import worker as W
        src = mock.Mock()
        src.item.side_effect = c.RootsUnknown("Can't read the media server's library folders (x)", status=502)
        with self.assertRaises(W.Outage):
            W.source_item(src, "123", "/data/media/x.mkv")


class FileGone(Base):
    def test_through_a_linked_folder(self):
        from web import plex as PX
        link = os.path.join(self.d, "linked")
        os.symlink(self.movies, link)
        self.file(self.movies, "here.mkv")
        gone = {"Media": [{"Part": [{"file": os.path.join(link, "gone.mkv")}]}]}
        here = {"Media": [{"Part": [{"file": os.path.join(link, "here.mkv")}]}]}
        PX._roots_seen.clear()
        self.assertTrue(PX._file_gone(gone))
        self.assertFalse(PX._file_gone(here))


class Health(Base):
    def test_media_line(self):
        from web import api_system as AS
        with self.assertRaises(RuntimeError) as cm:        # the test's folders are writable
            AS._media()
        self.assertIn("Mount it :ro", str(cm.exception))
        FakePlex.dirs.append(section("movie", "4K", "/nowhere/4k"))
        with self.assertRaises(RuntimeError) as cm:
            AS._media()
        self.assertEqual(str(cm.exception), "4K · /nowhere/4k: not mounted")
        FakePlex.dirs = []
        c._lib_roots["at"] = 0.0
        with self.assertRaises(RuntimeError) as cm:
            AS._media()
        self.assertIn("no movie or show library folders", str(cm.exception))


class StartupLog(Base):
    def test_one_line_per_folder(self):
        from web import indexwork as IW
        FakePlex.dirs.append(section("movie", "4K", "/nowhere/4k"))
        with self.assertLogs("uvicorn.error", "WARNING") as lg:
            IW._media_folders_check()
        self.assertEqual(len(lg.output), 1)
        self.assertIn("4K · /nowhere/4k is not mounted", lg.output[0])
        self.assertIsNotNone(c._lib_roots["roots"], "the allowlist is read too, for log scrubbing")


class Scrub(Base):
    def test_library_folder_from_the_server(self):
        from web import common as CM
        films = "/films/Some Title (2001)/Some Title (2001).mkv"
        c._lib_roots.update(roots=("/films/",), at=0.0)
        self.assertEqual(CM.scrub(f"can't read {films}: broken"), "can't read …: broken")

    def test_library_under_an_unusual_folder(self):
        from web import common as CM
        msg = "can't read /films/Some Title (2001)/Some Title (2001).mkv: broken"
        with mock.patch.object(c, "MEDIA_ROOTS", ("/films/",)):
            self.assertEqual(CM.scrub(msg), "can't read …: broken")


if __name__ == "__main__":
    unittest.main()
