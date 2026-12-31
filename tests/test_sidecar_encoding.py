"""Sidecar subtitles that aren't UTF-8 are read in their old Windows code
page by language."""
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import clipper as c
from servers import config as CFG  # noqa: E402

SRT = "1\n00:00:01,000 --> 00:00:03,000\n{}\n\n"


class ToUtf8(unittest.TestCase):
    def test_utf8_untouched(self):
        b = SRT.format("Café “quoted”…").encode("utf-8")
        self.assertEqual(c.to_utf8(b, "eng"), (b, "utf-8"))

    def test_bom_and_utf16(self):
        text = SRT.format("Ça va?")
        self.assertEqual(c.to_utf8(b"\xef\xbb\xbf" + text.encode(), "fre")[0], text.encode())
        self.assertEqual(c.to_utf8(text.encode("utf-16"), "fre")[0], text.encode())

    def test_code_page_by_language(self):
        for text, lang, cp in (("Café “quoted”… don’t", "eng", "cp1252"), ("Zażółć gęślą jaźń", "pol", "cp1250"),
                               ("Čovjek je došao", "hrv", "cp1250"), ("Привет, мир", "rus", "cp1251"),
                               ("Καλημέρα", "ell", "cp1253"), ("Günaydın, şimdi", "tur", "cp1254"),
                               ("שלום עולם", "heb", "cp1255"), ("مرحبا بالعالم", "ara", "cp1256"),
                               ("Ünïcödé", "", "cp1252"), ("Ünïcödé", None, "cp1252")):
            with self.subTest(lang=lang):
                raw = SRT.format(text).encode(cp)
                out, enc = c.to_utf8(raw, lang)
                self.assertEqual(enc, cp)
                self.assertEqual(out.decode("utf-8"), SRT.format(text))

    def test_tags_and_scripts(self):
        for text, enc, lang in (("Привет", "cp1251", "ru-RU"), ("ação", "cp1252", "pt_BR"),
                                ("こんにちは", "cp932", "jpn"), ("你好", "cp936", "zh"), ("你好", "cp950", "zh-TW"),
                                ("안녕", "cp949", "kor"), ("สวัสดี", "cp874", "tha"), ("Xin chào", "cp1258", "vie")):
            self.assertEqual(c.to_utf8(text.encode(enc), lang), (text.encode("utf-8"), enc), lang)
        # Serbian and Bosnian come in either alphabet: picked from the bytes.
        self.assertEqual(c.to_utf8("Ово је тест.".encode("cp1251"), "srp")[1], "cp1251")
        self.assertEqual(c.to_utf8("Ovo je čest šum.".encode("cp1250"), "sr")[1], "cp1250")


class FetchWritesUtf8(unittest.TestCase):
    def test_fetch_converts(self):
        raw = SRT.format("It’s a “scam”… déjà vu").encode("cp1252")

        class R:
            def __init__(self, b):
                self.b = b

            def read(self):
                return self.b

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        dest = os.path.join(d, "ext.srt")
        with mock.patch.object(CFG, "PLEX_URL", "http://plex"), mock.patch.object(CFG, "PLEX_TOKEN", "t"), \
                mock.patch("urllib.request.urlopen", lambda req, timeout=0: R(raw)):
            c.fetch_plex_stream(1, dest, lang="eng")
        with open(dest, encoding="utf-8") as f:
            self.assertIn("It’s a “scam”… déjà vu", f.read())

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_ffmpeg_reads_every_line_after(self):
        """ffmpeg drops cp1252 lines; after to_utf8 it keeps them."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        text = "1\n00:00:01,000 --> 00:00:02,000\nPlain line\n\n2\n00:00:03,000 --> 00:00:04,000\nIt’s déjà vu…\n\n"
        raw = text.encode("cp1252")

        def lines(b):
            src, dst = os.path.join(d, "in.srt"), os.path.join(d, "out.ass")
            with open(src, "wb") as f:
                f.write(b)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, dst], capture_output=True)
            with open(dst, encoding="utf-8", errors="replace") as f:
                return [ln for ln in f.read().splitlines() if ln.startswith("Dialogue:")]
        self.assertTrue(any("déjà vu" in ln for ln in lines(c.to_utf8(raw, "eng")[0])))


if __name__ == "__main__":
    unittest.main()
