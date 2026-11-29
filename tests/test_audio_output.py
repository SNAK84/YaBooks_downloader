"""Offline tests; synthetic audio only. Requires FFmpeg and FFprobe."""
import asyncio
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from src.audio_output import export_chapters, probe_audio, run_tool


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class AudioOutputTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source.m4a"
        await run_tool("ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                       "sine=frequency=440:duration=1", "-c:a", "aac", self.source)
        self.cover = self.root / "source.jpg"
        await run_tool("ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                       "color=blue:s=240x360", "-frames:v", "1", "-c:v", "mjpeg", self.cover)
        self.metadata = {"title": "Книга", "authors": ["Автор"], "narrators": ["Чтец"],
                         "publication_date": "2020-01-01",
                         "series_list": [{"title": "Серия", "position_label": "2"}]}
        self.chapters = [{"number": 2, "title": "Вторая"}, {"number": 1, "title": "Первая"}]

    async def test_m4a_and_mp3(self):
        for mode, codec in [("m4a", "aac"), ("mp3", "mp3")]:
            with self.subTest(mode=mode):
                out = self.root / mode
                await export_chapters([self.source, self.source], self.chapters,
                                      out, self.cover.read_bytes(), self.metadata, mode)
                self.assertEqual(sorted(p.name for p in out.iterdir()),
                                 [f"01.{mode}", f"02.{mode}", "cover.jpg"])
                first = out / f"01.{mode}"
                self.assertEqual((await probe_audio(first))[0], codec)
                data = json.loads(await run_tool("ffprobe", "-v", "error", "-show_streams",
                                                 "-show_format", "-of", "json", first))
                tags = {key.lower(): value for key, value in data["format"]["tags"].items()}
                self.assertEqual(tags["title"], "Первая")
                self.assertEqual(tags["album"], "Книга")
                self.assertEqual(tags["artist"], "Автор")
                self.assertEqual(tags["composer"], "Чтец")
                self.assertEqual(tags["track"], "1/2")
                picture = next(s for s in data["streams"] if s["codec_type"] == "video")
                self.assertEqual((picture["width"], picture["height"]), (512, 512))
                self.assertEqual(picture["disposition"]["attached_pic"], 1)

    async def test_reject_incomplete_or_duplicate(self):
        out = self.root / "incomplete"
        with self.assertRaises(ValueError):
            await export_chapters([self.source], self.chapters, out, None, self.metadata, "m4a")
        self.assertFalse(out.exists())
        with self.assertRaises(ValueError):
            await export_chapters([self.source, self.source], [self.chapters[0]] * 2,
                                  out, None, self.metadata, "m4a")
        self.assertFalse(out.exists())

    async def test_existing_directory_preserved(self):
        out = self.root / "existing"
        out.mkdir()
        marker = out / "original.txt"
        marker.write_text("keep")
        with self.assertRaises(FileExistsError):
            await export_chapters([self.source], self.chapters[:1], out, None, self.metadata, "m4a")
        self.assertEqual(marker.read_text(), "keep")

    async def test_no_cover(self):
        out = self.root / "no-cover"
        await export_chapters([self.source], self.chapters[:1], out, None, self.metadata, "m4a")
        self.assertEqual([p.name for p in out.iterdir()], ["01.m4a"])


if __name__ == "__main__":
    unittest.main()
