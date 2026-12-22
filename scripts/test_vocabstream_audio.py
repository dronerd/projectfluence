"""Offline tests for VocabStream. All Realtime connections are mocked."""
import base64
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave


spec = importlib.util.spec_from_file_location("audio", Path(__file__).with_name("generate-vocabstream-audio.py"))
audio = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audio)


def delta(pcm):
    return {"type": "response.output_audio.delta", "delta": base64.b64encode(pcm).decode()}


def done(status="completed"):
    return {"type": "response.done", "response": {"status": status}}


class AudioTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.output = Path(folder.name)
        self.enterContext(patch.object(audio, "OUTPUT", self.output))
        self.connect = self.enterContext(patch.object(audio, "connect"))
        self.socket = self.connect.return_value.__enter__.return_value

    def events(self, *items):
        self.socket.recv.side_effect = [
            json.dumps(event) for event in ({"type": "session.created"}, {"type": "session.updated"}, *items)
        ]

    def test_v2_identity_matches_browser(self):
        self.assertEqual(audio.clip_id(" apple ", "I eat an apple after lunch."), "e48555405eb72563")

    def test_realtime_audio_and_request(self):
        self.events(delta(b"\x00\x01"), delta(b"\x02\x03"), done())
        source = audio.generate("sample", "apple", "How many apples?", "fixture")
        self.assertEqual(self.connect.call_args.args[0], "wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1-mini")
        session, request = [json.loads(call.args[0]) for call in self.socket.send.call_args_list]
        self.assertEqual(session["type"], "session.update")
        self.assertEqual(session["session"]["audio"]["output"], {
            "voice": "marin", "speed": 0.95, "format": {"type": "audio/pcm", "rate": 24000}})
        self.assertEqual(request["type"], "response.create")
        self.assertEqual(request["response"]["input"][0]["content"][0]["text"], "apple. How many apples?")
        with wave.open(str(source)) as wav:
            self.assertEqual((wav.getframerate(), wav.getnchannels(), wav.getsampwidth()), (24000, 1, 2))
            self.assertEqual(wav.readframes(2), b"\x00\x01\x02\x03")

    def test_failed_or_partial_response_writes_nothing(self):
        for events in [
            [delta(b"ab"), done("incomplete")], [done()], [delta(b"a"), done()],
            [{"type": "error", "error": {"code": "test"}}],
            [{"type": "response.output_audio.delta", "delta": "!"}, done()],
        ]:
            with self.subTest(events=events):
                self.events(*events)
                with self.assertRaises((RuntimeError, ValueError)):
                    audio.generate("sample", "apple", "An apple.", "fixture")
                self.assertEqual(list(self.output.iterdir()), [])

    def test_missing_clip_requires_explicit_generation(self):
        with patch.object(audio, "entries", return_value={"sample": ("apple", "An apple.")}), \
                patch.object(audio, "api_key") as key:
            for args, expected in [([], 0), (["--check"], 1), (["--convert-only"], 0)]:
                with patch.object(sys, "argv", ["audio", *args]):
                    self.assertEqual(audio.main(), expected)
            key.assert_not_called()
            self.connect.assert_not_called()

    def test_failed_conversion_can_resume_without_another_request(self):
        try:
            ffmpeg = audio.ffmpeg_executable()
        except RuntimeError:
            self.skipTest("FFmpeg unavailable")
        self.events(delta(b"\x00\x10\x00\xf0" * 12000), done())
        with patch.object(audio.subprocess, "run", return_value=audio.subprocess.CompletedProcess([], 1, stderr="test")):
            with self.assertRaises(RuntimeError):
                audio.process_clip("sample", "apple", "An apple.", "fixture", ffmpeg)
        self.assertTrue((self.output / "sample.wav").is_file())
        audio.process_clip("sample", "apple", "An apple.", None, ffmpeg)
        self.connect.assert_called_once()
        self.assertTrue(audio.valid_m4a(self.output / "sample.m4a"))
        self.assertFalse((self.output / "sample.wav").exists())


if __name__ == "__main__":
    unittest.main()
