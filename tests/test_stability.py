"""Stability, media pipeline, cross-platform helper, CJK, and state-safety tests for v1.17.0."""
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import readers_video_editor as r  # noqa: E402

_APP = r.QtWidgets.QApplication.instance() or r.QtWidgets.QApplication([])


class FormattingAndSrtTests(unittest.TestCase):
    def test_ass_time_never_emits_60_seconds(self):
        self.assertEqual(r._ass_time(59.996), "0:01:00.00")
        self.assertEqual(r._ass_time(3599.999), "1:00:00.00")
        self.assertEqual(r._ass_time(1.234), "0:00:01.23")

    def test_captions_ass_never_overlaps_next_card(self):
        # 4 rapid 10 ms words right before card 2 at 0.12 s
        tokens = [
            ["one", 0.00, 0.01, 0],
            ["two", 0.01, 0.02, 0],
            ["three", 0.02, 0.03, 0],
            ["four", 0.03, 0.04, 0],
            ["next", 0.12, 0.40, 1],
        ]
        ass = r.captions_ass(tokens, 1080, 1920)
        self.assertIn("PlayResX: 1080", ass)
        self.assertIn("PlayResY: 1920", ass)
        # Vertical video gets 24% MarginV (= 461 px)
        self.assertIn(",461,1", ass)
        dialogues = [line for line in ass.splitlines() if line.startswith("Dialogue:")]
        spans = []
        for line in dialogues:
            parts = line.split(",")
            def to_s(ts):
                h, m, s = ts.split(":")
                return int(h) * 3600 + int(m) * 60 + float(s)
            spans.append((to_s(parts[1]), to_s(parts[2])))
        for (_a1, b1), (a2, _b2) in zip(spans, spans[1:]):
            self.assertLessEqual(b1, a2 + 1e-6)

    def test_read_srt_preserves_math_inequalities_and_strips_formatting_tags(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "math.srt"
            p.write_text(
                "1\n00:00:00,000 --> 00:00:02,000\n<i>Latency < 5 ms</i> and <font color=\"#fff\">x > 0</font>\n\n",
                encoding="utf-8",
            )
            cues = r.read_srt(p)
            self.assertEqual(len(cues), 1)
            self.assertEqual(cues[0][2], "Latency < 5 ms and x > 0")

    def test_srt_text_sanitizes_internal_blank_lines(self):
        raw = r.srt_text([(0.0, 1.5, "Line one\n\n\nLine two")])
        self.assertEqual(len(re.split(r"\n\s*\n", raw.strip())), 1)

    def test_cjk_tokenization_wrapping_and_joining(self):
        jp = "今日はいい天気ですね。明日も晴れるかな？"
        ws = r.words_of(jp)
        self.assertGreater(len(ws), 4)
        self.assertEqual(r._join_words(ws), jp)
        self.assertEqual(r._strength(ws[4]), 2)  # ends with 。
        long_cjk = "これは字幕の一行の上限である四十二文字を超えるとても長い日本語の文章のテストでございます。"
        wrapped = r.two_lines(long_cjk)
        self.assertIn("\n", wrapped)
        self.assertEqual(wrapped.replace("\n", ""), long_cjk)


class MediaPipelineTests(unittest.TestCase):
    def test_rotated_portrait_video_swaps_dimensions_with_and_without_ffprobe(self):
        ff = r.ffmpeg_exe()
        self.assertIsNotNone(ff)
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "portrait.mp4"
            # Coded 320x180 with 90-degree displaymatrix rotation -> displayed 180x320
            subprocess.run(
                [ff, "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=1.2",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src)],
                check=True,
            )
            rot = Path(d) / "portrait_rot.mp4"
            subprocess.run(
                [ff, "-nostdin", "-y", "-v", "error", "-display_rotation", "90", "-i", str(src), "-c", "copy", str(rot)],
                check=True,
            )
            info_probe = r.probe(str(rot))
            self.assertEqual((info_probe["video"]["width"], info_probe["video"]["height"]), (180, 320))
            with mock.patch.object(r, "ffprobe_exe", return_value=None):
                info_ffmpeg = r.probe(str(rot))
                self.assertEqual((info_ffmpeg["video"]["width"], info_ffmpeg["video"]["height"]), (180, 320))

    def test_export_without_ffprobe_apostrophe_burn_and_clean_out_dir(self):
        ff = r.ffmpeg_exe()
        with tempfile.TemporaryDirectory() as d:
            data_tmp = Path(d) / "app_data"
            out_dir = Path(d) / "O'Connor Cloud"
            out_dir.mkdir()
            src = out_dir / "clip.mp4"
            srt = out_dir / "clip.srt"
            subprocess.run(
                [ff, "-nostdin", "-y", "-v", "error",
                 "-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=2.4",
                 "-f", "lavfi", "-i", "sine=f=330:d=2.4:sample_rate=48000",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "1", str(src)],
                check=True,
            )
            srt.write_text("1\n00:00:00,000 --> 00:00:01,500\nO'Connor < 5 ms\n\n", encoding="utf-8")
            with mock.patch.object(r, "DATA_DIR", str(data_tmp)), mock.patch.object(r, "ffprobe_exe", return_value=None):
                info = r.probe(str(src))
                self.assertEqual(info["audio"]["channels"], 1)
                cuts = r.on_frames(
                    [{"d": 0.2, "f": 1.0, "fi": 0.03, "fo": 0.03, "vi": False, "vo": False, "range": [0, 1]},
                     {"d": 1.4, "f": 2.2, "fi": 0.03, "fo": 0.03, "vi": False, "vo": False, "range": [2, 3]}],
                    info["video"]["fps"],
                    info["duration"],
                )
                out_mp4 = out_dir / "edited.mp4"
                task = {"cancelled": False, "progress": 0.0, "message": "", "proc": None}
                r.produce_video(task, str(src), cuts, r.SOUND_FADE, False, out_mp4,
                                burn=(srt, r.SUBTITLE_STYLE), audio_channels=1)
                self.assertTrue(out_mp4.is_file())
                # Verify zero edit_* scratch folders were ever left in out_dir or data_tmp/tmp
                self.assertEqual(list(out_dir.glob("edit_*")), [])
                self.assertEqual(list((data_tmp / "tmp").glob("edit_*")), [])
            exported = r.probe(str(out_mp4))
            self.assertAlmostEqual(exported["duration"], 1.6, delta=0.15)
            self.assertEqual(exported["audio"]["channels"], 1)

    def test_vfr_video_piece_export_enforces_cfr_cut_duration(self):
        ff = r.ffmpeg_exe()
        with tempfile.TemporaryDirectory() as d:
            # Build a VFR video: 1 fps for 2 seconds, then 30 fps for 2 seconds (32 frames over 4s, r_frame_rate=30)
            p1, p2, lst, vfr = Path(d) / "p1.mkv", Path(d) / "p2.mkv", Path(d) / "l.txt", Path(d) / "vfr.mkv"
            subprocess.run([ff, "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x120:r=1:d=2",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(p1)], check=True)
            subprocess.run([ff, "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x120:r=30:d=2",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(p2)], check=True)
            lst.write_text(f"file '{p1}'\nfile '{p2}'\n", encoding="utf-8")
            subprocess.run([ff, "-nostdin", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                            "-f", "lavfi", "-i", "sine=f=440:d=4:sample_rate=48000",
                            "-c:v", "copy", "-c:a", "aac", str(vfr)], check=True)
            info = r.probe(str(vfr))
            self.assertTrue(1.0 <= info["video"]["fps"] <= 120.0)
            # Cut only [0.0, 1.0] from the sparse 1-fps section: without CFR filter, -frames:v would pull frames from 2.0-4.0s!
            cuts = r.on_frames([{"d": 0.0, "f": 1.0, "fi": 0.01, "fo": 0.01, "vi": False, "vo": False, "range": [0, 0]}],
                               info["video"]["fps"], info["duration"])
            out_mp4 = Path(d) / "vfr_cut.mp4"
            with mock.patch.object(r, "DATA_DIR", str(Path(d) / "data")):
                r.produce_video({"cancelled": False, "progress": 0.0, "message": "", "proc": None},
                                str(vfr), cuts, r.SOUND_FADE, False, out_mp4)
            out_info = r.probe(str(out_mp4))
            self.assertAlmostEqual(out_info["duration"], 1.0, delta=0.15)

    def test_silent_video_with_srt_opens_and_exports_cleanly(self):
        ff = r.ffmpeg_exe()
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "silent.mp4"
            wav = Path(d) / "audio16k.wav"
            subprocess.run([ff, "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=20:d=2.0",
                            "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src)], check=True)
            info = r.probe(str(src))
            self.assertIsNone(info["audio"])
            r.extract_audio(str(src), wav, duration=info["duration"], has_audio=False)
            tokens = r.tokens_from_srt([(0.0, 1.0, "First silent card."), (1.0, 2.0, "Second silent card.")], wav, info["duration"])
            self.assertGreaterEqual(len([t for t in tokens if t[0]]), 6)
            cuts = r.on_frames([{"d": 0.0, "f": 1.0, "fi": 0.01, "fo": 0.01, "vi": False, "vo": False, "range": [0, 2]}],
                               info["video"]["fps"], info["duration"])
            out_mp4 = Path(d) / "silent_edit.mp4"
            with mock.patch.object(r, "DATA_DIR", str(Path(d) / "data")):
                r.produce_video({"cancelled": False, "progress": 0.0, "message": "", "proc": None},
                                str(src), cuts, r.SOUND_FADE, False, out_mp4, has_audio=False)
            out_info = r.probe(str(out_mp4))
            self.assertEqual(out_info["type"], "video")
            self.assertIsNone(out_info["audio"])
            self.assertAlmostEqual(out_info["duration"], 1.0, delta=0.15)


class UiAndStateSafetyTests(unittest.TestCase):
    def test_page_plain_tuple_and_undoable_struck_mode_switch(self):
        self.assertEqual(len(r.Page.PLAIN), 8)
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(r, "CONFIG_DIR", d), \
                 mock.patch.object(r, "DATA_DIR", d), \
                 mock.patch.object(r, "CONFIG_FILE", os.path.join(d, "config.json")), \
                 mock.patch.object(r, "PROJECTS_DIR", os.path.join(d, "projects")):
                w = r.Main()
                try:
                    toks = [["Hello", 0.0, 0.5, 0], ["uh", 0.5, 0.8, 0], ["world.", 0.8, 1.4, 0]]
                    w.project = {"source": os.path.join(d, "a.mp4"), "type": "video", "duration": 1.4, "dir": d,
                                 "video": {"width": 1280, "height": 720, "fps": 25.0}, "audio": {"rate": 48000, "channels": 2}}
                    w.texts = {
                        "src": {"tokens": toks, "origin": "transcription", "estimated": False, "language": "en"},
                        "fr": {"tokens": [["Bonjour", 0.0, 0.7, 0], ["le", 0.7, 0.9, 0], ["monde.", 0.9, 1.4, 0]],
                               "origin": "translation", "estimated": True, "language": "fr"},
                    }
                    r.write_json(Path(d) / "selection.json", {"ranges": [[0, 0], [2, 2]], "struck": [[1, 1]], "mode": "keep", "view": "src"})
                    w.show_view("src", first=True)
                    self.assertEqual(w.page.ranges(), [[0, 0], [2, 2]])
                    self.assertEqual(w.page.struck_ranges(), [[1, 1]])
                    # Round-trip src -> fr -> src without editing: exact single-word STRUCK must survive intact
                    w.show_view("fr")
                    w.show_view("src")
                    self.assertEqual(w.page.ranges(), [[0, 0], [2, 2]])
                    self.assertEqual(w.page.struck_ranges(), [[1, 1]])
                    # Switching to cut mode clears STRUCK but pushes undo so Undo restores it
                    w.set_mode("cut")
                    self.assertEqual(w.page.struck_ranges(), [])
                    w.page.undo()
                    w.set_mode("keep", quiet=True)
                    self.assertEqual(w.page.struck_ranges(), [[1, 1]])
                finally:
                    w.close()


if __name__ == "__main__":
    unittest.main()
